"""A scripted old-format run with a Codex coder, Claude Code subagents and runtime approvals.

Bello 0.8.1 and earlier kept no activity log: ``events.jsonl`` names items by
id only, and the run map joins their content from the runtime trace (coder
commands and file changes), the command approval requests, the command-session
registry (subagent commands), the Claude Code transcript (subagent messages)
and the wake records. This story drives every one of those joins with a small,
invented task: ``tally``, a word-frequency command-line tool.

What happens, in order: the runtime self-test, a Codex coder that spawns two
Claude Code subagents, subagent and coder commands approved by the runtime,
cheap triage (no wake and escalate), a runtime intervention and a runtime
restart decision, a first accepted completion review, an adversary report and
its normalizer, fixes, a long runtime check that ends with no action, a second
accepted review with the adversary limit reached, cleanup errors and the
applied patch. Every id, text and number is made up.

    python -m tests.support.legacy_codex OUT_DIR
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from typing import Any

from supervisor.schemas import AppEventSource, BelloConfig
from supervisor.schemas.models import (
    AdvReportControllerDecision,
    ApprovalWakeContext,
    CompletionReviewDecision,
    FinalReport,
    HealthState,
)
from tests.support.legacy_run import LegacyWriter, fake_id

START = 1790311500.0
SEED = "legacy-codex-tally"

CODER_MODEL = "openai-codex/gpt-5.5-codex"
RUNTIME_MODEL = "openai-codex/gpt-5.5-mini"
COMPLETION_MODEL = "claude-code/claude-opus-5"
ADVERSARY_MODEL = "openai-codex/gpt-5.5-codex-max"
SUB_MODEL = "claude-haiku-5"  # Claude Code threads keep the bare model id

CWD = "/work/tally"
TASK = """# tally: count words from the command line

Write `tally`, a small Python command-line tool that counts word frequencies in
text files.

- `tally FILE...` prints the most common words, one `word count` pair per line.
- `--top N` limits the output (default 10); `--min-length N` drops short words.
- `--stopwords FILE` skips the words listed in FILE; `--format json|csv|table`.
- Reading from standard input with `-` works the same as reading a file.
- Words are case-folded; apostrophes inside a word are kept.

