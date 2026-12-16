"""One tool host for every model and execution engine.

Provider workers cannot select their own filesystem scope or approval policy.
They submit a call id and arguments against a host-created thread and turn.
"""

from __future__ import annotations

import asyncio
import base64
from collections import Counter
import difflib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import json
import hashlib
from pathlib import Path
import shlex
import subprocess
import sys
import time
import os
import secrets
from copy import deepcopy
from typing import Any

from jsonschema import Draft202012Validator

from supervisor.policy import is_secret_path, is_workspace_control_path
from supervisor.runtime.journal import RuntimeJournal
from supervisor.runtime.file_worker import parse_response
from supervisor.runtime.command_sessions import CommandCompletion, CommandSessionManager
from supervisor.runtime.distiller_policy import preserve_tool_output, single_file_read
from supervisor.runtime.output_budget import budget_output, budget_command_output
from supervisor.runtime.sandbox import SandboxPolicy, SandboxRunner


TOOL_DEFINITIONS = json.loads(Path(__file__).with_name("tools.json").read_text(encoding="utf-8"))
_TEXT_TOOLS = frozenset({"exec_command", "poll_command", "stop_command", "read_file", "search", "list_directory", "write_file", "edit_file"})


def tool_definitions(*, distiller: bool = False, runtime_enabled: bool = True,
                     async_tools: bool = False) -> list[dict[str, Any]]:
    definitions = deepcopy(TOOL_DEFINITIONS)
    for entry in definitions:
        if distiller and entry["name"] in _TEXT_TOOLS:
            entry["parameters"]["properties"]["focus"] = {
                "type": "string", "minLength": 1, "maxLength": 120,
                "description": "Very short purpose of this call.",
            }
        if entry["name"] == "exec_command" and not runtime_enabled:
            entry["description"] = (
                "Execute a shell command inside the assigned isolated workspace. Network access is enabled. "
                "Long commands return a sessionId for poll_command or stop_command. "
                "timeout is the execution deadline in seconds (default 120); yield_time_ms controls the initial wait "
                "(default 10000). Install dependencies in the writable project or temporary directory. "
                "Outside-sandbox execution is unavailable in this run. No interactive stdin or PTY."
            )
        if async_tools and entry["name"] == "exec_command":
            entry["description"] = (
                "Execute a shell command in the assigned isolated workspace. Necessary independent calls "
                "may run concurrently. The final bounded output is delivered automatically; do not poll. "
                "Use finite commands: for a server check, start, probe, and shut down within the command. "
                "timeout is the execution deadline in seconds (default 120); yield_time_ms is ignored in this mode. "
                "No interactive stdin or PTY. "
                + ("Explicit outside-sandbox requests require approval." if runtime_enabled else
                   "Network access is enabled; outside-sandbox execution is unavailable.")
            )
        if entry["name"] == "exec_command" and (async_tools or not runtime_enabled):
            # These modes replace the base description; keep its cwd contract.
            entry["description"] += (
                " Omit cwd to use the assigned workspace; a task/source file's location is not necessarily "
                "your writable workspace. Each call starts independently: cd and environment changes do not "
                "carry into later calls. Relative cwd values resolve from the assigned workspace, with no "
                "~ or environment-variable expansion. Command escalation does not change file-tool scope "
                "or cwd path checks."
            )
        if async_tools and entry["name"] == "wait_agent":
            entry["description"] = (
                "Wait for a child result when needed. Waiting is managed by the host, not repeated model polls; "
                "timeout is ignored in async-tools mode. Previously delivered messages are not repeated."
            )
    return definitions


_SCHEMAS = {entry["name"]: Draft202012Validator(entry["parameters"]) for entry in tool_definitions(distiller=True)}
_CHILD_TOOLS = frozenset({"spawn_agent", "send_message", "wait_agent", "close_agent"})

