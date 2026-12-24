"""A small Agent Client Protocol (ACP) client: JSON-RPC 2.0 over a harness's stdio.

Bello is the ACP *client*: it spawns a coding-agent harness in ACP mode, opens
sessions and sends prompts.  Only protocol version 1 (schema-v1.38.0) is spoken.
The official Python SDK is not used: it trims the child environment (the
harness would lose its own sign-in location) and never drains stderr.

Messages are UTF-8 JSON, one per line.  Agent-to-client requests go to
``on_request`` and run as independent tasks, so a slow answer (for example a
permission decision) never blocks the reader.  The harness's stderr is drained
and discarded: third-party diagnostics may contain sign-in URLs or tokens and
are never logged or shown (the same rule as the Pi worker's stderr).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
import json
import os
import signal
from pathlib import Path
from typing import Any

from supervisor.process_fence import (
    create_subprocess_exec, is_guarded_worker, process_group_id, signal_process_group,
)


PROTOCOL_VERSION = 1
# JSON-RPC error codes the protocol names (schema-v1.38.0; -32003 is unstable).
AUTH_REQUIRED = -32000
RESOURCE_NOT_FOUND = -32002
QUOTA_EXCEEDED = -32003
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
REQUEST_CANCELLED = -32800
_LINE_LIMIT = 32 * 1024 * 1024


class AcpError(Exception):
    """An error answer from the harness, or a failure of the connection itself."""

    def __init__(self, message: str, *, code: int | None = None, data: Any = None):
        super().__init__(message)
        self.code = code
        self.data = data


class AcpConnectionClosed(AcpError):
    pass


NotificationHandler = Callable[[str, dict[str, Any]], Awaitable[None]]
RequestHandler = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


class AcpConnection:
    """One harness process and its JSON-RPC stream."""

    def __init__(
        self,
        command: list[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        on_notification: NotificationHandler | None = None,
        on_request: RequestHandler | None = None,
        on_exit: Callable[[BaseException], Awaitable[None]] | None = None,
    ):
        if not command or not all(isinstance(part, str) and part for part in command):
            raise AcpError("ACP harness command must be a non-empty list of strings")
        self.command = list(command)
        self.cwd = Path(cwd)
        self.env = dict(env)
        self.on_notification = on_notification
        self.on_request = on_request
        self.on_exit = on_exit
        self.process: asyncio.subprocess.Process | None = None
        self.initialize_result: dict[str, Any] = {}
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._handlers: dict[Any, asyncio.Task[None]] = {}
        self._reader: asyncio.Task[None] | None = None
        self._stderr: asyncio.Task[None] | None = None
        self._sequence = 0
        self._write_lock = asyncio.Lock()
        self._closed: BaseException | None = None
        self._closing = False

    @property
    def alive(self) -> bool:
        return self.process is not None and self.process.returncode is None and self._closed is None

    @property
    def pid(self) -> int | None:
        return self.process.pid if self.process is not None else None

    async def start(self) -> None:
        if self.process is not None:
            return
        try:
            self.process = await create_subprocess_exec(
                *self.command, cwd=str(self.cwd), env=self.env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                limit=_LINE_LIMIT, **({"start_new_session": True} if os.name != "nt" else {}),
            )
        except OSError as exc:
            raise AcpError(f"the ACP harness could not be started ({type(exc).__name__})") from exc
        self._reader = asyncio.create_task(self._read())
        self._stderr = asyncio.create_task(self._drain_stderr())

    async def initialize(self, client_capabilities: dict[str, Any], client_info: dict[str, Any],
                         *, timeout: float) -> dict[str, Any]:
        result = await self.request(
            "initialize",
            {"protocolVersion": PROTOCOL_VERSION, "clientCapabilities": client_capabilities,
             "clientInfo": client_info},
            timeout=timeout,
        )
        version = result.get("protocolVersion")
        if version != PROTOCOL_VERSION:
            raise AcpError(f"the ACP harness answered protocol version {version!r}; Bello speaks version 1")
        self.initialize_result = result
        return result

    async def request(self, method: str, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        if self._closed is not None:
            raise AcpConnectionClosed(f"ACP connection is closed: {self._closed}")
        self._sequence += 1
        request_id = self._sequence
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            await self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
            if timeout is None:
                return await future
            try:
                return await asyncio.wait_for(asyncio.shield(future), timeout)
            except asyncio.TimeoutError:
                # The answer may still arrive; ask the harness to drop the request.
                await self._cancel_request(request_id)
                raise AcpError(f"ACP {method} timed out after {timeout:g} s", code=REQUEST_CANCELLED) from None
        except asyncio.CancelledError:
            await self._cancel_request(request_id)
            raise
        finally:
            self._pending.pop(request_id, None)

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        if self._closed is not None:
            return
        await self._send({"jsonrpc": "2.0", "method": method, "params": params})

    async def _cancel_request(self, request_id: int) -> None:
        try:
            await self.notify("$/cancel_request", {"requestId": request_id})
        except Exception:
            pass

    async def _send(self, message: dict[str, Any]) -> None:
        process = self.process
        if process is None or process.stdin is None:
            raise AcpConnectionClosed("ACP harness is not running")
        data = (json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        async with self._write_lock:
            try:
                process.stdin.write(data)
                await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, RuntimeError) as exc:
                raise AcpConnectionClosed("ACP harness closed its input") from exc

    async def _read(self) -> None:
        assert self.process is not None and self.process.stdout is not None
        failure: BaseException = AcpConnectionClosed("the ACP harness exited")
        try:
            while True:
                try:
                    line = await self.process.stdout.readline()
                except ValueError:
                    failure = AcpError("the ACP harness sent an oversized message")
                    break
                if not line:
                    break
                text = line.strip()
                if not text:
                    continue
                try:
                    message = json.loads(text)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    # stdout is reserved for protocol messages; stray output is a broken stream.
                    failure = AcpError("the ACP harness wrote a non-JSON line to its protocol stream")
                    break
                if not isinstance(message, dict):
                    continue
                self._dispatch(message)
        except asyncio.CancelledError:
            failure = AcpConnectionClosed("ACP reader stopped")
            raise
        finally:
            self._close_pending(failure)
            if not self._closing and self.on_exit is not None:
                try:
                    await self.on_exit(failure)
                except Exception:
                    pass

    def _dispatch(self, message: dict[str, Any]) -> None:
        if "method" not in message:
            request_id = message.get("id")
            future = self._pending.get(request_id) if isinstance(request_id, int) else None
            if future is None or future.done():
                return
            error = message.get("error")
            if isinstance(error, dict):
                code = error.get("code") if isinstance(error.get("code"), int) else None
                text = error.get("message") if isinstance(error.get("message"), str) else "ACP error"
                future.set_exception(AcpError(text, code=code, data=error.get("data")))
            else:
                result = message.get("result")
                future.set_result(result if isinstance(result, dict) else {})
            return
        method = message.get("method")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        if not isinstance(method, str):
            return
        if "id" in message:
            request_id = message["id"]
            task = asyncio.create_task(self._answer(request_id, method, params))
            self._handlers[request_id] = task
            task.add_done_callback(lambda _task, key=request_id: self._handlers.pop(key, None))
            return
        if method == "$/cancel_request":
            task = self._handlers.get(params.get("requestId"))
            if task is not None:
                task.cancel()
            return
        if self.on_notification is not None:
            task = asyncio.create_task(self._notify_handler(method, params))
            self._handlers[("notification", id(task))] = task
            task.add_done_callback(lambda _task, key=("notification", id(task)): self._handlers.pop(key, None))

    async def _notify_handler(self, method: str, params: dict[str, Any]) -> None:
        assert self.on_notification is not None
        try:
            await self.on_notification(method, params)
        except Exception:
            pass

    async def _answer(self, request_id: Any, method: str, params: dict[str, Any]) -> None:
        try:
            if self.on_request is None:
                raise AcpError(f"method not supported: {method}", code=METHOD_NOT_FOUND)
            result = await self.on_request(method, params)
            reply: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "result": result}
        except asyncio.CancelledError:
            reply = {"jsonrpc": "2.0", "id": request_id,
                     "error": {"code": REQUEST_CANCELLED, "message": "Request cancelled"}}
        except AcpError as exc:
            reply = {"jsonrpc": "2.0", "id": request_id,
                     "error": {"code": exc.code or INTERNAL_ERROR, "message": str(exc)}}
        except Exception:
            reply = {"jsonrpc": "2.0", "id": request_id, "error": {"code": INTERNAL_ERROR, "message": "Internal error"}}
        try:
            await self._send(reply)
        except AcpError:
            pass

    async def _drain_stderr(self) -> None:
        assert self.process is not None and self.process.stderr is not None
        try:
            while await self.process.stderr.read(65536):
                pass
        except Exception:
            pass

    def _close_pending(self, failure: BaseException) -> None:
        if self._closed is None:
            self._closed = failure
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(failure if isinstance(failure, AcpError) else AcpConnectionClosed(str(failure)))

    async def close(self, *, grace: float = 3.0) -> None:
        """Close stdin (the protocol's shutdown signal), then terminate the process group."""
        self._closing = True
        process = self.process
        handlers = list(self._handlers.values())
        for task in handlers:
            task.cancel()
        if handlers:
            await asyncio.gather(*handlers, return_exceptions=True)
        if process is not None:
            try:
                if process.stdin is not None and not process.stdin.is_closing():
                    process.stdin.close()
            except Exception:
                pass
            try:
                await asyncio.wait_for(process.wait(), grace)
            except asyncio.TimeoutError:
                pass
            await _terminate(process)
        for task in (self._reader, self._stderr):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(*(task for task in (self._reader, self._stderr) if task is not None),
                             return_exceptions=True)
        self._close_pending(AcpConnectionClosed("ACP connection closed"))


async def _terminate(process: asyncio.subprocess.Process) -> None:
    try:
        if process.returncode is None:
            try:
                if os.name == "nt":
                    process.terminate()
                else:
                    signal_process_group(process_group_id(process), signal.SIGTERM)
                await asyncio.wait_for(process.wait(), 3)
            except (asyncio.TimeoutError, ProcessLookupError):
                if process.returncode is None:
                    if os.name == "nt":
                        process.kill()
                    else:
                        signal_process_group(process_group_id(process), signal.SIGKILL)
                    await process.wait()
    finally:
        if os.name != "nt" and is_guarded_worker():
            try:
                # Reap the owned guardian group (for example MCP servers the harness spawned)
                # even after an ordinary exit. Bare reaped PIDs are not ownership leases.
                signal_process_group(process_group_id(process), signal.SIGKILL)
            except ProcessLookupError:
                pass
