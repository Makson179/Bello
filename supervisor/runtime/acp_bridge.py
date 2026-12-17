"""Bello's end of the private channel that ACP sessions' MCP servers use.

Each session that may use tools gets a random capability (token) bound to one
handler.  The stdio MCP server the harness starts (``acp_mcp.py``) connects
here, proves the token and forwards ``tools/call`` requests.  The listener is a
Unix socket in a private temporary directory (0700), or a loopback TCP port on
Windows; both refuse any connection without a registered token.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
from typing import Any
from uuid import uuid4


ToolCall = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
_LINE_LIMIT = 32 * 1024 * 1024
MCP_SCRIPT = Path(__file__).with_name("acp_mcp.py")


@dataclass
class _Binding:
    tools: list[dict[str, Any]]
    call: ToolCall
    connections: set[asyncio.StreamWriter] = field(default_factory=set)


class ToolBridge:
    def __init__(self) -> None:
        self._bindings: dict[str, _Binding] = {}
        self._server: asyncio.base_events.Server | None = None
        self._directory: str | None = None
        self.address: str | None = None
        self._tasks: set[asyncio.Task[Any]] = set()

    async def start(self) -> None:
        if self._server is not None:
            return
        if os.name != "nt" and hasattr(asyncio, "start_unix_server"):
            # A short private path: Unix socket paths are limited to ~104 bytes on macOS.
            self._directory = tempfile.mkdtemp(prefix="bello-acp-")
            os.chmod(self._directory, 0o700)
            path = os.path.join(self._directory, "tools.sock")
            self._server = await asyncio.start_unix_server(self._serve, path=path, limit=_LINE_LIMIT)
            os.chmod(path, 0o600)
            self.address = f"unix:{path}"
        else:
            self._server = await asyncio.start_server(self._serve, host="127.0.0.1", port=0, limit=_LINE_LIMIT)
            port = self._server.sockets[0].getsockname()[1]
            self.address = f"tcp:127.0.0.1:{port}"

    def register(self, tools: list[dict[str, Any]], call: ToolCall) -> str:
        token = secrets.token_urlsafe(32)
        self._bindings[token] = _Binding(tools=[_mcp_tool(tool) for tool in tools], call=call)
        return token

    def unregister(self, token: str) -> None:
        binding = self._bindings.pop(token, None)
        if binding is None:
            return
        for writer in list(binding.connections):
            writer.close()

    def mcp_server(self, token: str, *, name: str = "bello") -> dict[str, Any]:
        """The ACP ``McpServer`` (stdio) entry for one registered session."""
        if self.address is None:
            raise RuntimeError("the ACP tool bridge is not started")
        return {
            "name": name,
            "command": sys.executable,
            "args": ["-I", str(MCP_SCRIPT)],
            "env": [{"name": "BELLO_ACP_BRIDGE", "value": self.address},
                    {"name": "BELLO_ACP_BRIDGE_TOKEN", "value": token}],
        }

    async def close(self) -> None:
        for token in list(self._bindings):
            self.unregister(token)
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._server is not None:
            self._server.close()
            try:
                await asyncio.wait_for(self._server.wait_closed(), 2)
            except (asyncio.TimeoutError, Exception):
                pass
            self._server = None
        if self._directory is not None:
            shutil.rmtree(self._directory, ignore_errors=True)
            self._directory = None

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        connection_id = str(uuid4())
        lock = asyncio.Lock()
        running: dict[int, asyncio.Task[Any]] = {}
        binding: _Binding | None = None

        async def send(message: dict[str, Any]) -> None:
            data = (json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
            async with lock:
                writer.write(data)
                await writer.drain()

        async def run(sequence: int, call: dict[str, Any]) -> None:
            assert binding is not None
            try:
                result = await binding.call({**call, "connection": connection_id})
            except asyncio.CancelledError:
                result = {"content": [{"type": "text", "text": "Cancelled."}], "isError": True}
            except Exception:
                result = {"content": [{"type": "text", "text": "Bello tool host rejected the call."}], "isError": True}
            try:
                await send({"id": sequence, "result": _mcp_result(result)})
            except (ConnectionError, RuntimeError):
                pass
            finally:
                running.pop(sequence, None)

        try:
            first = await reader.readline()
            hello = _json(first).get("hello")
            token = hello.get("token") if isinstance(hello, dict) else None
            binding = self._bindings.get(token) if isinstance(token, str) else None
            if binding is None:
                return
            binding.connections.add(writer)
            await send({"ok": True, "tools": binding.tools})
            while True:
                line = await reader.readline()
                if not line:
                    break
                message = _json(line)
                if "cancel" in message:
                    task = running.get(message["cancel"]) if isinstance(message["cancel"], int) else None
                    if task is not None:
                        task.cancel()
                    continue
                sequence, call = message.get("id"), message.get("call")
                if not isinstance(sequence, int) or not isinstance(call, dict) or sequence in running:
                    continue
                task = asyncio.create_task(run(sequence, call))
                running[sequence] = task
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
        except (ConnectionError, ValueError, asyncio.IncompleteReadError):
            pass
        finally:
            for task in list(running.values()):
                task.cancel()
            if binding is not None:
                binding.connections.discard(writer)
            writer.close()


def _json(line: bytes) -> dict[str, Any]:
    try:
        value = json.loads(line)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _mcp_tool(tool: dict[str, Any]) -> dict[str, Any]:
    return {"name": tool["name"], "description": tool["description"], "inputSchema": tool["parameters"]}


def _mcp_result(result: dict[str, Any]) -> dict[str, Any]:
    content = result.get("content") if isinstance(result.get("content"), list) else []
    blocks: list[dict[str, Any]] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            blocks.append({"type": "text", "text": block["text"]})
        elif block.get("type") == "image" and isinstance(block.get("data"), str) and isinstance(block.get("mimeType"), str):
            blocks.append({"type": "image", "data": block["data"], "mimeType": block["mimeType"]})
    if not blocks:
        blocks.append({"type": "text", "text": ""})
    return {"content": blocks, "isError": result.get("isError") is True}
