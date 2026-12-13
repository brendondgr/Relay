"""The upstream HTTP client for the passthrough hot path: aiohttp.

Measured on one core (GAIFA plan relay-performance, `scripts/bench/`): with
httpx, its httpcore/h11 layers and their anyio shims were ~43 % of relay's CPU
per streamed token. aiohttp parses HTTP in C, runs on plain asyncio and puts
no per-chunk timeout scope around each read. Only the ``openai`` passthrough
uses it; probes and the provider-SDK adapters (anthropic, gemini, OpenCode)
stay on httpx, where per-request cost doesn't matter.

``AiohttpUpstream.send`` returns an object with the slice of
``httpx.Response`` the proxy reads (``status_code``, ``headers``,
``aiter_raw``, ``aread``, ``aclose``), so the SSE tee and the buffered path
have one implementation for both clients. Tests drive the httpx path against
in-process fake upstreams and this one against a real local server.

Relay's own saturation must never look like a broken endpoint (relay
CLAUDE.md). With httpx that's ``PoolTimeout``. Here the connection budget is
a semaphore of our own: a request that can't get a connection within
``pool_timeout`` raises ``UpstreamSaturated``, which skips
``report_failure``. Anything that goes wrong talking to the upstream raises
``RetryableUpstreamError``, as httpx's errors do through
``classify_httpx_error``.
"""

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping

import aiohttp
import httpx
from aiohttp.helpers import get_env_proxy_for_url
from yarl import URL

from app.services.adapters.base import RetryableUpstreamError, UpstreamSaturated

# What a stream can raise mid-body, from either client.
STREAM_ERRORS: tuple[type[BaseException], ...] = (
    httpx.HTTPError, aiohttp.ClientError, TimeoutError)

# Never asked of the upstream. Relay reads bodies for usage and re-serves them,
# so a compressed reply would cost a decode for nothing (upstreams are mostly
# on this machine or a tunnel away), and aiohttp would otherwise add one.
_DROP = frozenset({"accept-encoding"})


class AiohttpResponse:
    """An upstream reply, holding one of the client's connections until
    ``aclose``."""

    __slots__ = ("_resp", "_release", "status_code", "headers")

    def __init__(self, resp: aiohttp.ClientResponse, release: Callable[[], None]):
        self._resp = resp
        self._release = release
        self.status_code: int = resp.status
        # Case-insensitive, like httpx's; ``items()`` keeps repeated headers.
        self.headers: Mapping[str, str] = resp.headers

    async def aiter_raw(self) -> AsyncIterator[bytes]:
        async for chunk in self._resp.content.iter_any():
            yield chunk

    async def aread(self) -> bytes:
        return await self._resp.read()

    async def aclose(self) -> None:
        # A body read to the end gives its connection back to the pool; one
        # cut short (the client left mid-stream) must not be reused.
        if self._resp.content.at_eof():
            self._resp.release()
        else:
            self._resp.close()
        self._release()


class AiohttpUpstream:
    def __init__(self, max_connections: int, connect_timeout: float,
                 read_timeout: float, pool_timeout: float,
                 keepalive_timeout: float = 4.0):
        self.max_connections = max(1, max_connections)
        self.pool_timeout = pool_timeout
        self._slots = asyncio.Semaphore(self.max_connections)
        self._timeout = aiohttp.ClientTimeout(
            total=None, sock_connect=connect_timeout, sock_read=read_timeout)
        self._keepalive_timeout = keepalive_timeout
        self._session: aiohttp.ClientSession | None = None
        # (scheme, host) -> (proxy, proxy auth) from HTTP(S)_PROXY / NO_PROXY.
        self._proxies: dict[tuple[str, str | None], tuple] = {}

    def _client(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession(
                # The semaphore is the limit; the connector only pools. Idle
                # connections are dropped before common servers drop them
                # (uvicorn after 5 s), so a reused one is rarely already closed.
                connector=aiohttp.TCPConnector(
                    limit=0, limit_per_host=0, ttl_dns_cache=300,
                    keepalive_timeout=self._keepalive_timeout),
                timeout=self._timeout,
                auto_decompress=False,
                # Forward the caller's headers, invent none.
                skip_auto_headers=("User-Agent", "Content-Type", "Accept-Encoding"),
                # A proxy keeps no cookies: one upstream's Set-Cookie must not
                # ride along on every other client's requests.
                cookie_jar=aiohttp.DummyCookieJar(),
                # Not trust_env: it reads ~/.netrc and looks up the proxy in
                # a worker thread on every request (two thread hand-offs each,
                # measured under a 4,000-request burst). The proxy settings
                # are read once per host instead (``_proxy``); netrc isn't
                # used, as each endpoint's own key is the upstream's auth.
                trust_env=False,
            )
        return self._session

    def _proxy(self, url: str) -> tuple:
        """HTTP(S)_PROXY / NO_PROXY for this URL's host, as httpx honours them."""
        u = URL(url)
        key = (u.scheme, u.host)
        hit = self._proxies.get(key)
        if hit is None:
            try:
                hit = get_env_proxy_for_url(u)
            except LookupError:
                hit = (None, None)
            self._proxies[key] = hit
        return hit

    async def send(self, method: str, url: str, headers: Mapping[str, str],
                   body: bytes | None) -> AiohttpResponse:
        try:
            if self._slots.locked():
                await asyncio.wait_for(self._slots.acquire(), self.pool_timeout)
            else:
                await self._slots.acquire()
        except TimeoutError:
            raise UpstreamSaturated(
                "relay connection pool exhausted: no free upstream connection "
                f"in {self.pool_timeout:g}s ({self.max_connections} in use)",
                status=503) from None
        released = False

        def release() -> None:
            nonlocal released
            if not released:
                released = True
                self._slots.release()

        sent = {k: v for k, v in headers.items() if k.lower() not in _DROP}
        proxy, proxy_auth = self._proxy(url)
        try:
            for attempt in (1, 2):
                try:
                    resp = await self._client().request(
                        method, url, data=body or None, allow_redirects=False,
                        headers=sent, proxy=proxy, proxy_auth=proxy_auth)
                    break
                except aiohttp.ServerDisconnectedError:
                    # The server closed a pooled connection as it was reused
                    # (its idle timeout raced ours), before any answer: one
                    # more try on a fresh connection, as relay already tries
                    # another endpoint before the first byte.
                    if attempt == 2:
                        raise
        except (aiohttp.ClientError, TimeoutError) as e:
            release()
            raise RetryableUpstreamError(f"{type(e).__name__}: {e}") from e
        except BaseException:
            release()
            raise
        return AiohttpResponse(resp, release)

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None
