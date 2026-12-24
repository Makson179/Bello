"""Short run folders written the way Bello's controller writes them, for the map's regression tests.

Every line goes through Bello's own writers (``StateStore`` for config.json, events.jsonl,
log.jsonl, supervisor_wakes.jsonl, the checkpoint, PROGRESS.md and FINAL_REPORT.md;
``ActivityLog`` for activity.jsonl) with a clock that moves 1 ms per record, so records keep
the order they were written in across files (the map orders equal times by file). The helpers below copy the
controller's records: which file, which fields and in which order. Where the order or the
shape matters, the docstring names the code it follows, so a change there is easy to check
against these runs. Content (task, models, commands) is invented.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from supervisor.activity import ActivityLog
from supervisor.schemas import AppEvent, AppEventSource, BelloConfig, BelloStatus, FinalReport
from supervisor.state import ACTIVITY, StateStore

T0 = 1_795_000_000.0
RUN_ID = "4a1f0c9e-3b7d-4e62-9d5a-8c2b71e0f3a1"
CODER = "c0de0000-0000-4000-8000-000000000001"
CODER_MODEL = "claude-code/claude-sonnet-5-5"
REVIEW_MODEL = "claude-code/claude-sonnet-5-5"
ADVERSARY_MODEL = "claude-code/claude-haiku-5-5"
RUNTIME_MODEL = "claude-code/claude-haiku-5-5"
TASK = "# Make slugify keep every letter\n\nslugify must turn every letter into ASCII. Tests must pass.\n"
WORK = "/private/tmp/bello-coder-slug/workspace"
# What Bello puts in front of the checked report it delivers (controller_parts/completion_rules.py).
DEFINITIONS = ("Finding: a confirmed defect that requires correction.\n"
               "Observation: a concern that is not yet confirmed; investigate it and fix it only if confirmed.")


class _Clock:
    """Every reading is 1 ms later than the one before: one record per reading."""

    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> float:
        self.now += 0.001
        return self.now


class RealRun:
    """One run folder. Times passed to :meth:`at` are seconds after ``T0``."""

    def __init__(self, project: Path, *, completion_review: bool = True, adversary: bool = True, runtime: bool = True,
                 nnfc: bool = False, goal: bool = False, coder_model: str = CODER_MODEL, task: str = TASK,
                 start_coder: bool = True, pid: int | None = None) -> None:
        self.project = project
        project.mkdir(parents=True, exist_ok=True)
        (project / "TASK.md").write_text(task, encoding="utf-8")
        self.store = StateStore(project)
        config = BelloConfig(
            project_root=str(project), task="TASK.md", task_path="TASK.md", status="running",
            coder_mod=coder_model, coder_model=coder_model, runtime_mod=RUNTIME_MODEL, runtime_model=RUNTIME_MODEL,
            completion_mod=REVIEW_MODEL, completion_model=REVIEW_MODEL, adversary_mod=ADVERSARY_MODEL,
            adversary_model=ADVERSARY_MODEL, coder_intelligence="high", runtime_intelligence="low",
            completion_intelligence="low", adversary_intelligence="low", completion_review_enabled=completion_review,
            adversary=adversary, max_adversary_runs=1 if adversary else 0, runtime_enabled=runtime, cheap_runtime=False,
            goal=goal, no_need_for_context={"enabled": nnfc, "threshold_tokens": 14000, "retain_tokens": 3500},
        )
        self.store.initialize_bello(config, mode="fresh")
        self.clock = _Clock()
        self.activity = ActivityLog(self.store.path(ACTIVITY), enabled=True, clock=self.clock)
        self.activity.arm(run_id=RUN_ID, mode="fresh", generation=0, first_seq=0)
        if pid is not None:
            # run.meta names the controller's process (os.getpid()); a test names one that has ended.
            path = self.store.path(ACTIVITY)
            meta = json.loads(path.read_text(encoding="utf-8"))
            path.write_text(json.dumps({**meta, "pid": pid}) + "\n", encoding="utf-8")
        self.seq = 0
        self.items = 0
        self.wakes = 0
        self.generation = 0
        self.tokens = 0  # what each action adds to its agent's context; 0: the run keeps no usage
        self.contexts: dict[str, int] = {}
        self.used: dict[tuple[str, str], dict[str, int]] = {}
        self.coder = CODER
        self.turn = "turn-coder-1"
        self.coder_started = start_coder
        self.at(1)
        # The coder's copy of the project, made before preflight (controller.py:1228-1229, coder_lifecycle.py:314-323).
        self.log({"type": "coder_workspace_snapshot_created", "snapshot_root": WORK, "original_root": str(project),
                  "rewritten_symlinks": [], "excluded_external_symlinks": []})
        if not start_coder:
            return  # a preflight failure: the coder never starts (controller.py:1231-1320)
        self.thread(CODER, model=coder_model, effort="high", role="coder", engine=_engine(coder_model), nnfc=nnfc)
        self.activity.bind("coder", CODER, generation=0)
        self.config(coder_thread_id=CODER)

    # --- writers ------------------------------------------------------------------------------
    def at(self, seconds: float) -> "RealRun":
        self.clock.now = max(self.clock.now, T0 + seconds)
        return self

    def iso(self) -> str:
        return datetime.fromtimestamp(self.clock(), timezone.utc).isoformat()

    def event(self, event_type: str, *, source: AppEventSource = AppEventSource.SUPERVISOR, thread: str | None = None,
              turn: str | None = None, item: str | None = None, decision: Any = None, reason: str | None = None,
              payload: dict[str, Any] | None = None) -> int:
        self.seq += 1
        self.store.append_event(AppEvent(sequence=self.seq, timestamp=datetime.fromtimestamp(self.clock(), timezone.utc),
                                         generation=self.generation, source=source, event_type=event_type, thread_id=thread,
                                         turn_id=turn, item_id=item, decision=decision, reason=reason, payload=payload or {}))
        return self.seq

    def note(self, method: str, params: dict[str, Any], *, thread: str | None = None, turn: str | None = None,
             item: str | None = None, identity: dict[str, Any] | None = None) -> int:
        """An app-server notification: its events.jsonl skeleton, then its activity record (controller.py)."""

        seq = self.event(method, source=AppEventSource.APP_SERVER, thread=thread, turn=turn, item=item)
        self.activity.notification(method, params, seq=seq, thread_id=thread, turn_id=turn, item_id=item, identity=identity)
        return seq

    def log(self, row: dict[str, Any]) -> None:
        self.store.append_raw_log({"timestamp": self.iso(), "generation": self.generation, **row})

    def wake(self, use_case: str, thread: str | None, decision: dict[str, Any] | None, packet: dict[str, Any], *,
             wake: int, status: str = "decision", error: str | None = None) -> None:
        row = {"timestamp": self.iso(), "use_case": use_case, "wake_sequence": wake, "generation": self.generation,
               "restart_count": 0, "thread_id": thread, "turn_id": "turn-review", "packet": packet, "status": status}
        if decision is not None:
            row["decision"] = decision
        if error is not None:
            row["error"] = error
        self.store.append_supervisor_wake(row)

    def progress(self, line: str) -> None:
        self.store.append_text_locked("PROGRESS.md", line.rstrip("\n") + "\n")

    def config(self, **update: Any) -> None:
        if isinstance(update.get("status"), str):
            update["status"] = BelloStatus(update["status"])
        self.store.update_bello_config(lambda cfg: cfg.model_copy(update=update))

    def checkpoint(self, phase: str, *, state: str, detail: str | None = None) -> None:
        """The keys of ``_write_run_checkpoint`` (controller.py)."""

        cfg = self.store.get_bello_config()
        status = cfg.status.value if hasattr(cfg.status, "value") else str(cfg.status)
        self.store.write_run_checkpoint({
            "version": 1, "updated_at": self.iso(), "phase": phase, "state": state, "detail": detail, "status": status,
            "generation": cfg.generation, "coder_thread_id": cfg.coder_thread_id, "active_coder_turn_id": None,
            "revision_coder_active": False, "completion_return_count": cfg.completion_return_count,
            "adversary_run_count": cfg.adversary_run_count, "last_event_sequence": self.seq,
            "last_applied_supervisor_sequence": 0, "transport_recovery_total": 0, "workspace_path": WORK,
            "active_review": None})

    # --- the coder ------------------------------------------------------------------------------
    def thread(self, thread: str, *, model: str, effort: str, role: str, parent: str | None = None, engine: str = "claude-code",
               nnfc: bool = False) -> None:
        self.note("thread/started", {"threadId": thread, "thread": {"id": thread, "model": model, "parentThreadId": parent}},
                  thread=thread, identity={"engine": engine, "model": model, "effort": effort, "role": role, "parent": parent,
                                           "nnfc": nnfc, "nnfc_threshold": 14000, "async_tools": role != "runtime",
                                           "ephemeral": False})

    def item(self, item: dict[str, Any], *, thread: str | None = None, turn: str | None = None, took: float = 1.0,
             item_id: str | None = None, start: bool = True) -> str:
        thread = thread or self.coder
        turn = turn or self.turn
        self.items += 1
        item_id = item_id or f"tool-{self.items:064x}"
        if self.tokens:
            self.request(self.tokens, thread=thread, turn=turn)
        if start:
            self.note("item/started", {"threadId": thread, "turnId": turn, "item": {**item, "id": item_id, "status": "inProgress"}},
                      thread=thread, turn=turn, item=item_id)
        self.clock.now += took
        done = {**item, "id": item_id}
        done.setdefault("status", "completed")
        done.setdefault("durationMs", int(took * 1000))
        self.note("item/completed", {"threadId": thread, "turnId": turn, "item": done}, thread=thread, turn=turn, item=item_id)
        return item_id

    def request(self, added: int, *, thread: str | None = None, turn: str | None = None) -> None:
        """A model request on Claude Code (the ``context`` event of runtime/claude.py): what the thread had before is
        read from the provider's cache, what is new is written to it. The first one brings the instructions and the task."""

        thread, turn = thread or self.coder, turn or self.turn
        read = self.contexts.get(thread, 0)
        new = added if read else added + 6000
        self.contexts[thread] = read + new
        used = self.used.setdefault((thread, turn), {"input_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0})
        for key, count in zip(used, (2, read, new)):
            used[key] += count
        self.activity.client_event("context", {"engine": "claude-code", "thread": thread, "turn": turn, "prompt": 2 + read + new,
                                               "input": 2, "cache_read": read, "cache_write": new})

    def turn_ends(self, output: int, *, thread: str | None = None, turn: str | None = None) -> None:
        """A turn is over: what its requests used together and the ``output`` they wrote."""

        thread, turn = thread or self.coder, turn or self.turn
        usage = {**self.used.pop((thread, turn), {}), "output_tokens": output}
        self.note("turn/completed", {"threadId": thread, "turn": {"id": turn, "status": "completed", "usage": usage}}, thread=thread, turn=turn)

    def command(self, command: str, *, output: str = "", exit_code: int = 0, thread: str | None = None, took: float = 1.0,
                item_id: str | None = None, start: bool = True) -> str:
        return self.item({"type": "commandExecution", "command": command, "cwd": WORK, "exitCode": exit_code,
                          "aggregatedOutput": output}, thread=thread, took=took, item_id=item_id, start=start)

    def write(self, *paths: str, thread: str | None = None) -> str:
        return self.item({"type": "fileChange", "changes": [{"path": f"{WORK}/{path}", "kind": {"type": "update"}}
                                                            for path in paths]}, thread=thread)

    def message(self, text: str, *, thread: str | None = None) -> int:
        self.items += 1
        thread = thread or self.coder
        return self.note("item/completed", {"threadId": thread, "turnId": self.turn,
                                            "item": {"id": f"msg-{self.items}", "type": "agentMessage", "text": text}},
                         thread=thread, turn=self.turn, item=f"msg-{self.items}")

    def ready(self, text: str = "All tests pass. BELLO_READY_FOR_REVIEW") -> int:
        """The marker message, then ``mark ready`` (completion.py:201)."""

        seq = self.message(text)
        self.activity.mark("ready", seq=seq, item=f"msg-{self.items}")
        return seq

    def deliver(self, text: str, *, new_turn: bool = False) -> None:
        """``mark deliver`` after a message reached the coder (coder_lifecycle.py:387-391)."""

        self.activity.mark("deliver", thread=self.coder, text=text, chars=len(text), new_turn=new_turn)

    def trace(self, seq: int, *, command: str | None, files: list[str], lines: int, additions: int, deletions: int,
              kind: str = "commandExecution") -> None:
        """A runtime_trace.jsonl row: the workspace diff after one root-coder action (runtime_review.py)."""

        self.store.append_runtime_trace({
            "timestamp": self.iso(), "event_sequence": seq, "event_type": "item/completed", "generation": self.generation,
            "action_kind": kind, "command": command, "cwd": WORK, "exit_code": 0, "status": "completed", "timed_out": False,
            "changed_files": files, "changed_files_count": len(files), "changed_lines": lines, "diff_additions": additions,
            "diff_deletions": deletions, "should_wake_runtime_supervisor": False, "skipped_noop": True,
            "trigger_reasons": [], "deterministic_action": False})

    def escalated_command(self, command: str, *, denied: bool, by: str, reason: str, thread: str | None = None,
                          deliver: bool = True, judged_wake: int | None = None) -> str:
        """A command that asks to leave the sandbox (``require_escalated``): item started, then the approval
        request and its resolution (controller.py:1661-1787), then the item completes (declined when denied)."""

        thread = thread or self.coder
        self.items += 1
        item_id = f"tool-{self.items:064x}"
        item = {"type": "commandExecution", "command": command, "cwd": WORK}
        self.note("item/started", {"threadId": thread, "turnId": self.turn, "item": {**item, "id": item_id, "status": "inProgress"}},
                  thread=thread, turn=self.turn, item=item_id)
        method = "item/commandExecution/requestApproval"
        request = f"req-{self.items}"
        seq = self.event(method, source=AppEventSource.APPROVAL, thread=thread, turn=self.turn, item=item_id, reason=command)
        self.activity.approval(phase="requested", request=request, thread=thread, turn=self.turn, item=item_id, method=method,
                               command=command, seq=seq)
        self.clock.now += 0.5
        runtime_on = self.store.get_bello_config().runtime_enabled
        if by == "runtime" and judged_wake is not None:
            # The runtime model judged it (approvals.py): a runtime_monitor wake line with the approval's
            # context, which names no thread (schemas/models.py), before the resolution.
            self.wake("runtime_monitor", "7e7e0000-0000-4000-8000-0000000000aa",
                      {"decision": "deny" if denied else "approve", "reason": reason},
                      {"current_summary": f"Approval request: {command}", "triggering_server_request_id": request,
                       "approval_context": {"item_id": item_id, "command": command, "server_request_id": request}},
                      wake=judged_wake)
        self.activity.approval(phase="resolved", request=request, thread=thread, item=item_id,
                               decision="decline" if denied else "accept", denied=denied, reason=reason, by=by, latency_ms=500)
        if denied and deliver and thread == self.coder and runtime_on:
            self.deliver(reason)
        self.clock.now += 0.2
        done = {**item, "id": item_id, "status": "declined" if denied else "completed"}
        if not denied:
            done.update({"exitCode": 0, "aggregatedOutput": "ok"})
        self.note("item/completed", {"threadId": thread, "turnId": self.turn, "item": done}, thread=thread, turn=self.turn, item=item_id)
        return item_id

    # --- reviews ---------------------------------------------------------------------------------
    def completion_review(self, decision: str = "accept", *, reason: str = "The work matches the task; tests pass.",
                          message: str | None = None, attempt: int = 1) -> int:
        """A completion review (runtime_review.py:1051-1066, completion.py:621 for the anchor)."""

        self.wakes += 10
        wake = self.seq + self.wakes
        thread = f"c0c0{wake:04d}-0000-4000-8000-000000000002"
        summary = "Coder provided exact readiness marker; running configured final reviews."
        self.activity.review("started", "completion", wake=wake, seq=self.seq, model=REVIEW_MODEL, attempt=attempt, summary=summary)
        self.activity.bind("completion_review", thread)
        self.thread(thread, model=REVIEW_MODEL, effort="low", role="completion_review")
        self.command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK", thread=thread, took=2)
        body = {"decision": decision, "reason": reason}
        if message:
            body["message_to_coder"] = message
        self.wake("completion_review", thread, body, {"current_summary": summary, "completion_attempt_count": attempt - 1}, wake=wake)
        self.activity.review("finished", "completion", wake=wake, seq=self.seq, model=REVIEW_MODEL, attempt=attempt,
                             summary=summary, decision=decision, reason=reason, message=message, status="decision",
                             latency_ms=4000)
        if decision == "accept":
            self.log({"type": "completion_review_anchor", "decision": "accept", "wake_sequence": wake, "reason": reason,
                      "packet_mode": "full", "changed_files": ["textkit/slug.py"], "validation_ids": ["validation-1"]})
        else:
            self.event(f"completion/{decision}", decision=decision, reason=reason)
        return wake

    def completion_review_fails(self, *, error: str = "no_message", attempt: int = 1,
                                message: str = "supervisor check timed out after 900s without a structured answer") -> int:
        """A completion review whose model call gives no answer: the review's error record
        (runtime_review.py:1094-1098), the recovery log row (completion.py:522-532), then the retry
        event (completion.py:556-561). Bello then retries on a fresh thread."""

        self.wakes += 10
        wake = self.seq + self.wakes
        thread = f"c0c0{wake:04d}-0000-4000-8000-00000000000f"
        summary = "Coder provided exact readiness marker; running configured final reviews."
        self.activity.review("started", "completion", wake=wake, seq=self.seq, model=REVIEW_MODEL, attempt=attempt, summary=summary)
        self.activity.bind("completion_review", thread)
        self.thread(thread, model=REVIEW_MODEL, effort="low", role="completion_review")
        self.clock.now += 30
        self.activity.review("finished", "completion", wake=wake, seq=self.seq, model=REVIEW_MODEL, summary=summary,
                             status="error", error=error, latency_ms=30000)
        self.log({"type": "provider_failure_recovery", "kind": error, "scope": "completion_review", "attempts_before": 0,
                  "completion_review": True, "message": message})
        self.event("provider/no_message_retry", decision="retry", reason=f"supervisor check failed ({error}): {message}")
        return wake

    def adversary_report(self, *, wake: int, findings: bool = False, report_chars: int = 1900, steps: int = 1,
                         requests: tuple[tuple[str, bool, str, str], ...] = ()) -> str:
        """The adversary attacks its copy and writes its report (completion.py:695-847).

        ``requests``: ``(command, denied, by, reason)`` it makes to leave its sandbox during the attack.
        """

        thread = "adad0000-0000-4000-8000-000000000003"
        self.config(adversary_run_count=1, completion_returns_since_adversary=0)
        self.checkpoint("adversary", state="active")
        self.activity.review("started", "adversary", run=1, max_runs=1, wake=wake, model=ADVERSARY_MODEL)
        self.activity.bind("adversary", thread)
        self.thread(thread, model=ADVERSARY_MODEL, effort="low", role="adversary")
        for number in range(steps):
            self.command(f"python3 -c 'probe {number}'", output="ok", thread=thread, took=3)
        for command, denied, by, reason in requests:
            self.escalated_command(command, denied=denied, by=by, reason=reason, thread=thread)
        self.activity.review("finished", "adversary", status="decision", thread=thread, findings=findings,
                             report_chars=report_chars, run=1, max_runs=1, wake=wake, latency_ms=20000)
        self.checkpoint("adversary_report", state="stable")
        self.log({"type": "adversary_report", "completion_wake_sequence": wake, "latest_relevant_change_sequence": self.seq,
                  "validation_sequence": self.seq, "workspace_state_id": "ws-1", "candidate_finding": findings,
                  "thread_id": thread, "turn_id": "turn-adv", "adversary_run_count": 1, "max_adversary_runs": 1,
                  "report_chars": report_chars, "report_sha256": "0" * 64})
        self.event("adversary/report_ready", decision="normalize", reason="pre-complete adversarial report is ready for normalization")
        return thread

    def typed(self, text: str) -> None:
        """A line you type: ``user/input`` first, whatever it is (controller.py:1613-1660)."""

        self.event("user/input", source=AppEventSource.USER, reason=text.strip())
        if text.strip() in {"/pause", "\x03"}:
            self.config(status="paused")
        elif text.strip() == "/resume":
            self.config(status="running")

    def runtime_review(self, summary: str, *, decision: str = "noop", message: str | None = None,
                       triggers: tuple[str, ...] = ()) -> int:
        """A runtime check (runtime_review.py:1086-1098) with its wake record."""

        self.wakes += 10
        wake = self.seq + self.wakes
        thread = f"7e7e{wake:04d}-0000-4000-8000-000000000005"
        self.activity.review("started", "runtime", wake=wake, seq=self.seq, model=RUNTIME_MODEL, summary=summary,
                             triggers=list(triggers))
        self.activity.bind("runtime", thread)
        self.clock.now += 4
        body = {"decision": decision, "reason": "Checked."}
        if message:
            body["message_to_coder"] = message
        self.wake("runtime_monitor", thread, body, {"current_summary": summary}, wake=wake)
        self.activity.review("finished", "runtime", wake=wake, seq=self.seq, model=RUNTIME_MODEL, summary=summary,
                             decision=decision, reason="Checked.", message=message, status="decision", latency_ms=4000)
        if decision == "intervene" and message:
            self.deliver(message)
        return wake

    def restart(self, reason: str, *, happens: bool = True) -> None:
        """A restart (coder_lifecycle.py:1038-1220). On the runtime's path the event and the mark come first and
        the cap is checked after them; ``happens=False`` stops there, as the cap does."""

        self.event("controller/restart", reason=reason)
        self.activity.mark("restart", reason=reason, generation=self.generation, restarts=0)
        if not happens:
            return
        self.store.write_handoff('{"objective": "Make slugify keep every letter", "restart_reason": "' + reason + '"}')
        self.generation += 1
        self.config(generation=self.generation, restart_count=1, status="running")
        self.coder = f"c0de0000-0000-4000-8000-0000000000{self.generation:02d}"
        self.turn = f"turn-coder-gen{self.generation}"
        self.thread(self.coder, model=CODER_MODEL, effort="high", role="coder")
        self.activity.bind("coder", self.coder, generation=self.generation)

    def adversary_fails(self, *, wake: int, error: str) -> None:
        """The adversary's attempts fail (completion.py:752-776); an optional adversary lets the accept stand
        (completion.py:1282-1291)."""

        thread = "adad0000-0000-4000-8000-000000000003"
        self.config(adversary_run_count=1)
        self.activity.review("started", "adversary", run=1, max_runs=1, wake=wake, model=ADVERSARY_MODEL)
        self.activity.bind("adversary", thread)
        self.thread(thread, model=ADVERSARY_MODEL, effort="low", role="adversary")
        self.clock.now += 20
        self.activity.review("finished", "adversary", status="error", error=error, run=1, max_runs=1, latency_ms=20000)
        self.log({"type": "adversary_error", "completion_wake_sequence": wake, "adversary_run_count": 1,
                  "max_adversary_runs": 1, "error": error})
        self.event("adversary/unavailable", reason=error)

    def checker_starts(self, *, wake: int) -> str:
        """The adversary report controller starts: its own thread, started with the completion_review runtime role
        (completion.py:882-885, supervisor_agent.py:360-395)."""

        thread = "cecc0000-0000-4000-8000-000000000004"
        self.checkpoint("adversary_report_review", state="active")
        self.activity.review("started", "adv_report", wake=wake, model=REVIEW_MODEL)
        self.activity.bind("adv_report_controller", thread)
        self.thread(thread, model=REVIEW_MODEL, effort="low", role="completion_review")
        for name in ("TASK.md", "raw_adversary_report.md"):
            self.item({"type": "fileRead", "tool": "read_file", "paths": [f"/private/var/folders/T/bello-adv-report-controller-k2j8/{name}"]},
                      thread=thread, turn="turn-check", took=0.2)
        return thread

    def checker_decides(self, *, wake: int, forward: bool, reason: str, report: str | None, deliver: bool = True) -> None:
        """Its decision: wake line, activity, log row, event, PROGRESS, then the delivery (completion.py:888-1487)."""

        thread = "cecc0000-0000-4000-8000-000000000004"
        decision = {"forward_to_coder": forward, "reason": reason, "report_to_coder": report if forward else None}
        self.wake("adv_report_controller", thread, decision, {"task_path": "TASK.md", "latest_event_sequence": self.seq}, wake=wake)
        self.activity.review("finished", "adv_report", status="decision", wake=wake, forward=forward, reason=reason,
                             message=report if forward else None, latency_ms=8000)
        self.log({"type": "adv_report_controller_decision", "completion_wake_sequence": wake, "forward_to_coder": forward,
                  "reason": reason, "report_to_coder": report if forward else None})
        self.event("adversary/report_normalized", decision="return" if forward else "complete", reason=reason)
        if forward:
            self.progress(f"- Adversary report controller returned: {reason}; uncovered=Normalized adversary findings or "
                          "observations require coder follow-up.")
            if deliver:
                self.deliver(f"{DEFINITIONS}\n\n{report.strip()}")

    def checker_refused(self, *, wake: int, forward: bool, reason: str, report: str | None,
                        summary: str = "adversary normalization became stale because the workspace changed") -> None:
        """A decision Bello records and then refuses as stale (completion.py:887-924, 1023-1039): the wake line and
        the activity record of the decision, no log row, then the failure event and the end."""

        thread = "cecc0000-0000-4000-8000-000000000004"
        decision = {"forward_to_coder": forward, "reason": reason, "report_to_coder": report if forward else None}
        self.wake("adv_report_controller", thread, decision, {"task_path": "TASK.md", "latest_event_sequence": self.seq}, wake=wake)
        self.activity.review("finished", "adv_report", status="decision", wake=wake, forward=forward, reason=reason,
                             message=report if forward else None, latency_ms=8000)
        self.progress(f"- adv_report_controller failed ({summary}); the raw adversary report was not sent to the coder.")
        self.event("adversary/report_controller_failed", reason=summary)
        self.finish("provider_failure", f"adv_report_controller failed: {summary}")

    def checker_discarded(self, *, wake: int, reason: str = "adversary report controller completed after lifecycle changed") -> None:
        """The run changed during the check (a restart): Bello discards the decision (completion.py:907-916)."""

        thread = "cecc0000-0000-4000-8000-000000000004"
        decision = {"forward_to_coder": True, "reason": "0 findings; 1 observation carried verbatim.",
                    "report_to_coder": "## Observations requiring investigation\n\n- One."}
        self.wake("adv_report_controller", thread, decision, {"task_path": "TASK.md", "latest_event_sequence": self.seq}, wake=wake)
        self.activity.review("finished", "adv_report", status="decision", wake=wake, forward=True, reason=decision["reason"],
                             message=decision["report_to_coder"], latency_ms=8000)
        cfg = self.store.get_bello_config()
        self.log({"type": "stale_adversary_result_discarded", "packet_generation": 0, "current_generation": cfg.generation,
                  "packet_thread_id": CODER, "current_thread_id": cfg.coder_thread_id, "reason": reason})

    def adversary_cannot_start(self, *, wake: int, error: str = "snapshot setup failed: OSError: no space left on device") -> None:
        """The adversary's copy cannot be made (completion.py:720-735): a started record and no more, then the
        optional adversary's 'unavailable' and the accept (1268-1291)."""

        self.config(adversary_run_count=1)
        self.activity.review("started", "adversary", run=1, max_runs=1, wake=wake, model=ADVERSARY_MODEL)
        self.event("adversary/unavailable", reason=error)

    def checker_fails(self, *, wake: int, summary: str = "agent or structured-output failure") -> None:
        """No decision (completion.py:893-897, 1067-1084): the wake error, activity error, PROGRESS, the event,
        then the run ends as a provider failure."""

        self.wake("adv_report_controller", "cecc0000-0000-4000-8000-000000000004", None,
                  {"task_path": "TASK.md", "latest_event_sequence": self.seq}, wake=wake, status="error",
                  error="adv_report_controller decision failed")
        self.activity.review("finished", "adv_report", status="error", wake=wake, latency_ms=9000)
        self.progress(f"- adv_report_controller failed ({summary}); the raw adversary report was not sent to the coder.")
        self.event("adversary/report_controller_failed", reason=summary)
        self.finish("provider_failure", f"adv_report_controller failed: {summary}")

    # --- the end -----------------------------------------------------------------------------------
    def budget_finalize(self, reason: str = "post-adversary completion review budget exhausted") -> None:
        """completion.py:1123-1145."""

        self.progress("- Bounded completion policy reached its final review budget after the coder applied the last return; "
                      "finalizing without fabricating a completion-review accept.")
        self.event("completion/budget_finalize", reason=reason, decision={
            "kind": "complete", "completion_return_count": 0, "completion_returns_since_adversary": 0,
            "adversary_run_count": 1, "max_adversary_runs": 1})

    def review_disabled_finalize(self) -> None:
        """completion.py:1182-1197: completion review and adversary both off."""

        self.progress("- Coder readiness marker accepted without review because completion review and the adversary are disabled.")
        self.event("completion/review_disabled_finalize", reason="coder readiness marker with completion review disabled")

    def patch_applied(self, *paths: str) -> None:
        """shutdown.py:242-277."""

        self.log({"type": "coder_snapshot_patch_applied", "snapshot_root": WORK, "original_root": str(self.project),
                  "applied": True, "changed_paths": list(paths), "ignored_paths": [], "patch_bytes": 900})
        self.progress(f"- Applied accepted coder snapshot patch to the real workspace ({len(paths)} paths).")

    def patch_fails(self, *, error: str = "error: patch failed: textkit/slug.py:3") -> str:
        """shutdown.py:183-240: the accepted patch does not apply; the copy is preserved first."""

        preserved = str(self.project / ".supervisor" / "recovery" / "run1" / "workspace")
        self.progress(f"- Preserved coder workspace for recovery at {preserved} (patch_failed).")
        self.log({"type": "coder_workspace_preserved", "reason": "patch_failed", "workspace": preserved})
        self.progress(f"- escalated: accepted snapshot could not be applied to the real workspace; snapshot preserved at {preserved}: {error}")
        self.log({"type": "coder_snapshot_patch_failed", "snapshot_root": preserved, "original_root": str(self.project),
                  "error_type": "SnapshotPatchError", "error": error})
        return preserved

    def finish(self, status: str, result: str, *, accepted: bool | None = None, files: list[str] | None = None) -> None:
        """``finalize`` (shutdown.py:91-174): for an end that is not complete, the coder's copy is preserved first
        (shutdown.py:125-131, 193-199, 282-306); then FINAL_REPORT, the config status, the terminal checkpoint."""

        if status != "complete" and self.coder_started and "preserved at" not in result:
            preserved = str(self.project / ".supervisor" / "recovery" / "run1" / "workspace")
            self.progress(f"- Preserved coder workspace for recovery at {preserved} ({status}).")
            self.log({"type": "coder_workspace_preserved", "reason": status, "workspace": preserved})
            result = f"{result}; unaccepted coder workspace preserved at {preserved}"

        self.store.write_final_report(FinalReport(task_path=str(self.project / "TASK.md"), status=status, result=result,
                                                  files_changed=files or [], validations=[], denied_actions=[],
                                                  interventions=0, restarts=0, completion_review_accepted=accepted,
                                                  completion_returns=0, completion_restarts=0, no_marker_idle_nudges=0))
        self.config(status=status)
        self.checkpoint("terminal", state="terminal", detail=result)


def _engine(model: str) -> str:
    if model.startswith("acp-"):
        return "acp"
    return "claude-code" if model.startswith("claude-code/") else "codex"


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