# These validate the trusted filesystem worker's transport, not model answers.
# What a write or an edit changed, in lines, for the run's record only (never part of what the model gets): the file
# as it was just before, read for this count alone, and only a small text file.
# The count never holds a write up nor the event loop. The file is read in a thread; the count runs while the file
# worker writes (its own start takes longer than an ordinary count), on the event loop but a millisecond or so at a
# time, so other work goes on between (a thread would not help: busy, it holds the GIL and slows the loop's own work
# about as much); once the worker is done, the write's result waits for the count LINE_STATS_WAIT at most, else the
# record goes without it. A diff is tried only on the lines left past what both texts keep at the start and the end,
# when they are few and have few equal lines to pair (SequenceMatcher slows down badly on many equal lines, and its
# counts go astray there too), and for LINE_STATS_SECONDS at most; else the count is by lines that differ: cheap, and
# right for lines changed in place, but a block that only moved counts as no change.
LINE_STATS_BYTES = 1_000_000
LINE_STATS_EXACT = 6_000  # lines in all: above this the count is by lines that differ, not by a diff
LINE_STATS_PAIRS = 50_000  # pairs of equal lines the diff would look at: above this too
LINE_STATS_SECONDS = 0.02  # a diff still going after this gives way to the count by lines that differ
LINE_STATS_WAIT = 0.005  # once the worker is done, the longest the write's result waits for its count


def _text_before(path: Path) -> tuple[bool, str | None]:
    """Whether the file was there, and its text when it is small enough to count lines in."""

    try:
        if not path.exists():
            return False, ""
        if not path.is_file() or path.stat().st_size > LINE_STATS_BYTES:
            return True, None
        return True, path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True, None


def _line_steps(before: str, after: str):
    """line_stats one step at a time: a generator that yields between steps and returns (added, removed)."""

    old = before.splitlines()
    yield
    new = after.splitlines()
    yield
    head, shortest = 0, min(len(old), len(new))
    while head < shortest and old[head] == new[head]:
        head += 1
    yield
    tail = 0
    while tail < shortest - head and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    old, new = old[head:len(old) - tail], new[head:len(new) - tail]
    if not old or not new:
        return len(new), len(old)
    yield
    a = Counter(old)
    yield
    b = Counter(new)
    yield
    shared = pairs = 0
    for line, n in a.items():
        m = b.get(line, 0)
        shared, pairs = shared + min(n, m), pairs + n * m
    if len(old) + len(new) <= LINE_STATS_EXACT and pairs <= LINE_STATS_PAIRS:
        deadline = time.monotonic() + LINE_STATS_SECONDS
        yield
        # SequenceMatcher's own search for the blocks of lines both keep, one block at a time; the lines in no
        # block are the ones removed and added
        diff = difflib.SequenceMatcher(None, old, new, autojunk=False)
        matched, ranges = 0, [(0, len(old), 0, len(new))]
        while ranges and time.monotonic() < deadline:
            yield
            alo, ahi, blo, bhi = ranges.pop()
            i, j, k = diff.find_longest_match(alo, ahi, blo, bhi)
            if k:
                matched += k
                if alo < i and blo < j:
                    ranges.append((alo, i, blo, j))
                if i + k < ahi and j + k < bhi:
                    ranges.append((i + k, ahi, j + k, bhi))
        if not ranges:
            return len(new) - matched, len(old) - matched
    return len(new) - shared, len(old) - shared


def line_stats(before: str | None, after: str | None) -> tuple[int, int] | None:
    """Lines added and removed from ``before`` to ``after``; None when either is unknown."""

    if before is None or after is None:
        return None
    steps = _line_steps(before, after)
    try:
        while True:
            next(steps)
    except StopIteration as done:
        return done.value


async def _change_lines(name: str, args: dict[str, Any], before: str) -> tuple[int, int] | None:
    """line_stats for a write or an edit of the file whose text was ``before``, a millisecond or so at a time on the
    event loop; None if it fails."""

    try:
        after = args.get("content") if name == "write_file" else (
            before.replace(args.get("old_text", ""), args.get("new_text", "")) if args.get("old_text") else None)
        if not isinstance(after, str):
            return None
        steps, pause = _line_steps(before, after), time.monotonic() + 0.001
        while True:
            next(steps)
            if time.monotonic() >= pause:
                await asyncio.sleep(0)
                pause = time.monotonic() + 0.001
    except StopIteration as done:
        return done.value
    except Exception:
        return None


