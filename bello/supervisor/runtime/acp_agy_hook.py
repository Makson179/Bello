"""Antigravity PreToolUse hook that Bello installs in its private agy session workspace.

Antigravity runs it before every tool call (matcher "*") with the call as JSON on stdin
({"toolCall": {"name": ..., "args": {...}}, ...}). Bello's own MCP tools (eager `mcp_bello_<tool>`,
or lazy `call_mcp_tool` with ServerName "bello") get no decision, so Antigravity's normal permission
checks apply; every other tool, including the built-ins no permission action governs, is denied.
Standard library only; it reads nothing but its stdin.
"""

from __future__ import annotations

import json
import sys

_BELLO_SERVER = "bello"
_REASON = ("Bello runs this session with its own tools only (MCP server \"bello\"); use those for files, "
           "commands and delegation.")


def decision(payload: object) -> dict:
    call = payload.get("toolCall") if isinstance(payload, dict) else None
    name = call.get("name") if isinstance(call, dict) else None
    args = call.get("args") if isinstance(call, dict) and isinstance(call.get("args"), dict) else {}
    if isinstance(name, str) and name.startswith(f"mcp_{_BELLO_SERVER}_"):
        return {}
    if name == "call_mcp_tool" and args.get("ServerName") == _BELLO_SERVER:
        return {}
    return {"decision": "deny", "reason": _REASON}


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "null")
    except (ValueError, UnicodeDecodeError):
        payload = None
    sys.stdout.write(json.dumps(decision(payload)))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
