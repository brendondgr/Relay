"""A chat isn't stuck behind an eval (GAIFA relay-performance Phase 4).

- waiters are served by priority, then arrival, in the relay-wide gate and
  in an endpoint's own one
- an endpoint's max_concurrency keeps the queue in relay, holds a slot for
  the whole reply, gives it back when an attempt fails over, and running
  into it is relay's limit, never the endpoint's failure
- a probe that fails while the endpoint answers live requests isn't counted
"""

import asyncio

import httpx
from starlette.datastructures import Headers

from app.main import create_app
from app.schemas import EndpointCreate, EndpointTestResult
from app.services.admission import (
    BACKGROUND, INTERACTIVE, NORMAL, AdmissionGate, priority_of)

from test_load import _BlockingTransport, _request

CHAT = [(b"content-type", b"application/json"), (b"x-gaifa-purpose", b"chat")]
EVAL = CHAT + [(b"x-gaifa-priority", b"background")]


def test_priority_from_headers():
    assert priority_of(Headers({"X-GAIFA-Purpose": "chat"})) == INTERACTIVE
    assert priority_of(Headers({})) == NORMAL
    assert priority_of(Headers({"X-GAIFA-Purpose": "chat",
                                "X-GAIFA-Priority": "background"})) == BACKGROUND
    assert priority_of(Headers({"X-GAIFA-Priority": "interactive"})) == INTERACTIVE


async def test_waiters_are_served_by_priority_then_arrival():
    gate = AdmissionGate(1, queue_limit=10, queue_timeout=5)
    held = await gate.acquire()
    order: list[str] = []

    async def wait(name, prio):
        release = await gate.acquire(priority=prio)
        order.append(name)
        release()

    tasks = [asyncio.create_task(wait(n, p)) for n, p in (
        ("eval-1", BACKGROUND), ("other", NORMAL), ("eval-2", BACKGROUND),
        ("chat", INTERACTIVE))]
    await asyncio.sleep(0.01)
    assert gate.waiting == 4
    held()
    await asyncio.gather(*tasks)
    assert order == ["chat", "other", "eval-1", "eval-2"]
    assert gate.active == 0 and gate.waiting == 0


async def test_a_waiter_that_leaves_never_keeps_a_slot():
    gate = AdmissionGate(1, queue_limit=10, queue_timeout=5)
    held = await gate.acquire()
    gone = asyncio.create_task(gate.acquire())
    stays = asyncio.create_task(gate.acquire())
    await asyncio.sleep(0.01)
    gone.cancel()
    await asyncio.sleep(0.01)
    held()
    (await stays)()
    assert gate.active == 0 and gate.waiting == 0
    # And no newcomer jumps ahead of a waiter: the fast path needs an empty queue.
    a = await gate.acquire()
    b = asyncio.create_task(gate.acquire(priority=BACKGROUND))
    await asyncio.sleep(0.01)
    assert gate.waiting == 1
    a()
    (await b)()
    assert gate.active == 0


async def _app_with(cfg, oc_cfg, transport):
    app = create_app(cfg, oc_cfg)
    ctx = app.router.lifespan_context(app)
    await ctx.__aenter__()
    app.state.proxy.http = httpx.AsyncClient(transport=transport, timeout=30.0)
    return app, ctx


async def test_endpoint_limit_queues_chats_first_and_holds_for_the_reply(cfg, oc_cfg):
    transport = _BlockingTransport()
    app, ctx = await _app_with(cfg, oc_cfg, transport)
    try:
        ep = app.state.router.create(EndpointCreate(
            name="skynet", base_url="http://up/v1", max_concurrency=1))
        proxy = app.state.proxy
        body = {"model": "auto", "messages": [{"role": "user", "content": "hi"}]}
        first = asyncio.create_task(proxy.handle(_request(body, EVAL), "chat/completions"))
        await asyncio.sleep(0.05)
        evals = [asyncio.create_task(proxy.handle(_request(body, EVAL), "chat/completions"))
                 for _ in range(3)]
        await asyncio.sleep(0.05)
        chat = asyncio.create_task(proxy.handle(_request(body, CHAT), "chat/completions"))
        await asyncio.sleep(0.05)
        gate = proxy.endpoint_gates[ep["id"]]
        assert gate.active == 1 and gate.waiting == 4
        # Relay-wide, all five are admitted: the queue is the endpoint's.
        assert proxy.gate.active == 5
        assert app.state.live_feed.snapshot()["endpoints"][ep["id"]] == [1, 4, 1]

        done_order = []
        for t, name in [(first, "first"), (chat, "chat"), *[(e, "eval") for e in evals]]:
            t.add_done_callback(lambda _t, n=name: done_order.append(n))
        transport.release.set()  # every held reply now answers, one slot at a time
        await asyncio.gather(first, chat, *evals)
        assert done_order[:2] == ["first", "chat"]
        assert gate.active == 0 and gate.waiting == 0 and proxy.gate.active == 0
    finally:
        await ctx.__aexit__(None, None, None)


