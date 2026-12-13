"""JSON on the request path: orjson, with the standard library as the fallback.

Every proxied request is parsed once and written back out at least once (the
model rewrite, ``stream_options``). With agent-sized prompts (64 KB and up)
the stdlib's ``json`` was a visible share of relay's CPU per request; orjson
does the same work several times faster.

The fallback keeps relay's old leniency: the stdlib accepts ``NaN`` and
integers wider than 64 bits, orjson refuses them. A body only orjson rejects
is still forwarded as the caller wrote it, never refused here.
"""

import json
from typing import Any

import orjson


def loads(data: bytes | str) -> Any:
    """Parse JSON; raises ``ValueError`` (as ``json.loads`` does) when it isn't."""
    try:
        return orjson.loads(data)
    except orjson.JSONDecodeError:
        return json.loads(data)


def dumps(obj: Any) -> bytes:
    """Compact UTF-8 JSON bytes."""
    try:
        return orjson.dumps(obj)
    except TypeError:
        # Integers past 64 bits (kept from a stdlib parse), or a type orjson
        # doesn't know: the stdlib writes them.
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
