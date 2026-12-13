"""OpenAI-compatible client plane: everything under /v1 is proxied.

Open by design — no API key, no allowlist, no gate. Route classification
(chat.completions / completions / embeddings / models / generic passthrough)
happens inside the proxy service; this router is just the front door.
"""

from fastapi import APIRouter, Request
from fastapi.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

router = APIRouter(prefix="/v1", tags=["openai-compatible"])

_METHODS = ["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"]


@router.api_route("/{path:path}", methods=_METHODS)
async def proxy_v1(request: Request, path: str) -> Response:
    return await request.app.state.proxy.handle(request, path)


class V1Shortcut:
    """Serves ``/v1/*`` straight from ``ProxyService.handle``, skipping
    FastAPI's per-request routing and handler machinery (~15 % of the event
    loop's time under a burst; GAIFA relay-performance 2.2).

    Everything that matters stays: it sits inside the CORS middleware and
    Starlette's error handling, builds the same ``Request``, and the reply is
    the same ``Response`` object, so a stream still runs Starlette's listener
    for the client leaving (a chat the user stops stops upstream too). The
    route above stays for the OpenAPI schema; this answers first.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (scope["type"] == "http" and scope["path"].startswith("/v1/")
                and scope["method"] in _METHODS):
            request = Request(scope, receive)
            response = await scope["app"].state.proxy.handle(request, scope["path"][4:])
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)