_FILE_RESULTS = {
    "read_file": {"text": str, "offset": int, "returned_lines": int, "total_lines": int},
    "search": {"matches": list, "errors": list},
    "list_directory": {"entries": list},
    "view_image": {"mimeType": str, "size": int, "data": str},
    "write_file": {"path": str, "bytes_written": int},
    "edit_file": {"path": str, "bytes_written": int},
}


@dataclass(frozen=True)
class ToolScope:
    root: Path
    mode: str
    readable_roots: tuple[Path, ...] = ()
    approval_policy: str = "on-request"
    network_access: bool = False
    distiller_enabled: bool = False
    runtime_enabled: bool = True
    async_tools: bool = False
    task_path: Path | None = None
    temp_root: Path | None = None
    # Goal mode's optional GOAL_MAP.md: output-selection metadata only (like task_path), never
    # an access grant or a readable root, and the file need not exist.
    goal_map_path: Path | None = None


def tool_result(text: str, *, details: dict[str, Any] | None = None, error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "details": details or {}, "isError": error}


def _observe_distill(host: Any, ids: tuple[str, str, str] | None, outcome: str, source: str, selected: str,
                     command_item: str | None = None) -> None:
    """UI-only distiller numbers (supervisor/activity.py); nothing is computed without an observer.

    ``item`` is this call's own item; a poll or stop of a running command also names the
    command's item (``command_item``), whose output this is.
    """

    observer = getattr(host, "observer", None)
    if ids is None or observer is None:
        return
    thread_id, turn_id, call_id = ids
    try:
        observer("distill", {"engine": "host", "thread": thread_id, "turn": turn_id, "item": call_id, "outcome": outcome,
                             "command_item": command_item,
                             "in_bytes": len(source.encode("utf-8")), "out_bytes": len(selected.encode("utf-8"))})
    except Exception:
        pass


