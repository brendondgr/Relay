"""Lean Python ceiling: aiohttp server + aiohttp client (C parsers), uvloop, orjson; same work as the Rust proxy."""
import os, time, orjson, uvloop, asyncio
from aiohttp import web, ClientSession, TCPConnector, ClientTimeout
UP = os.environ.get("UPSTREAM", "http://127.0.0.1:9199"); TAIL = 65536
async def health(req): return web.json_response({"status": "ok"})
async def chat(req):
    t0 = time.perf_counter(); body = orjson.loads(await req.read())
    stream = bool(body.get("stream")); body["model"] = "stub-model"
    if stream: body.setdefault("stream_options", {"include_usage": True})
    async with req.app["s"].post(UP + req.path, data=orjson.dumps(body), headers={"content-type": "application/json"}) as up:
        resp = web.StreamResponse(status=up.status, headers={"content-type": up.headers.get("content-type", "text/event-stream")})
        await resp.prepare(req)
        tail = bytearray(); events = 0; ttft = None
        async for chunk in up.content.iter_any():
            if ttft is None: ttft = time.perf_counter() - t0
            events += chunk.count(b"data:"); tail += chunk
            if len(tail) > 2 * TAIL: del tail[:-TAIL]
            await resp.write(chunk)
        for line in bytes(tail[-TAIL:]).split(b"\n"):
            if line.startswith(b"data: ") and b'"usage"' in line:
                try: orjson.loads(line[6:])
                except orjson.JSONDecodeError: pass
        await resp.write_eof(); return resp
async def make():
    app = web.Application(client_max_size=8 << 20)
    async def ctx(app):
        app["s"] = ClientSession(connector=TCPConnector(limit=0, limit_per_host=0), timeout=ClientTimeout(total=None)); yield; await app["s"].close()
    app.cleanup_ctx.append(ctx); app.router.add_get("/health", health); app.router.add_post("/v1/chat/completions", chat); return app
uvloop.install(); web.run_app(make(), host="127.0.0.1", port=int(os.environ.get("PORT", 4399)), access_log=None, print=None)
