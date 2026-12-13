"""Live concurrency pushed to dashboards as server-sent events.

The dashboards used to poll ``GET /admin/stats/live`` every 2–3 s, so the
"live" concurrency was up to three seconds old and jumped between samples.
This feed pushes the same numbers as they change, under three rules that keep
it off the hot path:

- **Nothing per request.** The proxy never touches the feed. Requests only
  move counters it already had (``LiveTracker``, ``AdmissionGate``); the feed
  reads them on its own clock.
- **Bounded, whatever the load.** One publisher task looks at most every
  ``interval`` (100 ms) and sends only when something changed: at most ten
  messages a second under any number of requests, each serialized once and
  shared by every viewer.
- **Free when nobody watches.** The publisher runs only while a viewer is
  connected. A slow viewer's queue holds one message, the newest; a viewer
  never makes relay buffer.

A long-lived response would hold up a restart (uvicorn waits for open
responses before it shuts down), so ``close`` ends every stream, and
``main.lifespan`` calls it on SIGTERM/SIGINT before uvicorn starts waiting.
Each stream also ends after ``max_age``; ``EventSource`` reconnects by itself.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Callable

from app.core import fastjson
from app.services.admission import AdmissionGate
from app.services.telemetry import LiveTracker

_PING = b": ping\n\n"


class LiveFeed:
    def __init__(self, live: LiveTracker, gate: AdmissionGate,
                 interval: float = 0.1, heartbeat: float = 15.0,
                 max_age: float = 600.0,
                 endpoints: Callable[[], dict] | None = None,
                 totals: Callable[[], dict] | None = None):
        self.live = live
        self.gate = gate
        # endpoint id -> [active, waiting, limit] for endpoints with their own
        # limit (ProxyService.endpoint_load).
        self.endpoints = endpoints or dict
        # What is written so far (TelemetryWriter.totals): a dashboard re-reads
        # its windowed stats when these move, instead of on a timer.
        self.totals = totals or dict
        self.interval = interval
        self.heartbeat = heartbeat
        self.max_age = max_age
        self._subs: set[asyncio.Queue] = set()
        self._task: asyncio.Task | None = None
        self._closed = False
        self.sent = 0  # messages published (tests, and a sanity check under load)

    @property
    def viewers(self) -> int:
        return len(self._subs)

    def snapshot(self) -> dict:
        """What ``GET /admin/stats/live`` returns, and a stream's first event."""
        return {**self.live.snapshot(self.gate.max_concurrency),
                **self.gate.snapshot(), "requests_total": self.live.requests_total,
                "endpoints": self.endpoints(), "written": self.totals()}

    def _state(self) -> dict:
        series = self.live.series
        return {"in_flight": len(self.live.in_flight), "active": self.gate.active,
                "waiting": self.gate.waiting,
                "requests_total": self.live.requests_total,
                "endpoints": self.endpoints(), "written": self.totals(),
                "point": list(series[-1]) if series else None}

    async def stream(self) -> AsyncIterator[bytes]:
        """One viewer's events: a ``snapshot`` (the whole series), then each
        change as a plain message, and a comment line when quiet so a dead
        connection is noticed."""
        if self._closed:
            return
        q: asyncio.Queue = asyncio.Queue(maxsize=1)
        self._subs.add(q)
        # The snapshot and the publisher's starting point are read together,
        # so the first change after the snapshot is the first message.
        first = b"retry: 2000\nevent: snapshot\ndata: " + fastjson.dumps(self.snapshot()) + b"\n\n"
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._publish(self._state()), name="live-feed")
        ends = time.monotonic() + self.max_age
        try:
            yield first
            while time.monotonic() < ends:
                try:
                    msg = await asyncio.wait_for(q.get(), self.heartbeat)
                except TimeoutError:
                    msg = _PING
                if msg is None:  # closing
                    return
                yield msg
        finally:
            self._subs.discard(q)

    async def _publish(self, last: dict) -> None:
        while self._subs and not self._closed:
            await asyncio.sleep(self.interval)
            state = self._state()
            if state == last:
                continue
            last = state
            msg = b"data: " + fastjson.dumps(state) + b"\n\n"
            self.sent += 1
            for q in self._subs:
                _offer(q, msg)

    def close(self) -> None:
        """End every stream now (shutdown); later viewers get nothing."""
        self._closed = True
        for q in self._subs:
            _offer(q, None)
        if self._task is not None:
            self._task.cancel()


def _offer(q: asyncio.Queue, msg: bytes | None) -> None:
    """Newest wins: a viewer that hasn't read the last message gets this one
    instead of both."""
    if q.full():
        q.get_nowait()
    q.put_nowait(msg)