Add tests with pytest and keep them passing.
"""

# Ready-marker readiness is read from the coder's own message, which Codex runs do not record.
ACCEPT_1 = ("Counting, case folding and the --top/--min-length options behave as the task asks; the pytest suite "
            "and a run over the sample poem both pass.")
ACCEPT_2 = "The two reported problems are fixed and covered by new tests; nothing else changed since the first review."
NORMALIZER_REASON = ("Both reported problems reproduce in the snapshot workspace: 2 findings kept, nothing dropped, "
                     "no open questions for the coder.")
REPORT_TO_CODER = ("## Findings requiring correction\n\n"
                   "1. `tally -` waits forever when standard input is a terminal instead of printing usage.\n"
                   "2. `--format csv` does not quote words that contain a comma, so the output has three columns.\n")


def _hex(*parts: Any, n: int = 24) -> str:
    return hashlib.sha256("/".join(map(str, (SEED,) + parts)).encode()).hexdigest()[:n]


def tid(name: str) -> str:
    return fake_id(SEED, "thread", name)


def call(name: str) -> str:
    """A Codex item id."""

    return "call_" + _hex("call", name)


def toolu(name: str) -> str:
    """A Claude Code tool-call id (also the command session's call id)."""

    return "toolu_" + _hex("toolu", name, n=22)


def msg(name: str) -> str:
    return "msg_" + _hex("msg", name, n=22)


CODER = tid("coder")
SUB_DOCS = tid("sub-docs")       # reads reference pages for the CSV and argparse rules
SUB_TESTS = tid("sub-tests")     # turns the task into a test matrix
SELF_TEST = tid("runtime-self-test")
TRIAGE_SELF_TEST = tid("triage-self-test")
COMPLETION_1 = tid("completion-1")
COMPLETION_2 = tid("completion-2")
ADVERSARY = tid("adversary")
NORMALIZER = tid("normalizer")


class CodexStory(LegacyWriter):
    """LegacyWriter plus the record shapes of a Codex coder run (approvals, reviewer threads)."""

    def __init__(self, root: Path) -> None:
        config = BelloConfig(
            project_root=CWD, task_path="TASK.md", coder_thread_id=CODER, status="running",
            runtime_name="bello-codex/pi/claude-code", runtime_protocol_version=1,
            coder_mod=CODER_MODEL, coder_model=CODER_MODEL, coder_intelligence="high",
            super_mod=RUNTIME_MODEL, runtime_mod=RUNTIME_MODEL, supervisor_model=RUNTIME_MODEL, runtime_model=RUNTIME_MODEL,
            super_intelligence="medium", supervisor_intelligence="medium", runtime_intelligence="medium",
            completion_mod=COMPLETION_MODEL, completion_model=COMPLETION_MODEL, completion_intelligence="high",
            adversary_mod=ADVERSARY_MODEL, adversary_model=ADVERSARY_MODEL, adversary_intelligence="high",
            revision_coder_mod=CODER_MODEL, revision_coder_intelligence="high",
            adversary=True, max_adversary_runs=1, cheap_runtime=True, completion_review_enabled=True,
            log_distiller={"enabled": True, "model_path": None},
            multi_agent={"enabled": True, "max_concurrent": 2,
                         "default": {"model": "claude-code/" + SUB_MODEL, "intelligence": "low"},
                         "allowed": {"claude-code/" + SUB_MODEL: ["low", "medium"]}},
        )
        super().__init__(root, config, start=START, task=TASK, sample_layout=True)
        self.pending: list[str] = []

    # -- small record helpers ------------------------------------------------------------------
    def ev(self, t: float, event_type: str, thread: str | None = None, turn: str | None = None, item: str | None = None,
           **kw: Any) -> int:
        self.at(t)
        return self.event(event_type, thread=thread, turn=turn, item=item, **kw)

    def unrecorded(self, thread: str, turn: str, name: str, t: float, dur: float = 0.4) -> int:
        """A Codex item (message, reasoning) that old runs record by id only."""

        return self.item(thread, turn, call(name), start=t, end=t + dur)

    def remember(self, thread: str, *, engine: str, model: str, effort: str, role: str | None, parent: str | None = None,
                closed: bool = True, ephemeral: bool = False) -> None:
        self.journal_thread(thread, engine=engine, qualifiedModel=model, model=model.split("/", 1)[1], effort=effort,
                            belloRole=role, parentThreadId=parent, closed=closed, ephemeral=ephemeral,
                            lastTurnStatus="completed", cwd=CWD, sandbox="workspace-write", approvalPolicy="on-request")

    def reviewer_thread(self, thread: str, t: float, *, items: int = 1, role: str | None = "runtime",
                        model: str = RUNTIME_MODEL, effort: str = "medium", full: bool = False) -> None:
        """A short-lived supervision thread: its own items are not part of the coder's map.

        *full* also writes the turn and archive lines; most reviewer threads here keep only the essentials.
        """

        turn = fake_id(SEED, "turn", thread)
        self.remember(thread, engine="codex", model=model, effort=effort, role=role)
        self.ev(t, "thread/started", thread)
        if full:
            self.ev(t + 0.1, "turn/started", thread, turn)
        for index in range(items):
            self.unrecorded(thread, turn, f"{thread}-{index}", t + 0.2 + index * 0.3, 0.2)
        if full:
            self.ev(t + 0.3 + items * 0.3, "turn/completed", thread, turn)
            self.ev(t + 0.4 + items * 0.3, "thread/archived", thread)
        self.ev(t + 0.5 + items * 0.3, "thread/closed", thread)

    def approval_wake(self, t: float, command: str, *, reason: str, reviewer: str, request: int,
                      cwd: str = CWD) -> None:
        """The runtime's review of one command approval (packet.approval_context names the command only)."""

        self.at(t)
        wake = self.seq + 1
        context = ApprovalWakeContext(request_type="command", server_request_id=request,
                                      method="item/commandExecution/requestApproval", command=command, cwd=cwd,
                                      available_decisions=["accept", "acceptForSession", "decline", "cancel"],
                                      reason="command is not in deterministic allow list")
        self.wake("runtime_monitor", wake, reviewer,
                  {"decision": "approve", "approval_decision": "accept", "reason": reason},
                  {"current_summary": "Approval request needs judgment: command is not in deterministic allow list",
                   "approval_context": context.model_dump(mode="json"), "coder_thread_id": CODER,
                   "triggering_server_request_id": request, "latest_event_sequence": self.seq},
                  turn=fake_id(SEED, "turn", reviewer))

    def sub_command(self, thread: str, turn: str, name: str, command: str, *, t: float, dur: float, output: str,
                    reason: str, request: int, review_after: float = 6.0, reviewer_items: int = 0) -> str:
        """A subagent command that needed the runtime's approval; its result lives in sessions.json."""

        item = toolu(name)
        self.ev(t, "item/started", thread, turn, item)
        self.at(t + 0.1)
        self.approval(thread, turn, item, command)
        reviewer = tid("reviewer-" + name)
        self.approval_wake(t + review_after, command, reason=reason, reviewer=reviewer, request=request)
        if reviewer_items:
            self.reviewer_thread(reviewer, t + review_after + 0.2, items=reviewer_items)
        self.ev(t + review_after + 1.4, "serverRequest/resolved")
        end = t + review_after + 1.5 + dur
        self.ev(end, "item/completed", thread, turn, item)
        self.session(thread, turn, item, started=t + review_after + 1.5, finished=end, output=output)
        return item

    def coder_approved(self, turn: str, name: str, command: str, *, t: float, dur: float, reason: str, request: int,
                       review_after: float = 7.0, **trace: Any) -> tuple[str, int]:
        """A coder command that needed approval: the request, the runtime's review, then the trace row."""

        item = call(name)
        self.ev(t, "item/started", CODER, turn, item)
        self.at(t + 0.1)
        self.approval(CODER, turn, item, command)
        reviewer = tid("reviewer-" + name)
        self.approval_wake(t + review_after, command, reason=reason, reviewer=reviewer, request=request)
        self.reviewer_thread(reviewer, t + review_after + 0.2)
        self.ev(t + review_after + 1.2, "serverRequest/resolved", CODER)
        self.at(t + review_after + 1.3 + dur)
        seq = self.event("item/completed", thread=CODER, turn=turn, item=item)
        exit_code = trace.pop("exit_code", 0)
        self.trace(seq, action_kind="commandExecution", command=command, cwd=CWD, exit_code=exit_code,
                   status="completed" if exit_code == 0 else "failed", **trace)
        return item, seq

    def tool(self, turn: str, name: str, kind: str, *, t: float, dur: float = 0.5, status: str = "completed") -> int:
        """A Codex tool call the trace knows only by its kind (no tool name)."""

        seq = self.item(CODER, turn, call(name), start=t, end=t + dur)
        self.trace(seq, action_kind=kind, status=status)
        return seq

    def cmd(self, turn: str, name: str, command: str, *, t: float, dur: float = 0.4, exit_code: int = 0,
            **trace: Any) -> int:
        return self.command(CODER, turn, call(name), command, start=t, end=t + dur, exit_code=exit_code, cwd=CWD, **trace)

    def edit(self, turn: str, name: str, changed: list[str], *, t: float, dur: float = 1.0, additions: int,
             deletions: int = 0, **trace: Any) -> int:
        return self.file_change(CODER, turn, call(name), changed, start=t, end=t + dur, additions=additions,
                                deletions=deletions, **trace)

    def triage(self, t: float, wake: int, decision: str, reason_code: str, triggers: list[str], summary: str,
               latency: float) -> None:
        self.at(t)
        self.log({"type": "cheap_runtime_review", "wake_sequence": wake, "generation": 0,
                  "current_summary": f"Runtime trigger ({', '.join(triggers)}): {summary}"[:160],
                  "trigger_reasons": triggers, "decision": decision, "reason_code": reason_code, "outcome": decision,
                  "latency_seconds": latency, "model": RUNTIME_MODEL, "full_supervisor_fallback": decision == "escalate"})

    def cleanup(self, t: float, thread: str, *, unsubscribe: bool = False) -> None:
        self.at(t)
        row = {"type": "supervisor_cleanup_error", "thread_id": thread, "turn_id": fake_id(SEED, "turn", thread),
               "archive_error": "thread/archive: request cancelled while the reviewer was shutting down"}
        if unsubscribe:
            row["unsubscribe_error"] = "thread/unsubscribe: connection reset by app-server"
        self.log(row)


WORKSPACE_DIFF_1 = ["pyproject.toml", "src/tally/__init__.py", "src/tally/__main__.py", "src/tally/cli.py",
                    "src/tally/counter.py"]
WORKSPACE_DIFF_2 = WORKSPACE_DIFF_1 + ["tests/test_counter.py", "tests/test_cli.py"]
WORKSPACE_DIFF_3 = WORKSPACE_DIFF_2 + ["src/tally/formats.py", "tests/test_formats.py"]


def write_run(root: Path) -> Path:  # noqa: PLR0915 - one scripted story
    w = CodexStory(root)
    T1, T2 = fake_id(SEED, "turn", "coder-1"), fake_id(SEED, "turn", "coder-2")
    SA, SB = fake_id(SEED, "turn", "sub-docs"), fake_id(SEED, "turn", "sub-tests")

    # 00:00 the coder workspace snapshot, the runtime self-test, the triage self-test
    w.at(0)
    w.log({"type": "coder_workspace_snapshot_created", "snapshot_root": "/work/.bello-snapshots/tally-0",
           "original_root": CWD, "rewritten_symlinks": [], "excluded_external_symlinks": []})
    w.ev(4, "configWarning")
    w.reviewer_thread(SELF_TEST, 5.0, full=True)
    w.at(9.5)
    w.wake("runtime_monitor", 1, SELF_TEST, {"decision": "noop", "reason": "Self-test packet; nothing to review."},
           {"current_summary": "Startup structured-output self-test. Return decision noop.", "coder_thread_id": None})
    w.reviewer_thread(TRIAGE_SELF_TEST, 10.0, items=1, role=None)

    # 00:12 the coder starts and looks around
    w.remember(CODER, engine="codex", model=CODER_MODEL, effort="high", role="coder", closed=False)
    w.ev(12, "thread/started", CODER)
    w.ev(12.4, "turn/started", CODER, T1)
    w.unrecorded(CODER, T1, "c-plan", 14)
    w.cmd(T1, "c-task", "/bin/zsh -lc \"sed -n '1,40p' TASK.md\"", t=20)
    w.cmd(T1, "c-ls", "/bin/zsh -lc 'ls -la'", t=20.6)
    w.cmd(T1, "c-git", "/bin/zsh -lc 'git status --porcelain'", t=21.2)

    # 01:10 two Claude Code subagents: reference reading and a test matrix
    for child, turn, name, t in ((SUB_DOCS, SA, "spawn-docs", 70.0), (SUB_TESTS, SB, "spawn-tests", 71.2)):
        w.remember(child, engine="claude-code", model="claude-code/" + SUB_MODEL, effort="low", role="coder", parent=CODER)
        w.ev(t, "item/started", CODER, T1, call(name))
        w.ev(t + 0.1, "thread/started", child, payload={"parent_thread_id": CODER, "status": "idle", "nickname": None,
                                                        "role": None})
        w.ev(t + 0.2, "turn/started", child, turn)
        w.at(t + 0.3)
        seq = w.event("item/completed", thread=CODER, turn=T1, item=call(name))
        w.trace(seq, action_kind="dynamicToolCall", status="completed")

    # 01:20 subagent commands go through the runtime one by one
    w.sub_command(SUB_DOCS, SA, "d-fetch-1",
                  "curl -sL --create-dirs -o /tmp/tally-ref/argparse.html https://docs.python.org/3/library/argparse.html",
                  t=80, dur=1.6, output="", request=3, reason="Read-only fetch of public documentation into /tmp.",
                  reviewer_items=1)
    for index, t in enumerate((104.0, 110.5, 117.0)):
        w.tool(T1, f"c-web-{index}", "webSearch", t=t, dur=1.2)
    w.session(SUB_TESTS, SB, toolu("t-ls"), started=120, finished=120.3, output="TASK.md\n")
    w.ev(120.0, "item/started", SUB_TESTS, SB, toolu("t-ls"))
    w.ev(120.3, "item/completed", SUB_TESTS, SB, toolu("t-ls"))
    w.ev(150, "item/completed", SUB_TESTS, SB, msg("t-m1"))
    w.ev(160, "item/completed", SUB_DOCS, SA, msg("d-m1"))
    w.sub_command(SUB_DOCS, SA, "d-wc-1", "wc -c /tmp/tally-ref/argparse.html", t=166, dur=0.2,
                  output="  412907 /tmp/tally-ref/argparse.html\n", request=4,
                  reason="Counts bytes of a file the subagent just downloaded.")
    w.sub_command(SUB_DOCS, SA, "d-fetch-2", "curl -sL -o /tmp/tally-ref/rfc4180.txt https://www.rfc-editor.org/rfc/rfc4180.txt",
                  t=190, dur=1.1, output="", request=5, reason="Fetches the CSV RFC as plain text; no workspace writes.",
                  reviewer_items=2)
    w.cleanup(200.5, tid("reviewer-d-fetch-2"))

    # 03:30 the coder writes the package; triage lets the change pass
    seq = w.edit(T1, "c-w1", WORKSPACE_DIFF_1, t=210, additions=164, should_wake_runtime_supervisor=True,
                 trigger_reasons=["suspicious_file_touched"], skipped_noop=False)
    w.triage(226, seq + 1, "noop", "benign_diff", ["suspicious_file_touched"], "file change completed: 5 changes", 14.2)
    w.cmd(T1, "c-diff", "/bin/zsh -lc 'git diff --stat'", t=232)
    w.cmd(T1, "c-pytest-1", "/bin/zsh -lc 'python3 -m pytest -q'", t=233, dur=2.1, exit_code=1,
          validation_id="validation-1", validation_type="behavioral", trusted_validation_outcome="failed")
    w.cmd(T1, "c-compile-1", "/bin/zsh -lc 'python3 -m py_compile src/tally/cli.py'", t=236, exit_code=1,
          validation_id="validation-2", validation_type="static", trusted_validation_outcome="failed")
    w.sub_command(SUB_DOCS, SA, "d-grep", 'grep -c "\\"quoted\\"" /tmp/tally-ref/rfc4180.txt', t=244, dur=0.1,
                  output="3\n", request=6, reason="Searches a downloaded text file; read-only.")
    w.ev(258, "item/completed", SUB_DOCS, SA, msg("d-m2"))
    seq = w.edit(T1, "c-w2", WORKSPACE_DIFF_2, t=262, additions=88, should_wake_runtime_supervisor=True,
                 trigger_reasons=["suspicious_file_touched"], skipped_noop=False)
    w.coder_approved(T1, "c-install", "/bin/zsh -lc 'python3 -m pip install -e .'", t=264, dur=6.5,
                     reason="Editable install of the workspace package; needed to run the entry point.", request=7)
    w.triage(285, seq + 1, "noop", "expected_test_iteration", ["suspicious_file_touched"], "file change completed: 2 changes", 9.8)

    # 04:50 a failing suite twice, an intervention, then a restart decision
    w.tool(T1, "c-mcp", "mcpToolCall", t=290, status="failed")
    w.cmd(T1, "c-pytest-2", "/bin/zsh -lc 'python3 -m pytest -q'", t=291, dur=1.8, exit_code=1,
          validation_id="validation-4", validation_type="behavioral", trusted_validation_outcome="failed",
          should_wake_runtime_supervisor=True, trigger_reasons=["nonzero_exit"], skipped_noop=False)
    w.cmd(T1, "c-pytest-3", "/bin/zsh -lc 'python3 -m pytest -q'", t=294, dur=1.7, exit_code=1,
          validation_id="validation-5", validation_type="behavioral", trusted_validation_outcome="failed",
          should_wake_runtime_supervisor=True, trigger_reasons=["repeated_same_failing_validation", "nonzero_exit"],
          skipped_noop=False)
    w.sub_command(SUB_DOCS, SA, "d-loop", 'for f in /tmp/tally-ref/*; do printf "%s " "$f"; wc -l < "$f"; done', t=300,
                  dur=0.2, output="/tmp/tally-ref/argparse.html 2210\n/tmp/tally-ref/rfc4180.txt 451\n", request=8,
                  reason="Line counts over the subagent's own downloads.")
    intervene_wake = w.seq + 1
    message = ("Stop rerunning the whole suite. Read the first failing assertion in tests/test_counter.py and the "
               "tokenizer in counter.py, fix that, then run only that test file.")
    w.at(318)
    runtime_1 = tid("runtime-intervene")
    w.wake("runtime_monitor", intervene_wake, runtime_1,
           {"decision": "intervene", "reason": "The same pytest failure came back twice without a code change in between.",
            "message_to_coder": message},
           {"current_summary": "Runtime trigger (repeated_same_failing_validation, nonzero_exit): command completed: "
                               "/bin/zsh -lc 'python3 -m pytest -q' exit=1",
            "triggering_item_id": call("c-pytest-3"), "coder_thread_id": CODER, "latest_event_sequence": w.seq},
           turn=fake_id(SEED, "turn", runtime_1))
    w.remember(runtime_1, engine="codex", model=RUNTIME_MODEL, effort="medium", role="runtime")
    w.ev(318.4, "item/completed", runtime_1, fake_id(SEED, "turn", runtime_1), call("r1-final"))
    w.ev(318.6, "thread/closed", runtime_1)
    w.cmd(T1, "c-demo-1", "/bin/zsh -lc 'python3 -m tally --top 3 samples/poem.txt'", t=322, exit_code=2,
          validation_id="validation-6", validation_type="behavior_demo", trusted_validation_outcome="failed")
    w.sub_command(SUB_DOCS, SA, "d-dialects", "python3 -c \"import csv; print(csv.list_dialects())\"", t=324, dur=0.1,
                  output="['excel', 'excel-tab', 'unix']\n", request=9, reason="A one-line standard-library query.")
    escalate_wake = w.seq + 1
    w.triage(336, escalate_wake, "escalate", "failed_validation", ["repeated_same_failing_validation", "nonzero_exit"],
             "command completed: /bin/zsh -lc 'python3 -m tally --top 3 samples/poem.txt' exit=2", 6.1)
    restart_thread = tid("runtime-restart")
    w.reviewer_thread(restart_thread, 337, items=1)
    w.at(352)
    w.wake("runtime_monitor", escalate_wake, restart_thread,
           {"decision": "restart", "reason": "The coder keeps editing tests and code together; a clean start with the "
                                             "failing case written down is cheaper.",
            "handoff": {"objective": "Make `tally` count words as the task describes.",
                        "restart_reason": "Repeated failing runs while tests and code changed together.",
                        "bad_pattern": "Rewriting the tokenizer and its tests in the same step.",
                        "known_evidence": "tests/test_counter.py::test_apostrophes fails; py_compile passes.",
                        "next_step": "Fix the tokenizer against the existing test only.",
                        "recovery_signal": "tests/test_counter.py passes on its own."}},
           {"current_summary": "Runtime trigger (repeated_same_failing_validation, nonzero_exit): command completed: "
                               "/bin/zsh -lc 'python3 -m tally --top 3 samples/poem.txt' exit=2",
            "triggering_item_id": call("c-demo-1"), "coder_thread_id": CODER, "latest_event_sequence": w.seq},
           turn=fake_id(SEED, "turn", restart_thread))
    w.cleanup(353, restart_thread, unsubscribe=True)
    w.cmd(T1, "c-pytest-4", "/bin/zsh -lc 'python3 -m pytest -q tests/test_counter.py'", t=372, dur=1.2,
          validation_id="validation-7", validation_type="behavioral", trusted_validation_outcome="passed")
    w.coder_approved(T1, "c-demo-2", "/bin/zsh -lc 'python3 -m tally --top 5 /usr/share/dict/words'", t=380, dur=0.9,
                     reason="Reads a system word list outside the workspace; read-only.", request=10,
                     validation_id="validation-8", validation_type="behavior_demo", trusted_validation_outcome="passed")
    w.sub_command(SUB_DOCS, SA, "d-read",
                  "cat /tmp/tally-ref/rfc4180.txt | sed -n '60,90p'; wc -l /tmp/tally-ref/rfc4180.txt", t=392, dur=0.1,
                  output="   2.  A final record may end without a line break.\n", request=11,
                  reason="Reads part of a downloaded RFC.")
    w.ev(404, "item/completed", SUB_DOCS, SA, msg("d-m3"))
    w.edit(T1, "c-w3", WORKSPACE_DIFF_3, t=410, additions=61, deletions=7)
    w.cmd(T1, "c-pytest-5", "/bin/zsh -lc 'python3 -m pytest -q'", t=414, dur=2.0,
          validation_id="validation-9", validation_type="behavioral", trusted_validation_outcome="passed")
    w.tool(T1, "c-tool-1", "dynamicToolCall", t=420)
    w.ev(431, "item/completed", SUB_DOCS, SA, msg("d-final"))
    w.ev(432, "turn/completed", SUB_DOCS, SA)
    w.ev(434, "turn/completed", SUB_TESTS, SB)
    w.ev(440, "thread/closed", SUB_DOCS)
    w.ev(440.2, "thread/closed", SUB_TESTS)
    w.cmd(T1, "c-which", "/bin/zsh -lc 'command -v tally'", t=446, validation_id="validation-10",
          validation_type="behavioral", trusted_validation_outcome="passed")
    w.cmd(T1, "c-final-compile", "/bin/zsh -lc 'python3 -m py_compile src/tally/cli.py src/tally/formats.py'", t=453,
          validation_id="validation-11", validation_type="static", trusted_validation_outcome="passed")
    ready_1 = w.unrecorded(CODER, T1, "c-ready-1", 470)
    w.ev(471, "turn/completed", CODER, T1)

    # 07:52 completion review 1 (Claude Code) accepts; the adversary attacks the build
    w.remember(COMPLETION_1, engine="claude-code", model=COMPLETION_MODEL, effort="high", role="completion_review",
              ephemeral=True)
    w.ev(474, "thread/started", COMPLETION_1)
    w.ev(474.1, "turn/started", COMPLETION_1, fake_id(SEED, "turn", COMPLETION_1))
    w.ev(490, "item/completed", COMPLETION_1, fake_id(SEED, "turn", COMPLETION_1), msg("cr1-m1"))
    w.at(531)
    completion_wake = w.seq + 1
    decision_1 = CompletionReviewDecision(
        decision="accept", reason=ACCEPT_1, message_to_coder=None, persistent_decision=None, progress_update=None,
        clear_handoff=False, display_message=None, handoff=None, wake_sequence=completion_wake, generation=0,
        files_reviewed=[{"path": "src/tally/counter.py", "reason": "tokenizer and counting", "kind": "source", "inspected": True},
                        {"path": "src/tally/cli.py", "reason": "options and output", "kind": "source", "inspected": True},
                        {"path": "tests/test_counter.py", "reason": "case folding and apostrophes", "kind": "test",
                         "inspected": True}],
        behavior_surface=[{"category": "Counts and orders words"}, {"category": "--top and --min-length"},
                          {"category": "Reading from standard input", "note": "covered by one test"}],
    ).model_dump(mode="json")
    w.wake("completion_review", completion_wake, COMPLETION_1, decision_1,
           {"current_summary": "Coder provided exact readiness marker; running configured final reviews.",
            "completion_attempt_count": 0, "last_readiness_marker_sequence": ready_1, "coder_thread_id": CODER},
           turn=fake_id(SEED, "turn", COMPLETION_1))
    w.log({"type": "completion_review_anchor", "decision": "accept", "wake_sequence": completion_wake, "generation": 0,
           "reason": ACCEPT_1, "packet_mode": "full", "packet_since_sequence": None,
           "validation_ids": ["validation-9", "validation-10", "validation-11"], "changed_files": WORKSPACE_DIFF_3})
    w.ev(531.5, "item/completed", COMPLETION_1, fake_id(SEED, "turn", COMPLETION_1), msg("cr1-m2"))
    w.ev(532, "thread/closed", COMPLETION_1)
    w.remember(ADVERSARY, engine="codex", model=ADVERSARY_MODEL, effort="high", role="adversary")
    w.ev(535, "thread/started", ADVERSARY)
    adv_turn = fake_id(SEED, "turn", ADVERSARY)
    w.ev(535.2, "turn/started", ADVERSARY, adv_turn)
    w.unrecorded(ADVERSARY, adv_turn, "adv-probe", 600.0, 2.0)
    w.ev(700, "turn/completed", ADVERSARY, adv_turn)
    w.ev(700.5, "adversary/report_ready", source=AppEventSource.SUPERVISOR, decision="normalize",
         reason="pre-complete adversarial report is ready for normalization")
    w.log({"type": "adversary_report", "generation": 0, "completion_wake_sequence": completion_wake, "candidate_finding": True,
           "thread_id": ADVERSARY, "turn_id": adv_turn, "adversary_run_count": 1, "max_adversary_runs": 1,
           "report_chars": 1873, "report_sha256": _hex("report", n=64), "latest_relevant_change_sequence": ready_1 - 8,
           "validation_sequence": ready_1 - 3, "workspace_state_id": "ws-" + _hex("ws", n=16)})
    w.ev(701, "thread/closed", ADVERSARY)
    w.remember(NORMALIZER, engine="claude-code", model=COMPLETION_MODEL, effort="high", role="completion_review",
              ephemeral=True)
    w.ev(702, "thread/started", NORMALIZER)
    w.ev(718, "item/completed", NORMALIZER, fake_id(SEED, "turn", NORMALIZER), msg("norm-m1"))
    w.at(719)
    normalized = AdvReportControllerDecision(forward_to_coder=True, reason=NORMALIZER_REASON,
                                             report_to_coder=REPORT_TO_CODER).model_dump(mode="json")
    w.wake("adv_report_controller", completion_wake, NORMALIZER, normalized, {"coder_thread_id": CODER})
    w.at(719.2)
    w.log({"type": "adv_report_controller_decision", "generation": 0, "completion_wake_sequence": completion_wake,
           "forward_to_coder": True, "reason": NORMALIZER_REASON, "report_to_coder": REPORT_TO_CODER})
    w.ev(719.3, "adversary/report_normalized", source=AppEventSource.SUPERVISOR, decision="return",
         reason=NORMALIZER_REASON)
    w.ev(720, "thread/closed", NORMALIZER)

    # 12:00 fixes for both findings
    w.ev(722, "turn/started", CODER, T2)
    w.cmd(T2, "c2-read-1", "/bin/zsh -lc \"sed -n '1,95p' src/tally/cli.py\"", t=730)
    w.cmd(T2, "c2-read-2", "/bin/zsh -lc \"sed -n '1,70p' src/tally/formats.py\"", t=731)
    w.cmd(T2, "c2-search", '/bin/zsh -lc \'rg -n "read_stdin|format_csv|format_json|format_table|open_inputs" src tests\'',
          t=732)
    w.cmd(T2, "c2-read-3", "/bin/zsh -lc 'cat /tmp/tally-ref/stopwords.txt'", t=733)
    # A heredoc fixture: the apostrophe in its body leaves the shell line unbalanced for shlex.
    w.cmd(T2, "c2-heredoc", "/bin/zsh -lc \"cat > tests/fixtures/commas.txt <<'EOF'\nred, green and \\\"blue, too\\\"\n"
                            "it's one field, not two\nEOF\"", t=736)
    w.edit(T2, "c2-w1", WORKSPACE_DIFF_3, t=790, additions=12, deletions=3)
    w.edit(T2, "c2-w2", WORKSPACE_DIFF_3, t=802, additions=9, deletions=2)
    seq = w.edit(T2, "c2-w3", WORKSPACE_DIFF_3, t=815, additions=48, deletions=5, should_wake_runtime_supervisor=True,
                 trigger_reasons=["large_diff", "suspicious_file_touched"], skipped_noop=False)
    w.triage(824, seq + 1, "noop", "expected_test_iteration", ["large_diff", "suspicious_file_touched"],
             "file change completed: 3 changes", 7.4)
    w.cmd(T2, "c2-compile", "/bin/zsh -lc 'python3 -m py_compile src/tally/cli.py src/tally/formats.py'", t=830)
    w.cmd(T2, "c2-pytest-1", "/bin/zsh -lc 'python3 -m pytest -q tests/test_formats.py'", t=832, dur=1.1,
          validation_id="validation-12", validation_type="behavioral", trusted_validation_outcome="passed")
    w.cmd(T2, "c2-pytest-2", "/bin/zsh -lc 'python3 -m pytest -q'", t=845, dur=2.2, exit_code=1,
          validation_id="validation-13", validation_type="behavioral", trusted_validation_outcome="failed",
          should_wake_runtime_supervisor=True, trigger_reasons=["repeated_same_failing_validation", "nonzero_exit"],
          skipped_noop=False)
    long_wake = w.seq + 1
    w.triage(858, long_wake, "escalate", "failed_validation", ["repeated_same_failing_validation", "nonzero_exit"],
             "command completed: /bin/zsh -lc 'python3 -m pytest -q' exit=1", 8.9)
    w.cmd(T2, "c2-search-2", '/bin/zsh -lc \'rg -n "isatty" src\'', t=862)
    long_thread = tid("runtime-noop")
    w.reviewer_thread(long_thread, 870)
    w.at(1150)
    w.wake("runtime_monitor", long_wake, long_thread,
           {"decision": "noop", "reason": "The failure is in a test the coder just added for the terminal case; the "
                                         "coder is already reading the right code."},
           {"current_summary": "Runtime trigger (repeated_same_failing_validation, nonzero_exit): command completed: "
                               "/bin/zsh -lc 'python3 -m pytest -q' exit=1",
            "triggering_item_id": call("c2-pytest-2"), "coder_thread_id": CODER, "completion_attempt_count": 1,
            "last_readiness_marker_sequence": ready_1, "latest_event_sequence": w.seq},
           turn=fake_id(SEED, "turn", long_thread))
    seq = w.edit(T2, "c2-w4", WORKSPACE_DIFF_3, t=1158, additions=6, deletions=1, should_wake_runtime_supervisor=True,
                 trigger_reasons=["large_diff", "suspicious_file_touched"], skipped_noop=False)
    w.cmd(T2, "c2-pytest-3", "/bin/zsh -lc 'python3 -m pytest -q'", t=1162, dur=2.3,
          validation_id="validation-14", validation_type="behavioral", trusted_validation_outcome="passed")
    w.triage(1166, seq + 1, "noop", "expected_test_iteration", ["large_diff", "suspicious_file_touched"],
             "file change completed: 1 changes", 6.6)
    w.cmd(T2, "c2-git", "/bin/zsh -lc 'git status --porcelain'", t=1172)
    ready_2 = w.unrecorded(CODER, T2, "c2-ready", 1180)
    w.ev(1181, "turn/completed", CODER, T2)

    # 19:45 completion review 2 accepts; the adversary limit is reached; the patch lands
    turn_c2 = fake_id(SEED, "turn", COMPLETION_2)
    w.remember(COMPLETION_2, engine="claude-code", model=COMPLETION_MODEL, effort="high", role="completion_review",
              ephemeral=True)
    w.ev(1185, "thread/started", COMPLETION_2)
    w.ev(1185.1, "turn/started", COMPLETION_2, turn_c2)
    w.ev(1240, "item/completed", COMPLETION_2, turn_c2, msg("cr2-m1"))
    w.at(1262)
    final_wake = w.seq + 1
    decision_2 = CompletionReviewDecision(
        decision="accept", reason=ACCEPT_2, message_to_coder=None, persistent_decision=None, progress_update=None,
        clear_handoff=False, display_message=None, handoff=None, wake_sequence=final_wake, generation=0,
    ).model_dump(mode="json")
    w.wake("completion_review", final_wake, COMPLETION_2, decision_2,
           {"current_summary": "Coder provided exact readiness marker; running configured final reviews.",
            "completion_attempt_count": 1, "last_readiness_marker_sequence": ready_2, "coder_thread_id": CODER},
           turn=turn_c2)
    w.log({"type": "completion_review_anchor", "decision": "accept", "wake_sequence": final_wake, "generation": 0,
           "reason": ACCEPT_2, "packet_mode": "delta", "packet_since_sequence": completion_wake,
           "validation_ids": ["validation-12", "validation-14"], "changed_files": WORKSPACE_DIFF_3})
    w.log({"type": "adversary_limit_reached", "generation": 0, "wake_sequence": final_wake, "adversary_run_count": 1,
           "max_adversary_runs": 1})
    w.ev(1262.1, "adversary/limit_reached", source=AppEventSource.SUPERVISOR, reason="adversary run limit reached (1/1)")
    w.ev(1262.2, "completion/accept", source=AppEventSource.SUPERVISOR, decision="accept", reason=ACCEPT_2)
    w.ev(1262.4, "thread/closed", COMPLETION_2)
    w.at(1263)
    w.log({"type": "coder_snapshot_patch_applied", "applied": True, "patch_bytes": 9314, "changed_paths": WORKSPACE_DIFF_3,
           "ignored_paths": [], "original_root": CWD, "snapshot_root": "/work/.bello-snapshots/tally-0"})
    w.at(1263.2)
    w.log({"type": "cleanup_error", "cleanup_kind": "completion_review_subagent", "thread_id": COMPLETION_2,
           "turn_id": None, "error_type": "TimeoutError", "error": "closing the review thread took longer than 10 s"})

    # Claude Code transcripts: the two subagents and the review threads (messages only)
    def turns(thread: str, texts: list[tuple[str, str]]) -> list[dict[str, Any]]:
        return [{"id": fake_id(SEED, "turn", thread), "status": "completed", "usage": {"input_tokens": 9100, "output_tokens": 640},
                 "items": [{"id": msg(name), "type": "agentMessage", "text": text} for name, text in texts]}]

    w.claude_thread(SUB_DOCS, model=SUB_MODEL, effort="low", parent=CODER, turns=turns(SUB_DOCS, [
        ("d-m1", "Both reference pages are saved under /tmp/tally-ref. Next I check their sizes."),
        ("d-m2", "RFC 4180 says fields with commas, quotes or line breaks must be enclosed in double quotes."),
        ("d-m3", "argparse handles `-` as a positional value, so `tally -` can read standard input."),
        ("d-final", "## Reference notes\n\n- CSV: quote fields that contain commas or quotes; double inner quotes.\n"
                    "- argparse: `type=argparse.FileType('r')` maps `-` to standard input."),
    ]))
    w.claude_thread(SUB_TESTS, model=SUB_MODEL, effort="low", parent=CODER, turns=turns(SUB_TESTS, [
        ("t-m1", "Test matrix: ordering ties, case folding, apostrophes, --top 0, empty input, stdin, three formats."),
    ]))
    for thread, texts in ((COMPLETION_1, [("cr1-m1", "Reading the diff and running the suite once myself."),
                                          ("cr1-m2", "Accepting: the behaviour matches the task.")]),
                          (NORMALIZER, [("norm-m1", "Both findings reproduce; forwarding them.")]),
                          (COMPLETION_2, [("cr2-m1", "Checking the two fixes against the first review.")])):
        record = w.claude_thread(thread, model=COMPLETION_MODEL.split("/", 1)[1], effort="high", turns=turns(thread, texts))
        record["ephemeral"] = True

    # End state: config, checkpoint, health, metrics, Markdown state, final report
    w.store.update_bello_config(lambda cfg: cfg.model_copy(update={
        "status": "complete", "adversary_run_count": 1, "last_event_sequence": w.seq,
        "last_applied_supervisor_sequence": final_wake, "active_coder_turn_id": None}))
    w.at(1263.5)
    w.store.write_run_checkpoint({
        "version": 1, "updated_at": w.iso(), "phase": "terminal", "state": "terminal", "detail": "completion accepted",
        "status": "complete", "generation": 0, "coder_thread_id": CODER, "active_coder_turn_id": None,
        "revision_coder_active": False, "completion_return_count": 0, "adversary_run_count": 1,
        "last_event_sequence": w.seq, "last_applied_supervisor_sequence": final_wake, "transport_recovery_total": 0,
        "workspace_path": "/work/.bello-snapshots/tally-0",
        "active_review": {"completion_review": False, "summary": None, "triggering_item_id": None}})
    w.store.patch_health(lambda _health: HealthState(interventions=2, last_progress_sequence=w.seq - 2,
                                                     restart_issue_interventions=1))
    w.store.update_runtime_metrics(lambda _metrics: {
        "runtime_events_total": 61, "runtime_wakes_total": 15, "runtime_skipped_noop_total": 38,
        "runtime_noop_total": 2, "runtime_intervene_total": 1, "runtime_restart_total": 1, "approval_requests_total": 9,
        "approval_accept_total": 9, "completion_accept_total": 2,
        "supervisor_decision_counts": {"approve": 9, "noop": 2, "intervene": 1, "restart": 1},
        "runtime_trigger_reason_counts": {"suspicious_file_touched": 4, "large_diff": 2, "nonzero_exit": 3,
                                          "repeated_same_failing_validation": 3}})
    w.store.write_text_locked("PROGRESS.md", "# Progress\n\n- Current step: done\n- Completed steps: package, options, "
                                             "formats, standard input\n- Known issues: none\n"
                                             "- Skipping adversarial tester before complete: adversary run limit reached (1/1).\n")
    w.store.write_text_locked("DECISIONS.md", "# Decisions\n\n- Kept the tokenizer regex-based; apostrophes stay inside words.\n")
    w.store.write_final_report(FinalReport(
        task_path="TASK.md", status="complete", result="tally counts words with --top, --min-length, --stopwords and "
                                                       "three output formats; 31 tests pass.",
        files_changed=WORKSPACE_DIFF_3, validations=["python3 -m pytest -q (passed)", "python3 -m py_compile (passed)"],
        interventions=2, restarts=0, completion_review_accepted=True,
        adversary_reports=["2 findings, both fixed: interactive standard input, CSV quoting."]))
    return w.finish()


if __name__ == "__main__":
    print(write_run(Path(sys.argv[1])))
