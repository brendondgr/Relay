"""FastAPI application factory and lifespan wiring.

Boot order: logging -> DB -> settings -> telemetry writer + live tracker ->
(router registry, health prober, tunnel supervisor attach in later modules)
-> the OpenCode endpoint reconcile -> background housekeeping (live sampler,
retention pruning). In production the built dashboard (web/frontend/dist) is
served statically from "/".
"""

import asyncio
import resource
import signal
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from app import __version__
from app.config import Config, OpenCodeConfig, config, opencode_config
from app.core.cors import DynamicCors
from app.core.logging import get_logger, setup_logging
from app.db import Database
from app.routes import (
    admin_endpoints,
    admin_hub,
    admin_registrations,
    admin_settings,
    admin_stats,
    admin_tunnels,
    v1,
)
from app.services.health import HealthProber
from app.services.live_feed import LiveFeed
from app.services.discovery import Discovery
from app.services.model_facts import ModelFacts
from app.services.opencode_boot import discover_models, ensure_endpoint
from app.services.proxy import ProxyService
from app.services.router import Router
from app.services.settings_store import SettingsStore
from app.services.stats import StatsService
from app.services.telemetry import LiveTracker, TelemetryWriter
from app.services.tunnel_sessions import TunnelSessionManager
from app.services.tunnels import TunnelManager
from app.services.upstream import AiohttpUpstream

log = get_logger("app")

_SAMPLE_INTERVAL = 1.0  # one concurrency point a second (telemetry.SERIES_STEP_MS)
_PRUNE_INTERVAL = 3600.0


async def _housekeeping(app: FastAPI) -> None:
    last_prune = 0.0
    while True:
        await asyncio.sleep(_SAMPLE_INTERVAL)
        app.state.live.sample()
        now = asyncio.get_event_loop().time()
        if now - last_prune > _PRUNE_INTERVAL:
            last_prune = now
            retention = app.state.settings.current.retention_days
            try:
                await app.state.telemetry.prune(retention)
            except Exception:
                log.exception("retention prune failed")


def _close_feed_on_exit(feed: LiveFeed):
    """End the dashboards' live streams the moment a stop is asked for.

    uvicorn waits for every open response before it shuts down, and a live
    stream never ends by itself, so an open dashboard would hold every restart
    until the supervisor's kill. uvicorn's own SIGTERM/SIGINT handler is
    chained, not replaced. Off the main thread (tests) there are no signals to
    hook. Returns the undo.
    """
    loop = asyncio.get_running_loop()
    saved: list[tuple[int, object]] = []
    for sig in (signal.SIGTERM, signal.SIGINT):
        prev = signal.getsignal(sig)
        if not callable(prev):
            continue

        def on_exit(signum, frame, prev=prev):
            loop.call_soon_threadsafe(feed.close)
            prev(signum, frame)

        try:
            signal.signal(sig, on_exit)
        except ValueError:  # not the main thread
            break
        saved.append((sig, prev))

    def restore() -> None:
        for sig, prev in saved:
            signal.signal(sig, prev)
    return restore


