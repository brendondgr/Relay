"""The openai passthrough on its aiohttp client (services/upstream.py).

Everything else in this suite drives the passthrough through httpx against
in-process fakes. These run the production client against a real local
server, for what only it can get wrong: the bytes on the wire, connections
given back (or not reused) when a reply ends early, and relay's own
connection budget running out without blaming the endpoint.
"""

import asyncio
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from app.main import create_app
from app.schemas import EndpointCreate
from app.services.upstream import AiohttpUpstream

from test_load import _request

DELTAS = 4


def _upstream_app(seen: list[dict], hold: asyncio.Event) -> web.Application:
    async def chat(req: web.Request) -> web.StreamResponse:
        body = await req.json()
        seen.append({"body": body, "headers": dict(req.headers)})
        model = body.get("model")
        if model == "cookie":
            resp = web.json_response({"choices": [], "usage": {}})
            resp.set_cookie("session", "client-a-secret")
            return resp
        if model == "boom":
            return web.json_response({"error": {"message": "kaput"}}, status=500)
        if not body.get("stream"):
            return web.json_response({
                "id": "x", "model": model,
                "choices": [{"message": {"role": "assistant", "content": "hello"}}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}})
        resp = web.StreamResponse(headers={"content-type": "text/event-stream"})
        await resp.prepare(req)
        for i in range(DELTAS):
            await resp.write(b'data: {"choices":[{"delta":{"content":"tok%d"}}]}\n\n' % i)
            if model == "slow" and i == 0:
                await hold.wait()
        await resp.write(b'data: {"choices":[],"usage":{"prompt_tokens":7,'
                         b'"completion_tokens":4,"total_tokens":11}}\n\n')
        await resp.write(b"data: [DONE]\n\n")
        return resp

    async def models(_req: web.Request) -> web.Response:
        return web.json_response({"data": [{"id": "m"}]})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", chat)
    app.router.add_get("/v1/models", models)
    return app


@pytest.fixture
def aio_cfg(cfg):
    return cfg.model_copy(update={"upstream_client": "aiohttp"})


async def _rows(app, n: int) -> list[dict]:
    for _ in range(150):
        rows = await app.state.db.aquery("SELECT * FROM requests ORDER BY ts")
        if len(rows) >= n:
            return rows
        await asyncio.sleep(0.02)
    raise AssertionError(f"telemetry rows never reached {n}")


async def _setup(aio_cfg, oc_cfg, srv: TestServer):
    app = create_app(aio_cfg, oc_cfg)
    ctx = app.router.lifespan_context(app)
    await ctx.__aenter__()
    ep = app.state.router.create(EndpointCreate(
        name="up", base_url=f"http://127.0.0.1:{srv.port}/v1"))
    app.state.router.report_success(ep["id"], source="probe")
    return app, ctx, ep


def _chat(model="auto", stream=False):
    return _request({"model": model, "stream": stream,
                     "messages": [{"role": "user", "content": "hi"}]},
                    headers=[(b"content-type", b"application/json"),
                             (b"accept-encoding", b"gzip, br")])


async def _drain(resp) -> bytes:
    out = b""
    async for chunk in resp.body_iterator:
        out += chunk if isinstance(chunk, bytes) else chunk.encode()
    return out


async def test_stream_passes_through_and_records_usage(aio_cfg, oc_cfg):
    seen: list[dict] = []
    async with TestServer(_upstream_app(seen, asyncio.Event())) as srv:
        app, ctx, _ = await _setup(aio_cfg, oc_cfg, srv)
        try:
            assert isinstance(app.state.proxy.upstream, AiohttpUpstream)
            resp = await app.state.proxy.handle(_chat(stream=True), "chat/completions")
            text = (await _drain(resp)).decode()
            assert text.count("data:") == DELTAS + 2 and "data: [DONE]" in text
            # One parse, one write: the injected option reached the upstream,
            # and nothing asked it to compress what relay reads back.
            sent = seen[-1]
            assert sent["body"]["stream_options"] == {"include_usage": True}
            assert "Accept-Encoding" not in sent["headers"]
            row = (await _rows(app, 1))[-1]
            assert row["ok"] == 1 and row["stream"] == 1
            assert row["prompt_tokens"] == 7 and row["completion_tokens"] == 4
            assert row["ttft_ms"] > 0
            up = app.state.proxy.upstream
            assert up._slots._value == up.max_connections
            assert app.state.proxy.gate.active == 0 and app.state.live.in_flight == {}
        finally:
            await ctx.__aexit__(None, None, None)


