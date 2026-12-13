"""CORS that follows the live ``allow_cors`` setting, as raw ASGI.

Starlette's ``@app.middleware("http")`` (BaseHTTPMiddleware) re-streams every
response body through an anyio memory channel and a separate task. For a relay
whose hot path is thousands of small SSE chunks a second, that wrapper cost
more CPU than the proxying itself, so this one only touches the
``http.response.start`` message and passes body chunks straight through.
"""

from collections.abc import Callable

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, PATCH, PUT, DELETE, OPTIONS",
    "Access-Control-Allow-Headers": "Authorization, Content-Type, X-Admin-Token",
}


class DynamicCors:
    def __init__(self, app: ASGIApp, enabled: Callable[[], bool]):
        self.app = app
        self.enabled = enabled

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.enabled():
            await self.app(scope, receive, send)
            return
        if scope["method"] == "OPTIONS":
            await send({"type": "http.response.start", "status": 204,
                        "headers": [(k.lower().encode(), v.encode()) for k, v in CORS_HEADERS.items()]})
            await send({"type": "http.response.body", "body": b""})
            return

        async def send_with_cors(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for k, v in CORS_HEADERS.items():
                    if k not in headers:
                        headers[k] = v
            await send(message)

        await self.app(scope, receive, send_with_cors)
