"""Fast fake OpenAI upstream: streams TOKENS SSE events, one every TOKEN_MS."""
import asyncio, json, os
from starlette.applications import Starlette
from starlette.responses import StreamingResponse, JSONResponse
from starlette.routing import Route
TOK = int(os.environ.get("TOKENS", "300")); MS = float(os.environ.get("TOKEN_MS", "20")) / 1000
async def models(req): return JSONResponse({"object": "list", "data": [{"id": "stub-model", "object": "model"}]})
async def chat(req):
    body = await req.json()
    async def gen():
        await asyncio.sleep(0.05)
        for i in range(TOK):
            ev = {"id": "x", "object": "chat.completion.chunk", "model": "stub-model",
                  "choices": [{"index": 0, "delta": {"content": f"tok{i} "}}]}
            yield b"data: " + json.dumps(ev).encode() + b"\n\n"
            await asyncio.sleep(MS)
        yield b'data: {"choices":[],"usage":{"prompt_tokens":100,"completion_tokens":%d,"total_tokens":%d}}\n\n' % (TOK, TOK + 100)
        yield b"data: [DONE]\n\n"
    if body.get("stream"):
        return StreamingResponse(gen(), media_type="text/event-stream")
    await asyncio.sleep(TOK * MS)
    return JSONResponse({"choices": [{"message": {"role": "assistant", "content": "ok"}}], "usage": {"prompt_tokens": 1, "completion_tokens": TOK, "total_tokens": TOK + 1}})
app = Starlette(routes=[Route("/v1/models", models), Route("/models", models), Route("/v1/chat/completions", chat, methods=["POST"])])
