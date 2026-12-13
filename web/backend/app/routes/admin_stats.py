"""Read plane: ECharts-shaped aggregates the dashboard polls."""

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

router = APIRouter(prefix="/admin/stats", tags=["stats"])


def _params(
    window: str | None = Query(default="24h"),
    from_ts: float | None = Query(default=None, alias="from"),
    to_ts: float | None = Query(default=None, alias="to"),
    endpoint_id: str | None = None,
    model: str | None = None,
) -> dict:
    return {"window": window, "from_ts": from_ts, "to_ts": to_ts,
            "endpoint_id": endpoint_id, "model": model}


@router.get("/summary")
async def summary(request: Request, p: dict = Depends(_params)):
    return await request.app.state.stats.summary(**p)


@router.get("/volume")
async def volume(request: Request, p: dict = Depends(_params),
                 detail: str = Query(default="summary")):
    return await request.app.state.stats.volume(**p, detail=detail)


@router.get("/tokens/timeseries")
async def tokens_timeseries(request: Request, p: dict = Depends(_params),
                            detail: str = Query(default="summary")):
    return await request.app.state.stats.tokens_timeseries(**p, detail=detail)


@router.get("/tokens/by-hour")
async def tokens_by_hour(request: Request, p: dict = Depends(_params)):
    return await request.app.state.stats.tokens_by_hour(**p)


@router.get("/tokens/by-day")
async def tokens_by_day(request: Request, p: dict = Depends(_params)):
    return await request.app.state.stats.tokens_by_day(**p)


@router.get("/by-model")
async def by_model(request: Request, p: dict = Depends(_params)):
    return await request.app.state.stats.by_model(**p)


@router.get("/by-endpoint")
async def by_endpoint(request: Request, p: dict = Depends(_params)):
    return await request.app.state.stats.by_endpoint(**p)


@router.get("/latency")
async def latency(request: Request, p: dict = Depends(_params)):
    return await request.app.state.stats.latency(**p)


@router.get("/recent")
async def recent(request: Request, limit: int = 90, group: str | None = None):
    """The latest requests; `group` = local, remote, cloud or agent keeps one kind of server."""
    return await request.app.state.stats.recent(limit, group)


@router.get("/live")
async def live(request: Request):
    """In-flight requests plus the admission gate's own view.

    ``in_flight`` counts everything relay is carrying (including requests
    still waiting for a slot); ``active``/``waiting`` split that into what is
    actually at an upstream versus queued, which is the difference between
    "the model server is slow" and "relay is about to start shedding".
    """
    return request.app.state.live_feed.snapshot()


@router.get("/live/stream")
async def live_stream(request: Request):
    """The same numbers as ``/live``, pushed as they change (server-sent
    events): first an ``event: snapshot`` with the whole series, then a
    ``data:`` message at most every 100 ms while anything moves, each with
    ``in_flight``, ``active``, ``waiting``, ``requests_total`` and the newest
    series ``point`` (one a second; a point with the last one's time replaces
    it). See ``services/live_feed.py`` for why this costs the proxy nothing."""
    return StreamingResponse(
        request.app.state.live_feed.stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
