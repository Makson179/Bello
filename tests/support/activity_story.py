"""Write a deterministic run folder the way a Bello with the activity log does.

The scenario is invented: a coder builds a small Markdown table formatter with
two subagents, the log distiller, cheap triage, a runtime intervention, a
native Codex context compaction, two completion reviews and an adversary run.
Every line is written by the real writers (``ActivityLog`` and ``StateStore``)
with a fixed clock, so the map built from it is stable enough for golden tests.

    python -m tests.support.activity_story OUT_DIR
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from supervisor.activity import ActivityLog
from supervisor.schemas import AppEvent, AppEventSource, BelloConfig
from supervisor.state import ACTIVITY, StateStore

START = 1793452440.0  # 2026-10-31T13:14:00Z
RUN_ID = "c75df77f-d33c-4d9d-837b-7c77dee8a963"
CODER = "b3cd5540-79c7-4e4f-867c-e0444d03ada6"
SUB1 = "d4156625-a93d-4106-b7d9-43f8c4293bf5"
SUB2 = "2d68a704-5a03-467b-a956-522f9ae1ef87"
TRIAGE = "ccc098ff-c787-4ef6-b389-80ffb28a7d4d"
RUNTIME = "eb2e362b-313e-4016-a0f7-f64b73c8fc73"
COMPLETION = "184eeee4-fe00-45d3-bdb6-544cf2ddb68c"
COMPLETION2 = "842a8b9b-3d64-474d-8bd9-1ad9e0f08bcf"
ADVERSARY = "142d3c1c-2669-442e-afce-d4f1ae91f17e"
NORMALIZER = "28b0b164-7eb3-4aba-aac1-d7498b344ed4"
CODER_MODEL = "openai-codex/gpt-5.6"
RUNTIME_MODEL = "openai-codex/gpt-5.6-mini"
REVIEW_MODEL = "claude-code/claude-sonnet-5-5"
TASK = """# Build a Markdown table formatter