class ToolHost:
    def __init__(
        self,
        journal: RuntimeJournal,
        scope_for: Callable[[str, str], ToolScope],
        approve: Callable[[str, dict[str, Any]], Awaitable[bool]],
        emit: Callable[[dict[str, Any]], Awaitable[None]],
        delegate: Callable[[str, dict[str, Any], str, str], Awaitable[dict[str, Any]]],
        *,
        runner_factory: Callable[[SandboxPolicy], SandboxRunner] = SandboxRunner,
        distill: Callable[..., Awaitable[str]] | None = None,
    ):
        self.journal, self.scope_for, self.approve, self.emit, self.delegate = journal, scope_for, approve, emit, delegate
        self.runner_factory = runner_factory
        self.distill = distill
        # UI-only observer set by RuntimeClient (supervisor/activity.py).
        self.observer: Callable[[str, dict[str, Any]], None] | None = None
        self._active: dict[tuple[str, str], asyncio.Task] = {}
        self._active_turns: dict[tuple[str, str], str] = {}
        self._session_commands: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.sessions = CommandSessionManager(journal.directory / "commands")
        self._command_slots = asyncio.Semaphore(self.sessions.max_active)
        self._turn_command_slots: dict[tuple[str, str], asyncio.Semaphore] = {}

    async def call(self, request: dict[str, Any]) -> dict[str, Any]:
        identifiers = [request.get(key) for key in ("threadId", "turnId", "callId", "name")]
        if not all(isinstance(value, str) and value for value in identifiers):
            raise ValueError("tool request requires threadId, turnId, callId and name")
        thread_id, turn_id, call_id, name = identifiers
        # Provider-local ids may legitimately repeat in a later conversation
        # turn. Scope both durable dispatch and controller item identity.
        call_id = "tool-" + hashlib.sha256(json.dumps([turn_id, call_id]).encode()).hexdigest()
        arguments = request.get("arguments")
        if name not in _SCHEMAS:
            raise ValueError(f"unknown tool: {name}")
        _SCHEMAS[name].validate(arguments)
        scope = self.scope_for(thread_id, turn_id)
        cached = self.journal.claim_tool(thread_id, call_id, name, {"turnId": turn_id, "arguments": arguments})
        if cached is not None:
            return cached
        task = asyncio.current_task()
        assert task is not None
        self._active[(thread_id, call_id)] = task
        self._active_turns[(thread_id, call_id)] = turn_id
        # UI-only: when each call ran, so the activity log can record calls that ran side by side
        # (Smart Execution batches). Delegation tools (a wait for subagents) are not tool work.
        timed = name not in _CHILD_TOOLS
        ended = False
        if timed:
            self._observe("call", {"phase": "start", "thread": thread_id, "turn": turn_id, "item": call_id, "tool": name})
        elif name == "wait_agent":
            self._observe("wait", {"phase": "started", "thread": thread_id, "turn": turn_id, "item": call_id})
        try:
            execution_arguments = {k: v for k, v in arguments.items() if k != "focus"}
            if name in _CHILD_TOOLS:
                result = await self.delegate(name, execution_arguments, thread_id, turn_id)
            elif name in {"poll_command", "stop_command"}:
                operation = self.sessions.poll if name == "poll_command" else self.sessions.stop
                session_args = {k: v for k, v in execution_arguments.items() if k != "max_output_tokens"}
                snapshot = await operation(thread_id=thread_id, turn_id=turn_id, **session_args)
                result = self._command_packet(snapshot, stop_requested=name == "stop_command",
                                              max_output_tokens=arguments.get("max_output_tokens"))
            elif name == "exec_command" and scope.async_tools:
                # Queue excess work in the host instead of spending an LLM turn
                # on a session-limit error. OFF keeps its original semantics.
                slots = self._turn_command_slots.setdefault(
                    (thread_id, turn_id), asyncio.Semaphore(self.sessions.max_active_per_turn))
                queued_at = time.perf_counter() if slots.locked() or self._command_slots.locked() else None
                if queued_at is not None:
                    self._observe("job", {"state": "queued", "thread": thread_id, "turn": turn_id, "item": call_id})
                async with slots, self._command_slots:
                    if queued_at is not None:
                        self._observe("job", {"state": "slot", "thread": thread_id, "turn": turn_id, "item": call_id,
                                              "waited_ms": int((time.perf_counter() - queued_at) * 1000)})
                    self.scope_for(thread_id, turn_id)
                    result = await self._execute(name, execution_arguments, scope, thread_id, turn_id, call_id)
            else:
                result = await self._execute(name, execution_arguments, scope, thread_id, turn_id, call_id)
            if timed:
                ended = True
                self._observe("call", {"phase": "end", "thread": thread_id, "turn": turn_id, "item": call_id,
                                       "status": "error" if result.get("isError") else "ok"})
            session_id = result.get("details", {}).get("sessionId")
            if name == "exec_command" and session_id:
                self._session_commands[(thread_id, turn_id, session_id)] = {
                    "command": arguments["command"], "cwd": arguments.get("cwd", str(scope.root)), "item": call_id,
                }
            if scope.distiller_enabled and self.distill and name in _TEXT_TOOLS:
                original = self._session_commands.get((thread_id, turn_id, session_id), {})
                # A later poll has no cwd of its own. Keep the original read's
                # context so custom task paths stay protected after yielding.
                distiller_args = {**arguments, "cwd": original["cwd"]} if original else arguments
                # The thread's files read before pass whole: the first read's cut markers
                # promised that. A poll or stop continues its command's read, not a new one.
                read = single_file_read(name, distiller_args, command=original.get("command"), workspace=scope.root)
                origin = original.get("item", call_id)
                earlier = self.journal.file_read_origin(thread_id, read) if read else None
                result = await self._distill_result(result, name, distiller_args,
                                                   command=original.get("command"), scope=scope,
                                                   ids=(thread_id, turn_id, call_id),
                                                   command_item=original.get("item") if name != "exec_command" else None,
                                                   file_read=read is not None, reread=earlier not in (None, origin))
                if read and not result.get("isError"):
                    self.journal.remember_file_read(thread_id, read, origin)
            self.journal.complete_tool(thread_id, call_id, result)
            return result
        except asyncio.CancelledError:
            # Leave the durable claim uncertain. An already started command may
            # have made changes before cancellation and must never be replayed.
            if timed and not ended:
                ended = True
                self._observe("call", {"phase": "end", "thread": thread_id, "turn": turn_id, "item": call_id,
                                       "status": "cancelled"})
            raise
        except Exception as exc:
            result = tool_result(str(exc), error=True)
            self.journal.complete_tool(thread_id, call_id, result)
            return result
        finally:
            if timed and not ended:
                self._observe("call", {"phase": "end", "thread": thread_id, "turn": turn_id, "item": call_id,
                                       "status": "error"})
            if name == "wait_agent":
                self._observe("wait", {"phase": "ended", "thread": thread_id, "turn": turn_id, "item": call_id})
            self._active.pop((thread_id, call_id), None)
            self._active_turns.pop((thread_id, call_id), None)

    async def cancel_turn(self, thread_id: str) -> None:
        current = asyncio.current_task()
        tasks = [task for (owner, _), task in self._active.items() if owner == thread_id and task is not current]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.sessions.cancel_thread(thread_id)
        self._turn_command_slots = {key: slots for key, slots in self._turn_command_slots.items() if key[0] != thread_id}
        self._session_commands = {key: command for key, command in self._session_commands.items() if key[0] != thread_id}

    async def finish_turn(self, thread_id: str, turn_id: str) -> None:
        # Include calls queued on an async slot, not just already-spawned
        # sessions. Never touch calls belonging to a later turn on this thread.
        current = asyncio.current_task()
        tasks = [task for key, task in self._active.items()
                 if key[0] == thread_id and self._active_turns.get(key) == turn_id and task is not current]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.sessions.cancel_turn(thread_id, turn_id)
        self._turn_command_slots.pop((thread_id, turn_id), None)
        self._session_commands = {key: command for key, command in self._session_commands.items() if key[:2] != (thread_id, turn_id)}

    async def close(self) -> None:
        for thread_id in {owner for owner, _ in self._active}:
            await self.cancel_turn(thread_id)
        await self.sessions.close()
        self._session_commands.clear()

    def _observe(self, kind: str, payload: dict[str, Any]) -> None:
        if self.observer is None:
            return
        try:
            self.observer(kind, payload)
        except Exception:
            pass

    async def _distill_result(self, result: dict[str, Any], name: str, args: dict[str, Any], *, command: str | None = None, scope: ToolScope | None = None,
                              ids: tuple[str, str, str] | None = None, command_item: str | None = None,
                              file_read: bool = False, reread: bool = False) -> dict[str, Any]:
        if preserve_tool_output(name, args, command=command,
                                task_path=scope.task_path if scope else None,
                                goal_map_path=scope.goal_map_path if scope else None,
                                workspace=scope.root if scope else None):
            return result
        focus = args.get("focus")
        if not isinstance(focus, str) or not focus.strip():
            return result
        # Only successful transport packets are transformed. Tool failures with
        # ordinary command output still have an output field and are included.
        packet = result.get("details", {})
        command_packet = name in {"exec_command", "poll_command", "stop_command"}
        if command_packet:
            source = packet.get("output")
        else:
            content = result.get("content", [])
            source = content[0].get("text") if len(content) == 1 and content[0].get("type") == "text" else None
        if not isinstance(source, str) or not source:
            return result
        if reread:
            _observe_distill(self, ids, "reread", source, source, command_item)
            return result
        command = command or args.get("command") or f"{name} " + json.dumps({k: v for k, v in args.items() if k != "focus"}, ensure_ascii=False)
        try:
            # Only a file read changes the cut markers' wording (read it again in full).
            selected = await (self.distill(source, focus, command, file_read=True) if file_read
                              else self.distill(source, focus, command))
        except asyncio.CancelledError:
            raise
        except Exception:
            _observe_distill(self, ids, "error", source, source, command_item)
            return result
        if not isinstance(selected, str) or len(selected.encode("utf-8")) >= len(source.encode("utf-8")):
            _observe_distill(self, ids, "unchanged", source, source, command_item)
            return result
        _observe_distill(self, ids, "changed", source, selected, command_item)
        if command_packet:
            # Replace only text; existing session/status/exit metadata survives.
            packet = {**packet, "output": selected}
            return tool_result(json.dumps(packet, ensure_ascii=False), details=packet, error=result.get("isError", False))
        return {**result, "content": [{"type": "text", "text": selected}]}

    @staticmethod
    def _command_packet(snapshot: dict[str, Any], *, stop_requested: bool = False,
                        max_output_tokens: int | None = None) -> dict[str, Any]:
        # Tool details are not model-visible on every provider. Put the session
        # handle and exit status in content, without duplicating full output.
        packet = {key: value for key, value in snapshot.items() if key != "aggregatedOutput"}
        bounded = budget_command_output(packet.get("output", ""), max_output_tokens)
        packet["output"] = bounded.text
        packet["outputBudget"] = bounded.metadata
        return tool_result(json.dumps(packet, ensure_ascii=False), details=packet,
                           error=packet["status"] in {"failed", "timed_out", "lost"}
                           or packet["status"] == "cancelled" and not stop_requested
                           or bool(packet.get("callbackError")))

    def _path(self, scope: ToolScope, value: str, *, writing: bool = False) -> Path:
        path = Path(value)
        if not path.is_absolute():
            path = scope.root / path
        path = path.resolve()
        workspace = scope.root.resolve()
        roots = (workspace,) if writing else (workspace, *scope.readable_roots)
        if scope.mode != "danger-full-access" and not any(path == root or path.is_relative_to(root) for root in roots):
            raise PermissionError(
                "path is outside this agent's assigned workspace or permitted readable roots. "
                f"Assigned workspace: {workspace}. Use a workspace-relative path for generated files "
                "and cwd; a task/source file's location is not necessarily writable. "
                "Command escalation does not change file-tool scope or cwd path checks."
            )
        # Runtime-off removes name guesses, not filesystem authority. Readonly
        # external dependencies and explicit escapes keep the full secret check.
        check_path_heuristics = scope.runtime_enabled or not path.is_relative_to(workspace)
        protected = (is_secret_path(path) if check_path_heuristics
                     else is_workspace_control_path(workspace, path))
        if protected:
            raise PermissionError("access to secret material is not allowed")
        if writing and scope.mode == "read-only":
            raise PermissionError("this agent's workspace is read-only")
        return path

    async def _execute(self, name: str, args: dict[str, Any], scope: ToolScope,
                       thread_id: str, turn_id: str, call_id: str) -> dict[str, Any]:
        event_params = {"threadId": thread_id, "turnId": turn_id, "itemId": call_id}
        helper = Path(__file__).with_name("file_worker.py").resolve()
        cwd = self._path(scope, args.get("cwd", str(scope.root))) if name == "exec_command" else scope.root
        writing = name in {"write_file", "edit_file"}
        path = self._path(scope, args["path"], writing=writing) if "path" in args else None
        if name == "exec_command":
            command = args["command"]
            item = {"id": call_id, "type": "commandExecution", "command": command, "cwd": str(cwd), "status": "inProgress"}
            escalation = args.get("sandbox_permissions") == "require_escalated"
            approval_method = "item/commandExecution/requestApproval" if escalation else None
            approval = {**event_params, "command": command, "cwd": str(cwd),
                        "reason": args.get("justification", "This command requests execution outside its sandbox."),
                        "availableDecisions": ["accept", "decline"]}
        else:
            response_nonce = secrets.token_hex(16)
            operation = {"name": name, "arguments": {**args, "path": str(path)}, "response_nonce": response_nonce}
            encoded = base64.b64encode(json.dumps(operation).encode()).decode()
            argv = [str(Path(sys.executable).resolve()), "-I", str(helper), encoded]
            command = subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)
            item = {"id": call_id, "type": "fileChange" if writing else "fileRead", "status": "inProgress",
                    "tool": name, "arguments": args, "cwd": str(cwd), "paths": [str(path)]}
            if writing:
                item["changes"] = [{"path": str(path), "kind": {"type": "update"}}]
                existed, before = await asyncio.to_thread(_text_before, path)
            escalation = False
            # Contained writes were already permitted by the original Codex
            # sandbox. Only an explicit escape asks the approval gate to grant
            # more access; normal tools do not add a paid reviewer round trip.
            approval_method = None
            approval = {**event_params, "cwd": str(cwd), "changes": item.get("changes", []), "availableDecisions": ["accept", "decline"]}
        await self.emit({"method": "item/started", "params": {**event_params, "item": dict(item)}})
        completed = False
        yielded = False
        counting: asyncio.Task | None = None
        try:
            if approval_method:
                if scope.approval_policy == "never" or not await self.approve(
                    approval_method, {**approval, "belloApprovalPolicy": scope.approval_policy}
                ):
                    item.update(status="declined", exitCode=None)
                    return tool_result(
                        "Bello denied this action. No command was executed. "
                        "This denied call created no command session or output files. Do not poll it or "
                        "assume the expected output exists. Do not retry unchanged or reroute outputs "
                        "to bypass the denial; address the approval reason or ask for clarification.",
                        error=True,
                    )
            # Scope may have been cancelled/revised while approval was pending.
            self.scope_for(thread_id, turn_id)
            runner = self.runner_factory(SandboxPolicy(
                # This grant applies to this exact invocation only. It never
                # changes the thread, its children, or later tool calls.
                root=scope.root, mode="danger-full-access" if escalation else scope.mode,
                network_access=scope.network_access,
                readable_roots=(*scope.readable_roots, helper),
                temp_root=scope.temp_root,
            ))

            async def output_delta(chunk: str) -> None:
                if name == "exec_command":
                    await self.emit({"method": "item/commandExecution/outputDelta", "params": {**event_params, "delta": chunk}})

            if name == "exec_command":
                async def finished(completion: CommandCompletion) -> None:
                    nonlocal completed
                    result = completion.result
                    if result is not None:
                        item.update(status="interrupted" if result.cancelled else "completed" if result.exit_code == 0 else "failed",
                                    exitCode=result.exit_code, aggregatedOutput=result.output, timedOut=result.timed_out,
                                    durationMs=round(result.duration * 1000))
                    else:
                        item.update(status="interrupted" if completion.status == "cancelled" else "failed",
                                    error=str(completion.error), exitCode=None)
                    completed = True
                    await self.emit({"method": "item/completed", "params": {**event_params, "item": dict(item)}})

                snapshot = await self.sessions.start(thread_id=thread_id, turn_id=turn_id, call_id=call_id,
                    runner=runner, command=command, cwd=cwd, timeout=args.get("timeout", 120),
                    yield_time_ms=args.get("yield_time_ms", 10_000), on_output=output_delta, on_finished=finished,
                    wait_for_completion=scope.async_tools)
                yielded = True
                return self._command_packet(snapshot, max_output_tokens=args.get("max_output_tokens"))

            if writing and before is not None:
                # the lines it changes are counted while the worker writes (see LINE_STATS_WAIT)
                counting = asyncio.create_task(_change_lines(name, args, before))
            result = await runner.run(command, cwd, args.get("timeout", 120), on_output=output_delta)
            # Preserve the complete transport for diagnostics even if parsing fails.
            item.update(exitCode=result.exit_code, aggregatedOutput=result.output,
                        durationMs=round(result.duration * 1000), timedOut=result.timed_out)
            data = None
            diagnostics = ""
            output = result.output
            if result.exit_code == 0:
                data, diagnostics = parse_response(result.output, response_nonce, name)
                fields = _FILE_RESULTS[name]
                if set(data) != set(fields) or any(type(data[key]) is not kind for key, kind in fields.items()):
                    raise ValueError("file-worker response has invalid result fields")
                output = json.dumps(data, ensure_ascii=False)
                # Keep stderr outside the result, without silently discarding it.
                item.update(aggregatedOutput=output, diagnostics=diagnostics)
                if counting is not None:
                    # the record says how many lines the write or edit added and removed (and whether it made the file)
                    try:
                        await asyncio.wait_for(counting, LINE_STATS_WAIT)
                    except TimeoutError:
                        pass
                    counted = counting.result() if counting.done() and not counting.cancelled() else None
                    if counted is not None:
                        change = {"path": str(path), "kind": {"type": "update"}, "added": counted[0], "removed": counted[1]}
                        if not existed:
                            change["created"] = True
                        item["changes"] = [change]
            else:
                # A normal worker error has the same frame. If the interpreter
                # itself failed before producing it, retain the original output.
                try:
                    error_data, error_diagnostics = parse_response(result.output, response_nonce, name)
                except ValueError:
                    pass
                else:
                    if set(error_data) == {"error"} and isinstance(error_data["error"], str):
                        output = json.dumps(error_data, ensure_ascii=False)
                        diagnostics = error_diagnostics
                        item.update(aggregatedOutput=output, diagnostics=diagnostics)
            if name == "view_image" and result.exit_code == 0:
                image = data
                summary = f"Opened {path.name}: {image['mimeType']}, {image['size']} bytes."
                item.update(status="completed", exitCode=0, aggregatedOutput=summary,
                            durationMs=round(result.duration * 1000))
                completed = True
                return {"content": [{"type": "text", "text": summary},
                                    {"type": "image", "mimeType": image["mimeType"], "data": image["data"]}],
                        "details": {"path": str(path), "diagnostics": budget_output(diagnostics, mode="tail").text}, "isError": False}
            item.update(status="completed" if result.exit_code == 0 else "failed", exitCode=result.exit_code,
                        aggregatedOutput=output, durationMs=round(result.duration * 1000), timedOut=result.timed_out)
            completed = True
            offset = None
            continuation = ""
            if result.exit_code == 0 and name in {"read_file", "search", "list_directory"}:
                if name == "read_file":
                    output = data["text"]
                    offset = data["offset"]
                    if offset + data["returned_lines"] - 1 < data["total_lines"]:
                        continuation = f"\n[bello: file has {data['total_lines']} lines; continue with offset={offset + data['returned_lines']}.]"
                elif name == "search":
                    output = (f"Matches: {len(data['matches'])}; unreadable files: {len(data['errors'])}\n"
                              + "\n".join(json.dumps(entry, ensure_ascii=False) for entry in [*data["matches"], *data["errors"]]))
                else:
                    output = "\n".join(json.dumps(entry, ensure_ascii=False) for entry in data["entries"])
            bounded = budget_output(output, mode="head", offset=offset)
            return tool_result(bounded.text + (continuation if not bounded.metadata["truncated"] else ""),
                               details={"exitCode": result.exit_code, "duration": result.duration,
                                        "timedOut": result.timed_out, "outputBudget": bounded.metadata,
                                        "diagnostics": budget_output(diagnostics, mode="tail").text},
                               error=result.exit_code != 0)
        except asyncio.CancelledError:
            item["status"] = "interrupted"
            raise
        except Exception as exc:
            item.update(status="failed", error=str(exc))
            raise
        finally:
            if counting is not None:
                counting.cancel()  # a count not done in time is dropped, never waited for
            if not completed and item["status"] == "inProgress":
                item["status"] = "failed"
            if not yielded and not (name == "exec_command" and completed):
                await self.emit({"method": "item/completed", "params": {**event_params, "item": item}})
