"""Write run folders the way Bello 0.8.1 and earlier did: no activity log.

Old runs record items in ``events.jsonl`` by id only; the map joins their
content from the runtime trace, approval requests, the Claude Code transcript
and the command-session registry. :class:`LegacyWriter` writes each of those
files with Bello's own writers (``StateStore``, ``RuntimeJournal``,
``CommandSessionManager``, the decision and report models) and a fixed clock,
so maps built from the scenarios in ``tests.support.legacy_runs`` are stable
enough for golden tests. Every id, text and number in them is invented.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from supervisor.runtime.claude import _STATE_VERSION as CLAUDE_STATE_VERSION
from supervisor.runtime.command_sessions import CommandSessionManager, _Session
from supervisor.runtime.journal import RuntimeJournal
from supervisor.schemas import AppEvent, AppEventSource, BelloConfig
from supervisor.schemas.models import SupervisorDecision
from supervisor.state import StateStore

# The fields Bello writes for every runtime-trace row (controller_parts/runtime_review.py).
_TRACE_DEFAULTS: dict[str, Any] = {
    "event_type": "item/completed", "action_kind": None, "tool_name": None, "command": None, "cwd": None,
    "exit_code": None, "status": None, "timed_out": False, "changed_files_count": 0, "changed_files": [],
    "changed_lines": 0, "diff_additions": 0, "diff_deletions": 0, "suspicious_paths": [], "validation_id": None,
    "validation_type": None, "trusted_validation_outcome": None, "masking_reason": None,
    "should_wake_runtime_supervisor": False, "trigger_reasons": [], "restart_reason": None,
    "deterministic_action": None, "skipped_noop": True,
}
# The fields the Claude Code runtime requires of every saved thread (runtime/claude.py, _load_state).
CLAUDE_THREAD_KEYS = ("id", "model", "cwd", "tools", "claudeSessionId", "turns", "closed")


def fake_id(*parts: Any) -> str:
    """A stable, made-up UUID-shaped id."""

    digest = hashlib.sha256("/".join(map(str, parts)).encode()).hexdigest()
    return f"{digest[:8]}-{digest[8:12]}-4{digest[13:16]}-8{digest[17:20]}-{digest[20:32]}"


class LegacyWriter:
    """One old-format run folder; ``project/`` keeps the task files when *sample_layout* is set."""

    def __init__(self, root: Path, config: BelloConfig, *, start: float, task: str, task_name: str = "TASK.md",
                 sample_layout: bool = False, journal: bool = True) -> None:
        self.root = root
        self.start = start
        self.now = start
        root.mkdir(parents=True, exist_ok=True)
        self.project_files = root / "project" if sample_layout else root
        self.project_files.mkdir(parents=True, exist_ok=True)
        (self.project_files / task_name).write_text(task, encoding="utf-8")
        self.store = StateStore(root)
        self.store.initialize_bello(config, mode="fresh")
        self.state = self.store.state_dir
        self.seq = 0
        self.journal = RuntimeJournal(self.state / "engines") if journal else None
        self.claude: dict[str, dict[str, Any]] = {}
        self.sessions: list[_Session] = []

    # -- clock ---------------------------------------------------------------------
    def at(self, seconds: float) -> None:
        self.now = self.start + seconds

    def iso(self) -> str:
        return datetime.fromtimestamp(self.now, timezone.utc).isoformat()

    # -- events.jsonl ----------------------------------------------------------------
    def event(self, event_type: str, *, source: AppEventSource = AppEventSource.APP_SERVER, thread: str | None = None,
              turn: str | None = None, item: str | None = None, decision: Any = None, reason: str | None = None,
              payload: dict[str, Any] | None = None, generation: int = 0) -> int:
        self.seq += 1
        self.store.append_event(AppEvent(
            sequence=self.seq, timestamp=datetime.fromtimestamp(self.now, timezone.utc), generation=generation,
            source=source, event_type=event_type, thread_id=thread, turn_id=turn, item_id=item, decision=decision,
            reason=reason, payload=payload or {}))
        return self.seq

    def supervisor(self, event_type: str, *, decision: Any = None, reason: str | None = None,
                   payload: dict[str, Any] | None = None) -> int:
        return self.event(event_type, source=AppEventSource.SUPERVISOR, decision=decision, reason=reason, payload=payload)

    def item(self, thread: str, turn: str, item: str, *, start: float, end: float) -> int:
        """An item as old runs record it: two id-only lines; returns the completion's sequence."""

        self.at(start)
        self.event("item/started", thread=thread, turn=turn, item=item)
        self.at(end)
        return self.event("item/completed", thread=thread, turn=turn, item=item)

    def approval(self, thread: str, turn: str, item: str, command: str) -> int:
        """A command approval request: old runs keep the command text in ``reason``."""

        return self.event("item/commandExecution/requestApproval", source=AppEventSource.APPROVAL, thread=thread,
                          turn=turn, item=item, reason=command)

    # -- runtime_trace.jsonl -----------------------------------------------------------------
    def trace(self, seq: int, **row: Any) -> None:
        entry = {**_TRACE_DEFAULTS, **row, "timestamp": self.iso(), "event_sequence": seq, "generation": row.get("generation", 0)}
        entry.setdefault("tool_name", entry.get("action_kind"))
        if entry["tool_name"] is None:
            entry["tool_name"] = entry["action_kind"]
        self.store.append_runtime_trace(entry)

    def command(self, thread: str, turn: str, item: str, command: str, *, start: float, end: float, exit_code: int = 0,
                cwd: str = "/work/app", status: str | None = None, **trace: Any) -> int:
        """A coder command: the id-only events plus the trace row that names it."""

        seq = self.item(thread, turn, item, start=start, end=end)
        self.trace(seq, action_kind="commandExecution", command=command, cwd=cwd, exit_code=exit_code,
                   status=status or ("completed" if exit_code == 0 else "failed"), **trace)
        return seq

    def file_change(self, thread: str, turn: str, item: str, changed: list[str], *, start: float, end: float,
                    additions: int = 0, deletions: int = 0, **trace: Any) -> int:
        seq = self.item(thread, turn, item, start=start, end=end)
        self.trace(seq, action_kind="fileChange", status="completed", changed_files=changed[:20],
                   changed_files_count=len(changed), diff_additions=additions, diff_deletions=deletions,
                   changed_lines=additions + deletions, **trace)
        return seq

    # -- log.jsonl and supervisor_wakes.jsonl ---------------------------------------------------
    def log(self, row: dict[str, Any]) -> None:
        self.store.append_raw_log({"timestamp": self.iso(), **row})

    def wake(self, use_case: str, wake: int, thread: str | None, decision: dict[str, Any] | None, packet: dict[str, Any],
             *, status: str = "decision", error: str | None = None, turn: str | None = None, generation: int = 0,
             restart_count: int = 0, raw_text: str | None = None) -> None:
        """One wake audit record; *decision* goes through Bello's decision model when it is a runtime decision."""

        if decision is not None and use_case.startswith("runtime_monitor"):
            decision = SupervisorDecision(**decision, wake_sequence=wake, generation=generation).model_dump(mode="json")
        record = {"timestamp": self.iso(), "use_case": use_case, "wake_sequence": wake, "generation": generation,
                  "restart_count": restart_count, "thread_id": thread, "turn_id": turn, "status": status,
                  "decision": decision, "packet": {"wake_sequence": wake, "generation": generation, **packet},
                  "raw_text": raw_text if raw_text is not None else json.dumps(decision)}
        if error is not None:
            record["error"] = error
        self.store.append_supervisor_wake(record)

    # -- engine files ---------------------------------------------------------------------------
    def journal_thread(self, thread: str, **data: Any) -> None:
        """The runtime thread journal (``engines/runtime.sqlite3``) as Codex and Pi runs keep it."""

        assert self.journal is not None
        self.journal.save_thread(thread, data)

    def claude_thread(self, thread: str, *, model: str, effort: str | None = None, parent: str | None = None,
                      cwd: str = "/work/app", closed: bool = True, turns: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        record = {"id": thread, "model": model, "cwd": cwd, "tools": ["exec_command", "poll_command", "apply_patch"],
                  "claudeSessionId": fake_id("claude-session", thread), "hasSession": True, "turns": turns or [],
                  "closed": closed}
        if effort:
            record["effort"] = effort
        if parent:
            record["parentThreadId"] = parent
        self.claude[thread] = record
        return record

    def session(self, thread: str, turn: str, call: str, *, started: float, finished: float, exit_code: int | None = 0,
                status: str = "completed", output: str = "", timed_out: bool = False) -> None:
        self.sessions.append(_Session(
            id="cmd_" + hashlib.sha256(call.encode()).hexdigest(), thread_id=thread, turn_id=turn, call_id=call,
            fingerprint=hashlib.sha256(("fp", call).__repr__().encode()).hexdigest(), status=status,
            started_at=self.start + started, finished_at=self.start + finished, exit_code=exit_code,
            duration=finished - started, timed_out=timed_out, buffer=output, output_end=len(output)))

    def finish(self) -> Path:
        """Write the engine files and close the journal; returns the run folder."""

        if self.claude:
            claude_dir = self.state / "engines" / "claude"
            claude_dir.mkdir(parents=True, exist_ok=True)
            for record in self.claude.values():
                missing = [key for key in CLAUDE_THREAD_KEYS if key not in record]
                assert not missing, f"Claude thread {record['id']} lacks {missing}"
            (claude_dir / "threads.json").write_text(json.dumps({"version": CLAUDE_STATE_VERSION, "threads": self.claude},
                                                               ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        if self.sessions:
            manager = CommandSessionManager(self.state / "engines" / "commands")
            for session in self.sessions:
                session.done.set()
                manager._sessions[session.id] = session
            manager._persist()
        if self.journal is not None:
            self.journal.close()
            self.journal = None
        return self.root