Write a small Node library and command-line tool that turns CSV input into aligned Markdown
tables: column alignment, pipe escaping, wide characters and a --width option. Tests must pass.
"""
WORK = "/tmp/bello-coder-tablefmt/workspace"


class _Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> float:
        return self.now


class Writer:
    def __init__(self, project: Path) -> None:
        self.project = project
        project.mkdir(parents=True, exist_ok=True)
        (project / "TASK.md").write_text(TASK, encoding="utf-8", newline="\n")  # the same bytes on every platform
        self.store = StateStore(project)
        config = BelloConfig(
            project_root=str(project), task="TASK.md", task_path="TASK.md",
            coder_mod=CODER_MODEL, runtime_mod=RUNTIME_MODEL, completion_mod=REVIEW_MODEL, adversary_mod=CODER_MODEL,
            coder_model=CODER_MODEL, runtime_model=RUNTIME_MODEL, completion_model=REVIEW_MODEL, adversary_model=CODER_MODEL,
            coder_intelligence="high", runtime_intelligence="high", completion_intelligence="high",
            adversary_intelligence="high", cheap_runtime=True, adversary=True, max_adversary_runs=1,
            no_need_for_context={"enabled": True, "threshold_tokens": 36000, "retain_tokens": 9000},
            coder_thread_id=CODER, status="running",
        )
        self.store.initialize_bello(config, mode="fresh")
        self.clock = _Clock()
        self.activity = ActivityLog(self.store.path(ACTIVITY), enabled=True, clock=self.clock)
        self.seq = 0
        self.activity.arm(run_id=RUN_ID, mode="fresh", generation=0, first_seq=0)

    def at(self, seconds: float) -> None:
        self.clock.now = START + seconds

    def iso(self) -> str:
        return datetime.fromtimestamp(self.clock.now, timezone.utc).isoformat()

    def event(self, method: str, *, thread: str | None = None, turn: str | None = None, item: str | None = None,
              source: AppEventSource = AppEventSource.APP_SERVER, decision: Any = None, reason: str | None = None,
              payload: dict[str, Any] | None = None) -> int:
        self.seq += 1
        event = AppEvent(sequence=self.seq, timestamp=datetime.fromtimestamp(self.clock.now, timezone.utc), generation=0,
                         source=source, event_type=method, thread_id=thread, turn_id=turn, item_id=item,
                         decision=decision, reason=reason, payload=payload or {})
        self.store.append_event(event)
        return self.seq

    def note(self, method: str, params: dict[str, Any], *, thread: str | None = None, turn: str | None = None,
             item: str | None = None, identity: dict[str, Any] | None = None) -> int:
        """One app-server notification: the events.jsonl skeleton plus its activity record."""

        seq = self.event(method, thread=thread, turn=turn, item=item)
        self.activity.notification(method, params, seq=seq, thread_id=thread, turn_id=turn, item_id=item, identity=identity)
        return seq

    def thread(self, thread: str, *, model: str, effort: str, role: str, parent: str | None = None, engine: str = "codex") -> None:
        self.note("thread/started", {"threadId": thread, "thread": {"id": thread, "model": model, "reasoningEffort": effort,
                                                                    "parentThreadId": parent, "status": "idle"}},
                  thread=thread, identity={"engine": engine, "model": model, "effort": effort, "role": role, "parent": parent,
                                           "nnfc": role == "coder", "nnfc_threshold": 36000 if role == "coder" else None,
                                           "async_tools": True})

    def item(self, thread: str, turn: str, item_id: str, item: dict[str, Any], *, start: float, end: float) -> None:
        self.at(start)
        self.note("item/started", {"threadId": thread, "turnId": turn, "item": {**item, "id": item_id, "status": "inProgress",
                                                                              "aggregatedOutput": None}},
                  thread=thread, turn=turn, item=item_id)
        self.at(end)
        done = {**item, "id": item_id}
        done.setdefault("status", "completed")
        done.setdefault("durationMs", int((end - start) * 1000))
        self.note("item/completed", {"threadId": thread, "turnId": turn, "item": done}, thread=thread, turn=turn, item=item_id)

    def message(self, thread: str, turn: str, item_id: str, text: str, at: float) -> int:
        self.at(at)
        return self.note("item/completed", {"threadId": thread, "turnId": turn, "item": {"id": item_id, "type": "agentMessage", "text": text}},
                         thread=thread, turn=turn, item=item_id)

    def usage(self, thread: str, turn: str, context: int, at: float) -> None:
        self.at(at)
        self.note("thread/tokenUsage/updated", {"threadId": thread, "turnId": turn, "tokenUsage": {
            "total": {"inputTokens": context * 3, "cachedInputTokens": context * 2, "outputTokens": context // 10,
                      "totalTokens": context * 3 + context // 10},
            "last": {"inputTokens": context - 600, "outputTokens": 600}, "modelContextWindow": 272000}},
            thread=thread, turn=turn)

    def log(self, row: dict[str, Any]) -> None:
        self.store.append_raw_log({"timestamp": self.iso(), **row})

    def wake(self, use_case: str, wake: int, thread: str, decision: dict[str, Any], packet: dict[str, Any]) -> None:
        self.store.append_supervisor_wake({"timestamp": self.iso(), "use_case": use_case, "wake_sequence": wake, "generation": 0,
                                           "restart_count": 0, "thread_id": thread, "turn_id": "turn-r", "status": "decision",
                                           "decision": decision, "packet": packet, "raw_text": json.dumps(decision)})

    def config(self, **update: Any) -> None:
        self.store.update_bello_config(lambda cfg: cfg.model_copy(update=update))


def _command(command: str, output: str | None = None, **extra: Any) -> dict[str, Any]:
    item = {"type": "commandExecution", "command": command, "cwd": WORK, **extra}
    if output is not None:
        item["aggregatedOutput"] = output
    return item


def _files(*paths: str, kind: str = "add") -> dict[str, Any]:
    return {"type": "fileChange", "changes": [{"path": f"{WORK}/{path}", "kind": {"type": kind}} for path in paths]}


SUB1_TASK = ("Survey how common Markdown renderers treat tables: alignment rows, escaped pipes and wide characters. "
             "Report only pages you actually read.")
SUB2_TASK = ("Independent edge-case review for the table formatter: list inputs that break naive tables and turn them "
             "into a test matrix the coder can check.")
SUB1_RESULT = "## Survey summary\n\nAlignment rows, pipe escaping and wide-character widths in notes/renderer-survey.md."
SUB2_RESULT = "## Edge-case matrix\n\nRagged rows, empty cells, escaped pipes and header-only input: 11 cases in notes/edge-cases.md."
RUNTIME_MESSAGE = "Look at the two failing cases and the row-padding code, fix them, then rerun only the formatter tests."
RUNTIME_REASON = "The same test failure came back after edits; point the coder at the two failing cases."
READY_SUMMARY = "Coder provided exact readiness marker; running configured final reviews."
ACCEPT_REASON = ("Reading src/format.js confirms padding by display width and escaped pipes; "
                 "the tests pass on a fresh run.")
ACCEPT2_REASON = "Both fixes check out; the changes since the first accept are covered by new tests."
REPORT = ("## Findings requiring correction\n\n1. Header-only input prints no separator row.\n"
          "2. --width 0 is accepted and truncates every cell to nothing.\n\n"
          "## Observations requiring investigation\n\n- A CSV file that starts with a byte-order mark keeps it in the first header cell.")
REPORT_REASON = "2 findings in the raw report; 2 kept, 0 rejected, 0 downgraded; 1 observation carried verbatim."
# What Bello delivers: fixed definitions, then the checked report (controller_parts/completion_rules.py).
REPORT_DELIVERED = ("Finding: a confirmed defect that requires correction.\n"
                    "Observation: a concern that is not yet confirmed; investigate it and fix it only if confirmed.\n\n" + REPORT)
CHECK_DIR = "/private/var/folders/x7/T/bello-adv-report-tablefmt"
FAILING = "# tests 9\n# pass 7\n# fail 2\n"
EDGE_CHECK = "tool-" + "6f2c" * 16  # Bello's tool host names its items tool-<sha256>


def write_run(project: Path) -> Path:  # noqa: PLR0915 - one scripted story
    w = Writer(project)
    a = w.activity
    T = "turn-coder-1"
    # 00:01 coder starts and looks around
    w.at(1)
    w.thread(CODER, model=CODER_MODEL, effort="high", role="coder")
    a.bind("coder", CODER, generation=0)
    w.note("turn/started", {"threadId": CODER, "turnId": T, "turn": {"id": T, "status": "inProgress"}}, thread=CODER, turn=T)
    w.message(CODER, T, "m-1", "I'll read TASK.md and look around, then hand the renderer survey and the edge-case review to two subagents.", 3)
    w.item(CODER, T, "c-read", _command("/bin/zsh -lc \"sed -n '1,200p' TASK.md\"", TASK, exitCode=0), start=5, end=6)
    w.item(CODER, T, "c-ls", _command("/bin/zsh -lc 'ls -la'", "TASK.md\n", exitCode=0), start=7, end=8)
    w.usage(CODER, T, 7600, 9)
    # 01:36 spawn two subagents
    for child, task, start in ((SUB1, SUB1_TASK, 96), (SUB2, SUB2_TASK, 97)):
        w.at(start)
        w.thread(child, model=REVIEW_MODEL, effort="medium", role="coder", parent=CODER, engine="claude-code")
        a.client_event("spawn", {"parent": CODER, "child": child, "turn": T, "model": REVIEW_MODEL,
                                 "effort": "medium", "message": task})
    S1, S2 = "turn-s1", "turn-s2"
    w.at(115)
    w.note("turn/started", {"threadId": SUB1, "turnId": S1, "turn": {"id": S1}}, thread=SUB1, turn=S1)
    w.note("turn/started", {"threadId": SUB2, "turnId": S2, "turn": {"id": S2}}, thread=SUB2, turn=S2)
    w.item(SUB1, S1, "s1-fetch", _command('curl -sL -o /tmp/spec.html "https://spec.example.org/tables" && '
                                          'curl -sL -o /tmp/guide.html "https://guide.example.net/markdown"',
                                          "HTTP 200\nHTTP 200", exitCode=0), start=150, end=158)
    w.message(SUB2, S2, "s2-m1", "Edge cases first: ragged rows, empty cells, pipes inside cells, and an input with only a header.", 171)
    # 03:08 coder writes the formatter
    w.item(CODER, T, "c-w1", _files("src/format.js"), start=188, end=195)
    w.at(197)
    a.review("started", "triage", wake=17, seq=w.seq, model=RUNTIME_MODEL, effort="medium",
             triggers=["suspicious_file_touched"], summary="Runtime trigger (suspicious_file_touched): file change completed: 1 changes", item="c-w1")
    w.at(214)
    w.log({"type": "cheap_runtime_review", "wake_sequence": 17, "generation": 0, "decision": "noop", "reason_code": "benign_diff",
           "trigger_reasons": ["suspicious_file_touched"], "model": RUNTIME_MODEL, "latency_seconds": 17.4,
           "full_supervisor_fallback": False, "current_summary": "Runtime trigger (suspicious_file_touched): file change completed: 1 changes"})
    a.review("finished", "triage", wake=17, decision="noop", reason_code="benign_diff", status="decision", latency_ms=17400,
             packet_chars=42000, triggers=["suspicious_file_touched"])
    w.item(CODER, T, "c-w2", _files("bin/tablefmt.js", "src/align.js", "src/escape.js"), start=402, end=409)
    w.item(SUB2, S2, "s2-w", _files("notes/edge-cases.md"), start=403, end=411)
    w.item(SUB1, S1, "s1-search", {"type": "webSearch", "query": "Markdown table pipe escaping in renderers"}, start=466, end=470)
    w.item(CODER, T, "c-w3", _files("test/format.test.js"), start=531, end=538)
    w.usage(CODER, T, 19800, 552)
    # 10:00 Subagent 2 (Claude Code, Bello's tool host) checks its matrix; Smart Execution makes the command wait for
    # a free slot (the run's 16 commands are busy). The tool host writes "job queued" when it waits and "job slot"
    # when it gets one, both before the command's item records, which go through the controller's queue
    # (runtime/tools.py:187-200). Native Codex runs its own tools and writes no job records.
    w.at(600)
    a.client_event("job", {"state": "queued", "thread": SUB2, "turn": S2, "item": EDGE_CHECK})
    w.at(601.1)
    a.client_event("job", {"state": "slot", "thread": SUB2, "turn": S2, "item": EDGE_CHECK, "waited_ms": 1100})
    w.item(SUB2, S2, EDGE_CHECK, _command("node scripts/edge-matrix.js notes/edge-cases.md", "11 cases checked", exitCode=0),
           start=601.1, end=603)
    # 10:11 npm test, distilled
    w.at(612)
    w.note("item/started", {"threadId": CODER, "turnId": T, "item": {**_command("/bin/zsh -lc 'npm test'"), "id": "c-test1",
                                                                     "status": "inProgress"}},
           thread=CODER, turn=T, item="c-test1")
    w.message(SUB2, S2, "s2-final", SUB2_RESULT, 630)
    w.at(676)
    w.store.update_bello_config(lambda cfg: cfg)
    a.client_event("child.result", {"parent": CODER, "child": SUB2, "findings": [SUB2_RESULT]})
    a.client_event("child.close", {"parent": CODER, "child": SUB2})
    w.note("thread/closed", {"threadId": SUB2}, thread=SUB2)
    w.at(735)
    a.client_event("distill", {"engine": "host", "thread": CODER, "turn": T, "item": "c-test1", "outcome": "changed",
                               "in_bytes": 31240, "out_bytes": 4120})
    w.note("item/completed", {"threadId": CODER, "turnId": T, "item": {
        **_command("/bin/zsh -lc 'npm test'", "...\n" + FAILING), "id": "c-test1", "status": "failed",
        "exitCode": 1, "durationMs": 123000}}, thread=CODER, turn=T, item="c-test1")
    w.message(CODER, T, "m-2", "Two cases fail: a ragged row and an escaped pipe. Reading the distilled output.", 801)
    w.at(812)
    a.review("started", "triage", wake=233, seq=w.seq, model=RUNTIME_MODEL, triggers=["nonzero_exit"],
             summary="Runtime trigger (nonzero_exit): command completed: npm test exit=1", item="c-test1")
    w.at(821)
    a.review("finished", "triage", wake=233, decision="noop", reason_code="expected_test_iteration", status="decision",
             latency_ms=9000, packet_chars=42000, triggers=["nonzero_exit"])
    w.item(SUB1, S1, "s1-docs", _command('curl -sL -o /tmp/docs.html "https://renderer.example.com/docs/tables"', "status:200",
                                         exitCode=0), start=806, end=812)
    w.at(868)
    w.note("item/started", {"threadId": CODER, "turnId": T, "item": {**_command("/bin/zsh -lc 'npm test'"), "id": "c-test2",
                                                                     "status": "inProgress"}},
           thread=CODER, turn=T, item="c-test2")
    w.at(990)
    a.client_event("distill", {"engine": "host", "thread": CODER, "turn": T, "item": "c-test2", "outcome": "changed",
                               "in_bytes": 30880, "out_bytes": 3960})
    w.note("item/completed", {"threadId": CODER, "turnId": T, "item": {
        **_command("/bin/zsh -lc 'npm test'", FAILING), "id": "c-test2", "status": "failed",
        "exitCode": 1, "durationMs": 122000}}, thread=CODER, turn=T, item="c-test2")
    # 16:36 triage escalates; 16:48 runtime steps in
    w.at(996)
    a.review("started", "triage", wake=236, seq=w.seq, model=RUNTIME_MODEL,
             triggers=["repeated_same_failing_validation", "nonzero_exit"], item="c-test2",
             summary="Runtime trigger (repeated_same_failing_validation, nonzero_exit): command completed: npm test exit=1")
    w.at(1007)
    a.review("finished", "triage", wake=236, decision="escalate", reason_code="failed_validation", status="decision",
             latency_ms=11000, fallback=True, triggers=["repeated_same_failing_validation", "nonzero_exit"])
    w.at(1008)
    a.review("started", "runtime", wake=236, seq=w.seq, model=RUNTIME_MODEL, item="c-test2",
             triggers=["repeated_same_failing_validation", "nonzero_exit"],
             summary="Runtime trigger (repeated_same_failing_validation, nonzero_exit): command completed: npm test exit=1")
    a.bind("runtime", RUNTIME)
    w.at(1061)
    w.wake("runtime_monitor", 236, RUNTIME, {"decision": "intervene", "reason": RUNTIME_REASON, "message_to_coder": RUNTIME_MESSAGE},
           {"current_summary": "Runtime trigger (repeated_same_failing_validation, nonzero_exit): command completed: npm test exit=1",
            "triggering_item_id": "c-test2", "wake_sequence": 236})
    a.review("finished", "runtime", wake=236, decision="intervene", status="decision", latency_ms=53000,
             reason=RUNTIME_REASON, message=RUNTIME_MESSAGE)
    w.at(1063)
    a.mark("deliver", thread=CODER, text=RUNTIME_MESSAGE, chars=len(RUNTIME_MESSAGE), new_turn=False)
    w.message(CODER, T, "m-3", "Going back to the two failing cases instead of rerunning everything.", 1065)
    # 18:30 subagent 1 delivers; 19:15 native Codex compaction
    w.item(SUB1, S1, "s1-summary", _files("notes/renderer-survey.md"), start=1110, end=1117)
    w.usage(CODER, T, 41850, 1146)
    w.at(1155)
    w.note("item/started", {"threadId": CODER, "turnId": T, "item": {"id": "cc-1", "type": "contextCompaction"}}, thread=CODER, turn=T, item="cc-1")
    w.at(1166)
    w.note("item/completed", {"threadId": CODER, "turnId": T, "item": {"id": "cc-1", "type": "contextCompaction"}}, thread=CODER, turn=T, item="cc-1")
    w.usage(CODER, T, 11420, 1176)
    w.message(SUB1, S1, "s1-final", SUB1_RESULT, 1214)
    w.at(1268)
    a.client_event("child.result", {"parent": CODER, "child": SUB1, "findings": [SUB1_RESULT]})
    a.client_event("child.close", {"parent": CODER, "child": SUB1})
    w.note("thread/closed", {"threadId": SUB1}, thread=SUB1)
    w.message(CODER, T, "m-4", "The padding code was right; both failures came from wrong widths for wide characters in the tests.", 1311)
    w.item(CODER, T, "c-w4", _files("test/format.test.js", kind="update"), start=1320, end=1329)
    w.item(CODER, T, "c-test3", _command("/bin/zsh -lc 'node test/format.test.js'", "# tests 9\n# pass 9\n# fail 0\n", exitCode=0),
           start=1345, end=1374)
    a.client_event("distill", {"engine": "host", "thread": CODER, "turn": T, "item": "c-test3", "outcome": "changed",
                               "in_bytes": 9120, "out_bytes": 2280})
    # 24:26 ready; completion review accepts attempt 1
    ready_seq = w.message(CODER, T, "m-ready", "All formatter tests pass and the CLI is wired up. BELLO_READY_FOR_REVIEW", 1466)
    a.mark("ready", seq=ready_seq, item="m-ready")
    w.at(1468)
    w.note("turn/completed", {"threadId": CODER, "turnId": T, "turn": {"id": T, "status": "completed"}}, thread=CODER, turn=T)
    w.at(1469)
    a.review("started", "completion", wake=512, seq=w.seq, model=REVIEW_MODEL, attempt=1, summary=READY_SUMMARY)
    a.bind("completion_review", COMPLETION)
    w.at(1470)
    w.thread(COMPLETION, model=REVIEW_MODEL, effort="high", role="completion_review", engine="claude-code")
    w.item(COMPLETION, "turn-cr", "cr-test", {"type": "commandExecution", "command": "node --test test/format.test.js",
                                               "cwd": "/review", "exitCode": 0, "aggregatedOutput": "ℹ pass 12\nℹ fail 0"}, start=1478, end=1490)
    w.at(1494)
    w.wake("completion_review", 512, COMPLETION, {"decision": "accept", "reason": ACCEPT_REASON,
                                                  "behavior_surface": [{"category": "Pads columns by display width", "status": "verified"},
                                                                       {"category": "Escapes pipes inside cells", "status": "verified"}]},
           {"current_summary": READY_SUMMARY, "completion_attempt_count": 0, "last_readiness_marker_sequence": ready_seq})
    a.review("finished", "completion", wake=512, decision="accept", attempt=1, status="decision", latency_ms=25000, reason=ACCEPT_REASON)
    w.log({"type": "completion_review_anchor", "decision": "accept", "wake_sequence": 512, "generation": 0, "reason": ACCEPT_REASON,
           "packet_mode": "full", "changed_files": ["bin/tablefmt.js", "src/align.js", "src/escape.js", "src/format.js", "test/format.test.js"],
           "validation_ids": ["validation-1", "validation-2"]})
    # 24:55 adversary
    w.at(1495)
    a.review("started", "adversary", run=1, max_runs=1, wake=512, model=CODER_MODEL)
    a.bind("adversary", ADVERSARY)
    w.at(1496)
    w.thread(ADVERSARY, model=CODER_MODEL, effort="high", role="adversary")
    w.item(ADVERSARY, "turn-adv", "adv-probe", {"type": "commandExecution", "command": "node probes/header-only.js", "cwd": "/adv",
                                                "exitCode": 1, "aggregatedOutput": "FAIL: header-only input prints no separator row"},
           start=1580, end=1597)
    w.at(1671)
    w.log({"type": "adversary_report", "generation": 0, "completion_wake_sequence": 512, "candidate_finding": True,
           "thread_id": ADVERSARY, "turn_id": "turn-adv", "adversary_run_count": 1, "max_adversary_runs": 1, "report_chars": 1980})
    a.review("finished", "adversary", run=1, max_runs=1, wake=512, thread=ADVERSARY, findings=True, report_chars=1980,
             status="decision", latency_ms=176000)
    w.event("adversary/report_ready", source=AppEventSource.SUPERVISOR, decision="normalize",
            reason="pre-complete adversarial report is ready for normalization")
    # The findings checker (Bello's adversary report controller): its own thread, which Bello starts with the
    # completion_review runtime role, and two reads before its decision (completion.py, supervisor_agent.py).
    a.review("started", "adv_report", wake=512, model=REVIEW_MODEL)
    a.bind("adv_report_controller", NORMALIZER)
    w.at(1672)
    w.thread(NORMALIZER, model=REVIEW_MODEL, effort="high", role="completion_review", engine="claude-code")  # the completion effort
    w.item(NORMALIZER, "turn-check", "tool-read-task", {"type": "fileRead", "tool": "read_file", "paths": [f"{CHECK_DIR}/TASK.md"]},
           start=1675, end=1675.2)
    w.item(NORMALIZER, "turn-check", "tool-read-report", {"type": "fileRead", "tool": "read_file",
                                                          "paths": [f"{CHECK_DIR}/raw_adversary_report.md"]}, start=1675, end=1675.3)
    w.at(1686)
    decision = {"forward_to_coder": True, "reason": REPORT_REASON, "report_to_coder": REPORT}
    w.wake("adv_report_controller", 512, NORMALIZER, decision, {"task_path": f"{CHECK_DIR}/TASK.md", "latest_event_sequence": w.seq})
    a.review("finished", "adv_report", wake=512, forward=True, reason=REPORT_REASON, message=REPORT, status="decision", latency_ms=15000)
    w.log({"type": "adv_report_controller_decision", "generation": 0, "completion_wake_sequence": 512, "forward_to_coder": True,
           "reason": REPORT_REASON, "report_to_coder": REPORT})
    w.event("adversary/report_normalized", source=AppEventSource.SUPERVISOR, decision="return", reason=REPORT_REASON)
    w.at(1687)
    a.mark("deliver", thread=CODER, text=REPORT_DELIVERED, chars=len(REPORT_DELIVERED), new_turn=False)
    T2 = "turn-coder-2"
    w.note("turn/started", {"threadId": CODER, "turnId": T2, "turn": {"id": T2}}, thread=CODER, turn=T2)
    w.usage(CODER, T2, 13900, 1699)
    # 31:08 fixes, triage, final tests, ready again
    w.item(CODER, T2, "c-fix", _files("src/format.js", "bin/tablefmt.js", kind="update"), start=1868, end=1877)
    w.at(1914)
    a.review("started", "triage", wake=640, seq=w.seq, model=RUNTIME_MODEL, triggers=["large_diff", "suspicious_file_touched"],
             item="c-fix", summary="Runtime trigger (large_diff, suspicious_file_touched): file change completed: 2 changes")
    w.at(1922)
    a.review("finished", "triage", wake=640, decision="noop", reason_code="expected_test_iteration", status="decision",
             latency_ms=8000, packet_chars=42000, triggers=["large_diff", "suspicious_file_touched"])
    w.item(CODER, T2, "c-test4", _command("/bin/zsh -lc 'node test/run-tests.js'", "# tests 15\n# pass 15\n# fail 0\n", exitCode=0),
           start=1969, end=2026)
    a.client_event("distill", {"engine": "host", "thread": CODER, "turn": T2, "item": "c-test4", "outcome": "changed",
                               "in_bytes": 26400, "out_bytes": 3880})
    ready2 = w.message(CODER, T2, "m-ready2", "Both findings are fixed and 15 of 15 tests pass. BELLO_READY_FOR_REVIEW", 2085)
    a.mark("ready", seq=ready2, item="m-ready2")
    w.at(2087)
    w.note("turn/completed", {"threadId": CODER, "turnId": T2, "turn": {"id": T2, "status": "completed"}}, thread=CODER, turn=T2)
    a.review("started", "completion", wake=731, seq=w.seq, model=REVIEW_MODEL, attempt=2, summary=READY_SUMMARY)
    a.bind("completion_review", COMPLETION2)
    w.at(2098)
    w.wake("completion_review", 731, COMPLETION2, {"decision": "accept", "reason": ACCEPT2_REASON},
           {"current_summary": READY_SUMMARY, "completion_attempt_count": 1, "last_readiness_marker_sequence": ready2})
    a.review("finished", "completion", wake=731, decision="accept", attempt=2, status="decision", latency_ms=11000,
             reason=ACCEPT2_REASON)
    w.event("completion/accept", source=AppEventSource.SUPERVISOR, decision="accept", reason=ACCEPT2_REASON)
    w.at(2102)
    w.log({"type": "coder_snapshot_patch_applied", "applied": True, "patch_bytes": 38912,
           "changed_paths": ["bin/tablefmt.js", "src/align.js", "src/escape.js", "src/format.js", "test/format.test.js",
                             "test/run-tests.js", "notes/renderer-survey.md", "notes/edge-cases.md"], "ignored_paths": []})
    w.config(status="complete")
    return project


if __name__ == "__main__":
    out = write_run(Path(sys.argv[1]))
    print(out)
