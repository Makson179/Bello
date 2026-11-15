"""JSON bytes for the map's HTTP responses and its event stream."""
from __future__ import annotations

import json
from typing import Any


def json_bytes(value: Any) -> bytes:
    """Compact UTF-8 JSON that never fails on run data.

    Bello decodes git paths with ``surrogateescape``, so a non-UTF-8 file name
    reaches the map as a lone surrogate; it is sent as U+FFFD-like ``?``
    instead of failing the whole response.
    """

    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8", errors="replace")