def _raise_fd_limit() -> tuple[int, int]:
    """Open as many sockets as the system allows.

    Every proxied stream holds two (the client's and the upstream's), and a
    systemd service starts with a soft limit of 1024 open files: the installed
    relay could carry ~500 streams before accept() failed with EMFILE. The
    hard limit is the system's real ceiling, and a process may raise its own
    soft limit to it. Returns (before, after).
    """
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    want = hard if hard != resource.RLIM_INFINITY else 1_048_576
    if soft != resource.RLIM_INFINITY and soft < want:
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
            return soft, want
        except (ValueError, OSError):
            pass
    return soft, soft


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = app.state.cfg
    fd_before, fd_limit = _raise_fd_limit()
    # The pool has to be at least as wide as the admission gate, plus room for
    # the extra calls a single logical request makes (OpenCode does session
    # create -> message -> delete). A pool narrower than the gate turns relay's
    # own saturation into PoolTimeouts that the health state machine reads as
    # a broken endpoint — see UpstreamSaturated.
    pool_max = cfg.pool_connections or (cfg.max_concurrency * 2 + 32)
    keepalive = cfg.pool_keepalive or max(32, cfg.max_concurrency // 2)
    app.state.http = httpx.AsyncClient(
        timeout=httpx.Timeout(
            connect=cfg.connect_timeout, read=cfg.read_timeout,
            write=cfg.write_timeout, pool=cfg.pool_timeout),
        limits=httpx.Limits(max_connections=pool_max,
                            max_keepalive_connections=keepalive),
    )
    # Probes get their own small pool. Sharing the proxy's is how a burst of
    # traffic used to fail the health check for the very endpoint serving it:
    # probes queued behind proxied requests, timed out, and three of those in
    # a row dropped a healthy endpoint out of rotation. Health has to be
    # measurable precisely when relay is busiest.
    app.state.probe_http = httpx.AsyncClient(
        timeout=httpx.Timeout(cfg.probe_timeout, pool=cfg.probe_timeout),
        limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
    )
    app.state.prober = HealthProber(
        app.state.router, app.state.probe_http,
        interval=cfg.probe_interval, timeout=cfg.probe_timeout)
    # Model facts ride the probe pool too: they are reads of the upstream's
    # own metadata, and must not queue behind proxied traffic either.
    app.state.facts = ModelFacts(app.state.router, app.state.probe_http)
    # Live model lists (GAIFA plan llm-servers 1.2), on the probe pool too.
    app.state.discovery = Discovery(app.state.router, app.state.probe_http)
    app.state.proxy = ProxyService(
        app.state.http, app.state.router, app.state.telemetry,
        app.state.live, app.state.settings,
        max_concurrency=cfg.max_concurrency,
        queue_limit=cfg.queue_limit, queue_timeout=cfg.queue_timeout,
        max_body_bytes=cfg.max_body_bytes, facts=app.state.facts,
        cloud_requires_purpose=cfg.cloud_requires_purpose)
    app.state.proxy.discovery = app.state.discovery
    # The openai passthrough's own client (relay-performance 2.1): the same
    # connection budget and timeouts as the httpx pool above, a fraction of
    # its CPU per streamed token. Only that adapter uses it.
    if cfg.upstream_client == "aiohttp":
        app.state.proxy.upstream = AiohttpUpstream(
            pool_max, connect_timeout=cfg.connect_timeout,
            read_timeout=cfg.read_timeout, pool_timeout=cfg.pool_timeout)
    app.state.live_feed = LiveFeed(app.state.live, app.state.proxy.gate,
                                   endpoints=app.state.proxy.endpoint_load,
                                   totals=app.state.telemetry.totals)
    restore_signals = _close_feed_on_exit(app.state.live_feed)
    app.state.tunnels = TunnelManager(app.state.db, app.state.http)
    app.state.tunnel_sessions = TunnelSessionManager()
    await app.state.telemetry.start()
    await app.state.prober.start()
    # Do NOT auto-connect tunnels on boot: interactive tunnels are connected
    # manually from the Endpoints UI, and legacy tunnels are opt-in.
    await app.state.tunnels.start_supervisor(autostart=False)
    # Registered here rather than by a setup script: every way of starting
    # relay should end up with the same agent endpoint (see opencode_boot).
    agent_id = ensure_endpoint(app)
    discovery = (asyncio.create_task(discover_models(app, agent_id),
                                     name="opencode-discovery")
                 if agent_id else None)
    task = asyncio.create_task(_housekeeping(app), name="housekeeping")
    listing = asyncio.create_task(app.state.discovery.refresh_listed(), name="model-lists")
    log.info("relay started", extra={"data": {
        "version": __version__, "port": app.state.cfg.port,
        "db": str(app.state.cfg.db_path),
        "max_concurrency": cfg.max_concurrency,
        "queue_limit": cfg.queue_limit,
        "pool_connections": pool_max,
        "open_files": fd_limit, "open_files_was": fd_before}})
    # relay has no auth layer, and an agent endpoint runs shell commands and
    # edits files on its host by design. On a non-loopback bind that makes the
    # port a remote shell for anyone who can reach it. Loud, once, at boot —
    # quietly proxying it would be worse.
    agents = [r["name"] for r in app.state.router.endpoints.values()
              if (r.get("protocol") or "openai") != "openai"]
    if agents and cfg.host not in ("127.0.0.1", "::1", "localhost"):
        log.warning(
            "agent endpoints are reachable, unauthenticated, from the network:"
            " anyone who can reach this port can run shell commands on the"
            " OpenCode host. Set RELAY_HOST=127.0.0.1 to keep it local.",
            extra={"data": {"endpoints": agents, "host": cfg.host}})
    try:
        yield
    finally:
        app.state.live_feed.close()
        restore_signals()
        task.cancel()
        listing.cancel()
        await app.state.proxy.gpu.close()
        if discovery:
            discovery.cancel()
        await app.state.tunnel_sessions.shutdown()
        await app.state.tunnels.stop_supervisor()
        await app.state.prober.stop()
        await app.state.facts.close()
        await app.state.telemetry.stop()
        await app.state.http.aclose()
        if app.state.proxy.upstream is not None:
            await app.state.proxy.upstream.close()
        await app.state.probe_http.aclose()
        app.state.db.close()
        log.info("relay stopped")


def create_app(cfg: Config | None = None,
               oc_cfg: OpenCodeConfig | None = None) -> FastAPI:
    cfg = cfg or config
    setup_logging(cfg.log_dir, cfg.log_level)

    app = FastAPI(title="relay", version=__version__, lifespan=lifespan)
    app.state.cfg = cfg
    app.state.opencode = oc_cfg or opencode_config
    app.state.db = Database(cfg.db_path, threads=cfg.db_threads)
    app.state.settings = SettingsStore(app.state.db, boot_port=cfg.port)
    app.state.telemetry = TelemetryWriter(app.state.db)
    app.state.live = LiveTracker()
    app.state.router = Router(
        app.state.db, unhealthy_after=cfg.unhealthy_after,
        recover_after=cfg.recover_after)
    app.state.stats = StatsService(app.state.db, app.state.live)

    # Dynamic CORS honoring the live "allow_cors" setting; admin/stats traffic
    # is same-origin so this mainly serves /v1 browser clients. A plain ASGI
    # middleware, not ``@app.middleware("http")``: Starlette's BaseHTTPMiddleware
    # pipes every streamed chunk through an extra anyio memory stream and task,
    # which was the largest single cost per SSE event under load.
    # Added first, so it sits inside CORS (the last added is the outermost).
    app.add_middleware(v1.V1Shortcut)
    app.add_middleware(DynamicCors, enabled=lambda: app.state.settings.current.allow_cors)

    @app.get("/health")
    async def health() -> dict:
        return {
            "status": "ok",
            "version": __version__,
            "uptime_s": round(app.state.settings.uptime_s(), 1),
        }

    app.include_router(v1.router)
    app.include_router(admin_endpoints.router)
    app.include_router(admin_settings.router)
    app.include_router(admin_stats.router)
    app.include_router(admin_tunnels.router)
    app.include_router(admin_registrations.router)
    app.include_router(admin_hub.router)

    _mount_static_dashboard(app, cfg)
    return app


def _mount_static_dashboard(app: FastAPI, cfg: Config) -> None:
    """Serve the built Astro dashboard from / when dist exists."""
    if not cfg.frontend_dist.is_dir():
        log.info("frontend dist not found; API-only mode",
                 extra={"data": {"path": str(cfg.frontend_dist)}})
        return
    from fastapi.staticfiles import StaticFiles

    class DashboardFiles(StaticFiles):
        """The built dashboard, with cache headers that follow a rebuild.

        Without any, a browser may reuse a stale ``index.html`` (heuristic
        caching off Last-Modified) and run the previous build's code after an
        update. The page is revalidated on every load (an unchanged one is a
        304); ``_astro/`` files carry a content hash in their name, so they
        can be kept for good."""

        def file_response(self, full_path, stat_result, scope, status_code=200):
            resp = super().file_response(full_path, stat_result, scope, status_code)
            immutable = "/_astro/" in str(full_path).replace("\\", "/")
            resp.headers["Cache-Control"] = (
                "public, max-age=31536000, immutable" if immutable else "no-cache")
            return resp

    app.mount(
        "/", DashboardFiles(directory=cfg.frontend_dist, html=True), name="dashboard"
    )
    log.info("serving dashboard", extra={"data": {"path": str(cfg.frontend_dist)}})


app = create_app()
