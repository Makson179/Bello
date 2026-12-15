"""Stdio MCP server that an ACP harness starts to reach Bello's tool host.

Bello passes this script in ``session/new`` as the session's only MCP server.
It runs as ``python -I acp_mcp.py`` with the standard library only, speaks MCP
(newline-delimited JSON-RPC) on stdin/stdout, and forwards every ``tools/call``
over a private local channel to the Bello process that owns the session.  It
executes nothing itself: sandbox, approvals, budgets, the log distiller and
Smart Execution all stay in Bello's tool host.

The channel address comes from ``BELLO_ACP_BRIDGE`` (``unix:<path>`` or
``tcp:127.0.0.1:<port>``) and the per-session capability from
``BELLO_ACP_BRIDGE_TOKEN``.  Bello rejects a connection without the token.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading


_KNOWN_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_SERVER_INFO = {"name": "bello", "version": "1"}
_INSTRUCTIONS = "Bello's managed tools. Every call runs in Bello's sandbox under Bello's policy."


class Bridge:
    def __init__(self, address: str, token: str):
        self.address = address
        self.token = token
        self.sock: socket.socket | None = None
        self.reader = None
        self.tools: list[dict] = []
        self.lock = threading.Lock()
        self.pending: dict[int, object] = {}
        self.sequence = 0
        self.error: str | None = None

    def connect(self) -> None:
        kind, _, rest = self.address.partition(":")
        if kind == "unix" and hasattr(socket, "AF_UNIX"):
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.connect(rest)
        elif kind == "tcp":
            host, _, port = rest.rpartition(":")
            if host not in ("127.0.0.1", "::1"):
                raise OSError("the Bello tool bridge must be a loopback address")
            sock = socket.create_connection((host, int(port)), timeout=30)
            sock.settimeout(None)
        else:
            raise OSError("unsupported Bello tool bridge address")
        self.sock = sock
        self.reader = sock.makefile("r", encoding="utf-8", newline="\n")
        self._send({"hello": {"token": self.token, "version": 1}})
        line = self.reader.readline()
        reply = json.loads(line) if line else {}
        if not isinstance(reply, dict) or reply.get("ok") is not True or not isinstance(reply.get("tools"), list):
            raise OSError("the Bello tool bridge refused this session")
        self.tools = [tool for tool in reply["tools"] if isinstance(tool, dict)]

    def _send(self, message: dict) -> None:
        assert self.sock is not None
        data = (json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with self.lock:
            self.sock.sendall(data)

    def call(self, request_id, params: dict) -> int:
        with self.lock:
            self.sequence += 1
            sequence = self.sequence
            self.pending[sequence] = request_id
        self._send({"id": sequence, "call": {
            "name": params.get("name"), "arguments": params.get("arguments"),
            "requestId": request_id, "meta": params.get("_meta") if isinstance(params.get("_meta"), dict) else {},
        }})
        return sequence

    def cancel(self, request_id) -> None:
        with self.lock:
            matches = [sequence for sequence, pending in self.pending.items() if pending == request_id]
        for sequence in matches:
            try:
                self._send({"cancel": sequence})
            except OSError:
                pass


_out_lock = threading.Lock()


def write(message: dict) -> None:
    data = json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
    with _out_lock:
        sys.stdout.write(data)
        sys.stdout.flush()


def error_result(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def pump_results(bridge: Bridge) -> None:
    """Deliver Bello's answers in completion order; fail every waiting call if the channel ends."""
    assert bridge.reader is not None
    try:
        for line in bridge.reader:
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(message, dict):
                continue
            with bridge.lock:
                request_id = bridge.pending.pop(message.get("id"), None) if isinstance(message.get("id"), int) else None
            if request_id is None:
                continue
            result = message.get("result")
            if not isinstance(result, dict):
                result = error_result("Bello tool host returned no result.")
            write({"jsonrpc": "2.0", "id": request_id, "result": result})
    except (OSError, ValueError):
        pass
    bridge.error = "the Bello tool bridge closed"
    with bridge.lock:
        waiting = list(bridge.pending.values())
        bridge.pending.clear()
    for request_id in waiting:
        write({"jsonrpc": "2.0", "id": request_id, "result": error_result("Bello tool bridge closed.")})


def handle(bridge: Bridge, message: dict) -> None:
    method = message.get("method")
    request_id = message.get("id")
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    is_request = "id" in message
    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in _KNOWN_PROTOCOLS else _KNOWN_PROTOCOLS[1]
        write({"jsonrpc": "2.0", "id": request_id, "result": {
            "protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": _SERVER_INFO, "instructions": _INSTRUCTIONS,
        }})
    elif method == "ping":
        write({"jsonrpc": "2.0", "id": request_id, "result": {}})
    elif method == "tools/list":
        tools = [] if bridge.error else bridge.tools
        write({"jsonrpc": "2.0", "id": request_id, "result": {"tools": tools}})
    elif method == "tools/call":
        if bridge.error:
            write({"jsonrpc": "2.0", "id": request_id, "result": error_result("Bello tool bridge is unavailable.")})
            return
        try:
            bridge.call(request_id, params)
        except OSError:
            write({"jsonrpc": "2.0", "id": request_id, "result": error_result("Bello tool bridge is unavailable.")})
    elif method == "notifications/cancelled":
        bridge.cancel(params.get("requestId"))
    elif is_request:
        write({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Method not found"}})


def main() -> int:
    address = os.environ.get("BELLO_ACP_BRIDGE", "")
    token = os.environ.get("BELLO_ACP_BRIDGE_TOKEN", "")
    bridge = Bridge(address, token)
    try:
        bridge.connect()
    except (OSError, ValueError) as exc:
        bridge.error = f"Bello tool bridge unavailable ({type(exc).__name__})"
    else:
        threading.Thread(target=pump_results, args=(bridge,), daemon=True).start()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        if isinstance(message, dict):
            handle(bridge, message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
