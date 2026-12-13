"""The dashboards' live stream (services/live_feed.py): pushed as it
changes, bounded whatever the load, free with no viewer, and never in the
way of a shutdown."""

import asyncio
import json

from app.services.admission import AdmissionGate
from app.services.live_feed import LiveFeed
from app.services.telemetry import LiveTracker


def _events(chunk: bytes) -> tuple[str | None, dict]:
    kind, data = None, None
    for line in chunk.decode().splitlines():
        if line.startswith("event: "):
            kind = line[7:]
        elif line.startswith("data: "):
            data = json.loads(line[6:])
    return kind, data


async def test_snapshot_first_then_changes():
    live, gate = LiveTracker(), AdmissionGate(4)
    feed = LiveFeed(live, gate, interval=0.01)
    s = feed.stream()
    kind, snap = _events(await s.__anext__())
    assert kind == "snapshot" and snap["in_flight"] == 0
    assert snap["max_concurrency"] == 4 and "series" in snap

    release = await gate.acquire()
    live.start("a", {"model": "m"})
    kind, msg = _events(await asyncio.wait_for(s.__anext__(), 1))
    assert kind is None
    assert msg["in_flight"] == 1 and msg["active"] == 1 and msg["requests_total"] == 1
    assert msg["point"][1] == 1
    live.finish("a")
    release()
    _, msg = _events(await asyncio.wait_for(s.__anext__(), 1))
    assert msg["in_flight"] == 0 and msg["active"] == 0
    await s.aclose()
    assert feed.viewers == 0


async def test_a_burst_is_coalesced_not_queued():
    """A thousand requests starting at once is a handful of messages, and a
    viewer that doesn't read holds one message, the newest."""
    live, gate = LiveTracker(), AdmissionGate(4)
    feed = LiveFeed(live, gate, interval=0.02)
    s = feed.stream()
    await s.__anext__()
    for i in range(1000):
        live.start(f"r{i}", {})
    await asyncio.sleep(0.1)
    _, msg = _events(await asyncio.wait_for(s.__anext__(), 1))
    assert msg["in_flight"] == 1000
    assert feed.sent <= 3
    await s.aclose()


async def test_publisher_runs_only_while_watched():
    live, gate = LiveTracker(), AdmissionGate(4)
    feed = LiveFeed(live, gate, interval=0.01)
    assert feed._task is None
    s = feed.stream()
    await s.__anext__()
    assert feed._task is not None and not feed._task.done()
    await s.aclose()
    live.start("a", {})
    await asyncio.sleep(0.05)
    assert feed._task.done() and feed.sent == 0


async def test_close_ends_every_stream():
    live, gate = LiveTracker(), AdmissionGate(4)
    feed = LiveFeed(live, gate, interval=0.01, heartbeat=30)
    streams = [feed.stream() for _ in range(3)]
    for s in streams:
        await s.__anext__()
    feed.close()
    for s in streams:
        try:
            await asyncio.wait_for(s.__anext__(), 1)
            raise AssertionError("stream kept going after close")
        except StopAsyncIteration:
            pass
    assert [c async for c in feed.stream()] == []  # later viewers get nothing


async def test_quiet_stream_sends_heartbeats():
    feed = LiveFeed(LiveTracker(), AdmissionGate(4), interval=0.01, heartbeat=0.05)
    s = feed.stream()
    await s.__anext__()
    assert await asyncio.wait_for(s.__anext__(), 1) == b": ping\n\n"
    await s.aclose()


def test_live_routes(client):
    snap = client.get("/admin/stats/live").json()
    assert {"in_flight", "active", "waiting", "series", "requests_total"} <= snap.keys()
    client.app.state.live_feed.max_age = 0  # one snapshot, then the stream ends
    with client.stream("GET", "/admin/stats/live/stream") as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        body = b"".join(r.iter_bytes())
    kind, data = _events(body)
    assert kind == "snapshot" and data["in_flight"] == 0


async def test_written_totals_move_once_rows_are_on_disk(cfg, oc_cfg):
    """A dashboard refetches its windowed stats when `written` moves, so it
    must move only after the rows (and rollups) are committed."""
    from app.main import create_app
    from app.services.telemetry import RequestRecord

    app = create_app(cfg, oc_cfg)
    async with app.router.lifespan_context(app):
        feed, tw = app.state.live_feed, app.state.telemetry
        assert feed.snapshot()["written"] == {
            "requests": 0, "errors": 0, "prompt_tokens": 0, "completion_tokens": 0}
        tw.submit(RequestRecord(id="r1", ts=1.0, route="chat.completions", stream=True,
                                ok=True, prompt_tokens=7, completion_tokens=5))
        tw.submit(RequestRecord(id="r2", ts=1.0, route="chat.completions", stream=False,
                                ok=False))
        await tw.flush()
        assert feed.snapshot()["written"] == {
            "requests": 2, "errors": 1, "prompt_tokens": 7, "completion_tokens": 5}
        rows = await app.state.db.aquery("SELECT COUNT(*) AS n FROM requests")
        assert rows[0]["n"] == 2