async def test_buffered_reply_is_verbatim(aio_cfg, oc_cfg):
    seen: list[dict] = []
    async with TestServer(_upstream_app(seen, asyncio.Event())) as srv:
        app, ctx, _ = await _setup(aio_cfg, oc_cfg, srv)
        try:
            resp = await app.state.proxy.handle(_chat(), "chat/completions")
            assert resp.status_code == 200
            assert json.loads(resp.body)["usage"]["total_tokens"] == 10
            row = (await _rows(app, 1))[-1]
            assert row["ok"] == 1 and row["completion_tokens"] == 3
        finally:
            await ctx.__aexit__(None, None, None)


async def test_upstream_errors_are_the_endpoints_and_free_the_connection(aio_cfg, oc_cfg):
    seen: list[dict] = []
    async with TestServer(_upstream_app(seen, asyncio.Event())) as srv:
        app, ctx, ep = await _setup(aio_cfg, oc_cfg, srv)
        try:
            # Failed before the first byte, and no other endpoint to try.
            resp = await app.state.proxy.handle(_chat(model="boom"), "chat/completions")
            assert resp.status_code == 503
            assert app.state.router.state[ep["id"]].consecutive_fails == 1
            # Nothing listens on a port the server just gave up.
            dead = app.state.router.create(EndpointCreate(
                name="dead", base_url="http://127.0.0.1:9/v1", alias="dead"))
            resp = await app.state.proxy.handle(_chat(model="dead"), "chat/completions")
            assert resp.status_code == 502
            assert app.state.router.state[dead["id"]].consecutive_fails == 1
            up = app.state.proxy.upstream
            assert up._slots._value == up.max_connections
        finally:
            await ctx.__aexit__(None, None, None)


async def test_own_connection_budget_is_saturation_not_failure(aio_cfg, oc_cfg):
    """The aiohttp twin of the PoolTimeout rule: relay out of connections
    answers 503 + Retry-After and leaves the endpoint healthy."""
    seen: list[dict] = []
    hold = asyncio.Event()
    async with TestServer(_upstream_app(seen, hold)) as srv:
        app, ctx, ep = await _setup(aio_cfg, oc_cfg, srv)
        try:
            await app.state.proxy.upstream.close()
            app.state.proxy.upstream = AiohttpUpstream(
                1, connect_timeout=2, read_timeout=5, pool_timeout=0.1)
            held = await app.state.proxy.handle(_chat(model="slow", stream=True),
                                                "chat/completions")
            for _ in range(3):
                resp = await app.state.proxy.handle(_chat(), "chat/completions")
                assert resp.status_code == 503 and resp.headers["Retry-After"] == "1"
            state = app.state.router.state[ep["id"]]
            assert state.health == "healthy" and state.consecutive_fails == 0
            hold.set()
            await _drain(held)
            resp = await app.state.proxy.handle(_chat(), "chat/completions")
            assert resp.status_code == 200
        finally:
            await ctx.__aexit__(None, None, None)


async def test_client_leaving_mid_stream_drops_the_connection(aio_cfg, oc_cfg):
    seen: list[dict] = []
    async with TestServer(_upstream_app(seen, asyncio.Event())) as srv:
        app, ctx, _ = await _setup(aio_cfg, oc_cfg, srv)
        try:
            resp = await app.state.proxy.handle(_chat(model="slow", stream=True),
                                                "chat/completions")
            it = resp.body_iterator
            assert b"tok0" in await it.__anext__()
            await it.aclose()  # what Starlette does when the client goes away
            up = app.state.proxy.upstream
            assert up._slots._value == up.max_connections
            assert app.state.proxy.gate.active == 0 and app.state.live.in_flight == {}
            row = (await _rows(app, 1))[-1]
            assert row["ok"] == 0 and row["error"] == "client disconnected"
        finally:
            await ctx.__aexit__(None, None, None)


async def test_no_cookie_or_proxy_lookup_carries_between_requests(aio_cfg, oc_cfg):
    """A proxy keeps no cookies: one client's Set-Cookie must not ride along
    on the next client's request. And proxy settings are read once per host."""
    seen: list[dict] = []
    async with TestServer(_upstream_app(seen, asyncio.Event())) as srv:
        app, ctx, _ = await _setup(aio_cfg, oc_cfg, srv)
        try:
            await app.state.proxy.handle(_chat(model="cookie"), "chat/completions")
            await app.state.proxy.handle(_chat(), "chat/completions")
            assert "Cookie" not in seen[-1]["headers"]
            assert len(app.state.proxy.upstream._proxies) == 1
        finally:
            await ctx.__aexit__(None, None, None)