async def test_endpoint_limit_sheds_without_blaming_the_endpoint(cfg, oc_cfg):
    transport = _BlockingTransport()
    app, ctx = await _app_with(cfg, oc_cfg, transport)
    try:
        ep = app.state.router.create(EndpointCreate(
            name="up", base_url="http://up/v1", max_concurrency=1))
        app.state.router.report_success(ep["id"], source="probe")
        proxy = app.state.proxy
        proxy.gate.queue_timeout = 0.05  # endpoint gates take the relay's numbers
        body = {"model": "auto", "messages": [{"role": "user", "content": "hi"}]}
        held = asyncio.create_task(proxy.handle(_request(body, CHAT), "chat/completions"))
        await asyncio.sleep(0.02)
        resp = await proxy.handle(_request(body, CHAT), "chat/completions")
        assert resp.status_code == 429 and "busy" in resp.body.decode()
        st = app.state.router.state[ep["id"]]
        assert st.health == "healthy" and st.consecutive_fails == 0
        transport.release.set()
        assert (await held).status_code == 200
        assert proxy.endpoint_gates[ep["id"]].active == 0
    finally:
        await ctx.__aexit__(None, None, None)


async def test_failover_gives_the_endpoint_slot_back(cfg, oc_cfg, monkeypatch):
    from fake_upstream import RoutingTransport, make_upstream

    upstream, _ = make_upstream()
    app, ctx = await _app_with(cfg, oc_cfg, RoutingTransport(upstream))
    try:
        bad = app.state.router.create(EndpointCreate(
            name="bad", base_url="http://flaky/v1", priority=200, max_concurrency=2))
        app.state.router.create(EndpointCreate(name="good", base_url="http://good/v1"))
        for eid in list(app.state.router.state):
            app.state.router.report_success(eid, source="probe")
        resp = await app.state.proxy.handle(_request(
            {"model": "auto", "messages": [{"role": "user", "content": "hi"}]}, CHAT),
            "chat/completions")
        assert resp.status_code == 200
        assert app.state.proxy.endpoint_gates[bad["id"]].active == 0
    finally:
        await ctx.__aexit__(None, None, None)


def test_limit_is_set_and_cleared_through_the_api(client):
    r = client.post("/admin/endpoints", json={
        "name": "s", "base_url": "http://s/v1", "max_concurrency": 32})
    assert r.status_code == 201 and r.json()["max_concurrency"] == 32
    eid = r.json()["id"]
    r = client.patch(f"/admin/endpoints/{eid}", json={"max_concurrency": 16})
    assert r.json()["max_concurrency"] == 16
    r = client.patch(f"/admin/endpoints/{eid}", json={"max_concurrency": 0})
    assert r.json()["max_concurrency"] is None
    assert client.app.state.router.endpoints[eid]["max_concurrency"] is None


async def test_a_busy_endpoints_failed_probe_is_not_counted(cfg, oc_cfg):
    app = create_app(cfg, oc_cfg)
    async with app.router.lifespan_context(app):
        router, prober = app.state.router, app.state.prober
        ep = router.create(EndpointCreate(name="sky", base_url="http://sky/v1"))
        router.report_success(ep["id"], source="probe")

        async def timed_out(eid):
            return EndpointTestResult(ok=False, latency_ms=5000, error="ReadTimeout")
        prober.probe_endpoint = timed_out

        router.note_alive(ep["id"])  # a live request just got its first byte
        for _ in range(4):
            await prober.probe_and_report(ep["id"])
        assert router.state[ep["id"]].health == "healthy"

        router.state[ep["id"]].last_alive_ts = 0  # quiet since long ago
        router.state[ep["id"]].last_ok_ts = 0
        for _ in range(3):
            await prober.probe_and_report(ep["id"])
        assert router.state[ep["id"]].health == "failed"
