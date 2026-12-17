"""A scripted Pi run through a provider API, written the way Bello 0.8.1 and earlier did.

Old runs keep no activity log: items are id-only lines in ``events.jsonl`` and
the map joins their content from ``runtime_trace.jsonl``, the wake audit and
``log.jsonl``. This run was "archived as JSONL plus config": there is no
thread journal, no Markdown state, no ``HEALTH.json`` and no
``FINAL_REPORT.md``; the task text lives only in the wake packets.

The story (every id, text and number is invented): the coder writes a small
word-wrap helper, declares ready, the completion review (after a parse retry
from a weak model) sends the work back, the coder touches a test file, the
runtime steps in, the adversary finds nothing worth forwarding (its normalizer
also needs a retry) and Bello finishes on the spent review budget.

    python -m tests.support.legacy_pi OUT_DIR
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from supervisor.schemas import BelloConfig
from supervisor.schemas.models import AdvReportControllerDecision, CompletionReviewDecision
from supervisor.state import StateStore
from tests.support.legacy_run import LegacyWriter, fake_id

START = 1792054800.0
MODEL = "openrouter/mistralai/devstral-small-2507"
ROOT = "/srv/scratch/wrapkit/project"
WORKSPACE = "/tmp/bello-coder-h4t8rz/workspace"
TASK = """# Word wrap helper

Write `wrap.py` with `split_words(text)`, `wrap_lines(text, width)` and
`justify(line, width)`. Long words that do not fit are split; blank input
gives no lines. Add a demo script and checks that show it works.
"""

CODER = fake_id("pi-wrap", "coder")
SELFTEST = fake_id("pi-wrap", "runtime-selftest")
COMPLETION = fake_id("pi-wrap", "completion")
RUNTIME = fake_id("pi-wrap", "runtime-wake")
ADVERSARY = fake_id("pi-wrap", "adversary")
NORMALIZER = fake_id("pi-wrap", "normalizer")

# Files Bello leaves behind that this archived run does not have.
_NOT_ARCHIVED = ("HEALTH.json", "PROGRESS.md", "DECISIONS.md", "LAST_ACTION.md", "HANDOFF.md", "FINAL_REPORT.md",
                 "previous_runs")


def tool_id(turn: str, call: str) -> str:
    """A Pi tool item id: Bello scopes the provider call id by its turn (runtime/tools.py)."""

    return "tool-" + hashlib.sha256(json.dumps([turn, call]).encode()).hexdigest()


def validation_id(name: str) -> str:
    return "validation-" + hashlib.sha256(("wrapkit", name).__repr__().encode()).hexdigest()[:16]


class PiWriter(LegacyWriter):
    """Pi turns: ``<turn>-message-N`` and ``tool-…`` items, a ``<turn>-structured-result`` for reviewers."""

    def __init__(self, root: Path, config: BelloConfig) -> None:
        super().__init__(root, config, start=START, task=TASK, journal=False)
        self.messages: dict[str, int] = {}

    def thread_started(self, thread: str, at: float) -> int:
        self.at(at)
        return self.event("thread/started", thread=thread)

    def thread_closed(self, thread: str, at: float) -> int:
        self.at(at)
        return self.event("thread/closed", thread=thread)

    def turn(self, thread: str, turn: str, at: float, *, done: bool = False) -> int:
        self.at(at)
        return self.event("turn/completed" if done else "turn/started", thread=thread, turn=turn)

    def message(self, thread: str, turn: str, start: float, end: float) -> int:
        """An assistant message: old runs record only its id."""

        self.messages[turn] = self.messages.get(turn, 0) + 1
        return self.item(thread, turn, f"{turn}-message-{self.messages[turn]}", start=start, end=end)

    def tool(self, thread: str, turn: str, call: str, start: float, end: float) -> tuple[str, int]:
        item = tool_id(turn, call)
        return item, self.item(thread, turn, item, start=start, end=end)

    def structured_result(self, thread: str, turn: str, at: float) -> int:
        """The reviewer's submitted result: Pi records only its completion."""

        self.at(at)
        return self.event("item/completed", thread=thread, turn=turn, item=f"{turn}-structured-result")

    def coder_read(self, turn: str, call: str, start: float, end: float) -> int:
        _item, seq = self.tool(CODER, turn, call, start, end)
        self.trace(seq, action_kind="fileRead", cwd=WORKSPACE, status="completed")
        return seq

    def coder_edit(self, turn: str, call: str, start: float, end: float, changed: list[str], additions: int,
                   deletions: int, **trace: Any) -> tuple[str, int]:
        item = tool_id(turn, call)
        seq = self.file_change(CODER, turn, item, changed, start=start, end=end, additions=additions,
                               deletions=deletions, cwd=WORKSPACE, **trace)
        return item, seq

    def coder_command(self, turn: str, call: str, command: str, start: float, end: float, *, exit_code: int = 0,
                      **trace: Any) -> tuple[str, int]:
        item = tool_id(turn, call)
        seq = self.command(CODER, turn, item, f"cd {WORKSPACE} && {command}", start=start, end=end,
                           exit_code=exit_code, cwd=WORKSPACE, **trace)
        return item, seq

    def raw_wake(self, record: dict[str, Any]) -> None:
        """A wake audit line exactly as given (the normalizer's records carry no raw text)."""

        self.store.append_supervisor_wake({"timestamp": self.iso(), **record})


def _packet(**fields: Any) -> dict[str, Any]:
    """The wake packet fields this run's wakes recorded; the heavy ones are empty."""

    base: dict[str, Any] = {
        "latest_event_sequence": 0, "restart_count": 0, "task_path": f"{ROOT}/TASK.md", "task_contents": TASK,
        "progress": "", "decisions": "", "last_actions": [], "health": {}, "recent_events": [], "validations": [],
        "inspections": [], "subagents": [], "pending_approvals": [], "changed_files": [], "current_summary": "",
        "coder_thread_id": None, "active_coder_turn_id": None, "triggering_item_id": None, "triggering_action": None,
        "completion_attempt_count": 0, "last_readiness_marker_sequence": None, "completion_payload_mode": None,
        "previous_completion_returns": [], "prior_interventions": [], "last_coder_message": None,
    }
    base.update(fields)
    return base


def _config(**update: Any) -> BelloConfig:
    return BelloConfig(
        project_root=ROOT, task="TASK.md", task_path="TASK.md", runtime_name="bello-codex/pi/claude-code",
        coder_mod=MODEL, super_mod=MODEL, runtime_mod=MODEL, completion_mod=MODEL, adversary_mod=MODEL,
        revision_coder_mod=MODEL, model=MODEL, coder_model=MODEL, supervisor_model=MODEL, runtime_model=MODEL,
        completion_model=MODEL, adversary_model=MODEL, coder_intelligence="off", super_intelligence="off",
        supervisor_intelligence="off", runtime_intelligence="off", completion_intelligence="off",
        adversary_intelligence="off", revision_coder_intelligence="off", adversary=True, max_adversary_runs=1,
        max_completion_returns_before_adversary=1, max_completion_returns_after_adversary=0, cheap_runtime=False,
        log_distiller={"enabled": True, "model_path": "/srv/scratch/wrapkit/distiller"},
        **{"status": "running", **update})


def write_run(root: Path) -> Path:  # noqa: PLR0915 - one scripted story
    w = PiWriter(root, _config())
    state = w.state
    T1, T2 = fake_id("pi-wrap", "coder-turn-1"), fake_id("pi-wrap", "coder-turn-2")
    S1 = fake_id("pi-wrap", "selftest-turn")
    P1, P2 = fake_id("pi-wrap", "completion-turn-1"), fake_id("pi-wrap", "completion-turn-2")
    R1 = fake_id("pi-wrap", "runtime-turn")
    A1 = fake_id("pi-wrap", "adversary-turn")
    N1, N2 = fake_id("pi-wrap", "normalizer-turn-1"), fake_id("pi-wrap", "normalizer-turn-2")

    # 00:00 the coder works in a snapshot of the project.
    w.at(0)
    w.log({"type": "coder_workspace_snapshot_created", "original_root": ROOT, "snapshot_root": WORKSPACE,
           "excluded_external_symlinks": [], "rewritten_symlinks": []})

    # 00:28 the runtime model's structured-output self-test.
    w.at(28.0)
    w.wake("runtime_monitor", 1, SELFTEST, {
        "decision": "noop", "reason": "Self-test packet: nothing to do, so the answer is noop.",
        "display_message": "Self-test answered with noop"},
        _packet(current_summary="Startup structured-output self-test. Return decision noop."), turn=S1)
    w.thread_started(SELFTEST, 28.05)
    w.turn(SELFTEST, S1, 28.08)
    w.message(SELFTEST, S1, 28.1, 28.6)
    w.tool(SELFTEST, S1, "probe-1", 28.62, 28.7)
    w.message(SELFTEST, S1, 28.72, 29.3)
    w.structured_result(SELFTEST, S1, 29.32)
    w.turn(SELFTEST, S1, 29.35, done=True)
    w.thread_closed(SELFTEST, 29.4)

    # 00:30 the coder reads the project, writes wrap.py and runs checks.
    w.thread_started(CODER, 30.0)
    w.turn(CODER, T1, 30.02)
    for n, at in enumerate((31.0, 34.0, 37.0, 40.0), start=1):
        w.message(CODER, T1, at, at + 1.2)
        w.coder_read(T1, f"read-{n}", at + 1.25, at + 1.3)
    w.message(CODER, T1, 43.0, 71.0)
    w.coder_edit(T1, "edit-1", 71.05, 71.2, ["wrap.py"], 58, 3)
    w.message(CODER, T1, 73.0, 89.0)
    w.coder_edit(T1, "edit-2", 89.05, 89.2, ["wrap.py"], 64, 3)
    w.message(CODER, T1, 91.0, 94.0)
    demo = "python demo_wrap.py --width 24"
    w.coder_command(T1, "run-1", demo, 94.05, 95.4, changed_files=["wrap.py"], changed_files_count=1,
                    diff_additions=64, diff_deletions=3, changed_lines=67, validation_id=validation_id("demo-24"),
                    validation_type="behavior_demo", trusted_validation_outcome="passed")
    snippet = ('python -c "\nimport wrap\nassert wrap.wrap_lines(\'alpha beta\', 5) == '
               '[\'alpha\', \'beta\']\nassert wrap.wrap_lines(\'\', 8) == []\nprint(\'ok\')\n"')
    w.message(CODER, T1, 97.0, 226.0)
    w.coder_command(T1, "run-2", snippet, 226.05, 226.3, exit_code=1, changed_files=["wrap.py"], changed_files_count=1,
                    diff_additions=64, diff_deletions=3, changed_lines=67, validation_id=validation_id("snippet-a"),
                    validation_type="behavior_demo", trusted_validation_outcome="failed")
    w.message(CODER, T1, 228.0, 246.0)
    w.coder_edit(T1, "edit-3", 246.05, 246.2, ["wrap.py"], 66, 3)
    w.message(CODER, T1, 248.0, 254.0)
    smoke = "python tools/smoke_wrap.py"
    w.coder_command(T1, "run-3", smoke, 254.05, 254.4, changed_files=["wrap.py"], changed_files_count=1,
                    diff_additions=66, diff_deletions=3, changed_lines=69, validation_id=validation_id("smoke"),
                    validation_type="behavior_demo", trusted_validation_outcome="passed")
    w.message(CODER, T1, 256.0, 262.0)
    w.coder_command(T1, "run-4", snippet, 262.05, 262.3, changed_files=["wrap.py"], changed_files_count=1,
                    diff_additions=66, diff_deletions=3, changed_lines=69, validation_id=validation_id("snippet-b"),
                    validation_type="behavior_demo", trusted_validation_outcome="passed")
    w.message(CODER, T1, 264.0, 268.0)
    w.coder_command(T1, "run-5", "python demo_wrap.py --width 7", 268.05, 268.5, changed_files=["wrap.py"],
                    changed_files_count=1, diff_additions=66, diff_deletions=3, changed_lines=69,
                    validation_id=validation_id("demo-7"), validation_type="behavior_demo",
                    trusted_validation_outcome="passed")
    # 06:40 the last message carries the readiness marker.
    ready_seq = w.message(CODER, T1, 395.0, 400.0)
    coder_idle_seq = w.turn(CODER, T1, 400.05, done=True)

    # 06:40 completion review: the first answer is prose, the retry returns the work.
    review_wake = w.thread_started(COMPLETION, 400.3)
    w.turn(COMPLETION, P1, 400.35)
    w.message(COMPLETION, P1, 402.0, 404.0)
    w.tool(COMPLETION, P1, "look-1", 404.05, 404.1)
    w.message(COMPLETION, P1, 406.0, 408.0)
    w.tool(COMPLETION, P1, "look-2", 408.05, 408.1)
    w.message(COMPLETION, P1, 411.0, 690.0)
    w.message(COMPLETION, P1, 693.0, 761.0)
    w.turn(COMPLETION, P1, 761.05, done=True)
    review_packet = _packet(
        latest_event_sequence=coder_idle_seq, coder_thread_id=CODER, completion_payload_mode="full",
        current_summary="Coder provided exact readiness marker; running configured final reviews.",
        last_readiness_marker_sequence=ready_seq, completion_attempt_count=0, changed_files=["wrap.py"])
    w.at(761.03)
    w.wake("completion_review_parse_retry", review_wake, COMPLETION, None, review_packet, status="error",
           error="invalid supervisor decision: Expecting value: line 1 column 1 (char 0)", turn=P1,
           raw_text="Summary of my review\n\nwrap_lines looks mostly right, but I want to check how it treats "
                    "a word longer than the width before deciding.")
    w.turn(COMPLETION, P2, 761.1)
    w.message(COMPLETION, P2, 763.0, 771.0)
    w.structured_result(COMPLETION, P2, 771.02)
    w.turn(COMPLETION, P2, 771.05, done=True)
    reason = ("wrap_lines drops the tail of a word longer than the width: wrap_lines('abcdefghij', 4) gives "
              "['abcd'] instead of splitting it into three lines.")
    returned = CompletionReviewDecision(
        decision="return", reason=reason, message_to_coder=(
            "Split words longer than the width across lines instead of cutting them off, and add a check for it."),
        uncovered_behaviors=["a word longer than the width is split, not truncated"],
        validation_gaps=["no check feeds wrap_lines a word longer than the width"],
        decision_artifact={"current_state": "wrap.py has the three functions; long words are truncated",
                           "actionable_gap_or_none": "long words are truncated instead of split"},
        persistent_decision=None, progress_update="Sent back: long words are cut off", clear_handoff=False,
        display_message="Long words need splitting", handoff=None, wake_sequence=review_wake, generation=0)
    w.at(771.08)
    w.wake("completion_review", review_wake, COMPLETION, returned.model_dump(mode="json"), review_packet, turn=P2)
    w.at(771.1)
    w.log({"type": "completion_review_anchor", "decision": "return", "reason": reason, "changed_files": ["wrap.py"],
           "generation": 0, "packet_mode": "full", "packet_since_sequence": None, "wake_sequence": review_wake,
           "validation_ids": [validation_id(name) for name in ("demo-24", "snippet-a", "smoke", "snippet-b", "demo-7")]})
    w.at(771.12)
    w.supervisor("completion/return", decision="return", reason=reason)

    # 12:51 the coder fixes long words and edits a test file, which wakes the runtime.
    w.turn(CODER, T2, 771.15)
    w.thread_closed(COMPLETION, 771.18)
    w.message(CODER, T2, 773.0, 790.0)
    rerun_item, _ = w.coder_command(T2, "fix-run-1", snippet, 790.05, 790.3, changed_files=["wrap.py"],
                                    changed_files_count=1, diff_additions=66, diff_deletions=3, changed_lines=69,
                                    validation_id=validation_id("snippet-c"), validation_type="behavior_demo",
                                    trusted_validation_outcome="passed")
    w.session(CODER, T2, rerun_item, started=790.06, finished=790.28, output="ok\n")
    w.message(CODER, T2, 792.0, 828.0)
    both = ["test_wrap_extra.py", "wrap.py"]
    edit_item, edit_seq = w.coder_edit(T2, "fix-edit-1", 828.05, 828.2, both, 81, 3,
                                       should_wake_runtime_supervisor=True, trigger_reasons=["suspicious_file_touched"],
                                       suspicious_paths=["test_wrap_extra.py"], skipped_noop=False)
    runtime_wake = w.thread_started(RUNTIME, 828.3)
    w.turn(RUNTIME, R1, 828.35)
    w.message(CODER, T2, 829.0, 831.0)
    w.coder_command(T2, "fix-run-2", "python test_wrap_extra.py", 831.05, 831.6, changed_files=both, changed_files_count=2,
                    diff_additions=81, diff_deletions=3, changed_lines=84, suspicious_paths=["test_wrap_extra.py"],
                    validation_id=validation_id("extra"), validation_type="behavioral", trusted_validation_outcome="passed")
    smoke_trace = dict(changed_files=both, changed_files_count=2, diff_additions=81, diff_deletions=3, changed_lines=84,
                       suspicious_paths=["test_wrap_extra.py"], validation_type="behavior_demo",
                       trusted_validation_outcome="passed")

    def runtime_check(call: str, start: float, end: float, output: str, exit_code: int = 0) -> None:
        item, _ = w.tool(RUNTIME, R1, call, start, end)
        w.session(RUNTIME, R1, item, started=start + 0.01, finished=end - 0.01, exit_code=exit_code,
                  status="completed" if exit_code == 0 else "failed", output=output)

    w.message(RUNTIME, R1, 832.0, 837.9)
    runtime_check("rt-1", 838.05, 838.2, "wrap_lines('abcdefghij', 4) -> ['abcd', 'efgh', 'ij']\n")
    w.message(CODER, T2, 839.0, 843.0)
    w.coder_command(T2, "fix-run-3", smoke, 843.05, 843.4, validation_id=validation_id("smoke"), **smoke_trace)
    w.message(RUNTIME, R1, 844.0, 846.0)
    runtime_check("rt-2", 846.05, 846.6, "5 checks, 5 ok\n")
    w.message(CODER, T2, 847.0, 848.0)
    _item, checked_seq = w.coder_command(T2, "fix-run-4", "python demo_wrap.py --width 7", 848.05, 848.5,
                                         validation_id=validation_id("demo-7"), **smoke_trace)
    w.message(RUNTIME, R1, 850.0, 858.0)
    runtime_check("rt-3", 858.05, 858.1, "  File \"<string>\", line 3\n    print(wrap_lines('x y', 0)\n"
                  "SyntaxError: '(' was never closed\n", exit_code=1)
    w.message(RUNTIME, R1, 860.0, 871.0)
    runtime_check("rt-4", 871.05, 871.1, "width 0 raises ValueError as the docstring says\n")
    w.message(RUNTIME, R1, 905.0, 951.0)
    w.structured_result(RUNTIME, R1, 951.02)
    w.at(951.0)
    w.wake("runtime_monitor", runtime_wake, RUNTIME, {
        "decision": "intervene", "reason": "The coder rewrote test_wrap_extra.py so that it expects truncation; "
                                           "the review asked for long words to be split.",
        "message_to_coder": "Keep the long-word check in test_wrap_extra.py expecting a split "
                            "(['abcd', 'efgh', 'ij'] for width 4); do not change the test to match the code.",
        "persistent_decision": "Long words are split across lines, never truncated.",
        "progress_update": "Runtime: test expectation must stay on splitting", "display_message": "Stepping in on the long-word test"},
        _packet(latest_event_sequence=edit_seq, coder_thread_id=CODER, active_coder_turn_id=T2,
                current_summary="Runtime trigger (suspicious_file_touched): file change completed: 2 changes",
                triggering_item_id=edit_item, completion_attempt_count=1, last_readiness_marker_sequence=ready_seq,
                triggering_action={"item_id": edit_item, "action_kind": "fileChange", "changed_files": both},
                changed_files=both), turn=R1)
    w.turn(RUNTIME, R1, 951.05, done=True)
    w.thread_closed(RUNTIME, 951.08)
    w.message(CODER, T2, 960.0, 978.0)
    w.turn(CODER, T2, 978.05, done=True)

    # 16:18 the adversary attacks the build.
    adversary_wake = w.thread_started(ADVERSARY, 978.2)
    w.turn(ADVERSARY, A1, 978.25)
    attacks = [
        ("adv-1", 980.0, "wrap_lines('', 10) -> []\n"),
        ("adv-2", 1010.0, "justify('a b c', 9) -> 'a   b   c'\n"),
        ("adv-3", 1065.0, "split_words('  tab\\tsep  ') -> ['tab', 'sep']\n"),
        ("adv-4", 1180.0, ""),
        ("adv-5", 1290.0, "# Adversary notes\n\ncandidate_finding: true\n\n- justify pads a single word on the left\n"),
    ]
    for call, at, output in attacks:
        w.message(ADVERSARY, A1, at, at + 4.0)
        item, _ = w.tool(ADVERSARY, A1, call, at + 4.05, at + 4.2)
        w.session(ADVERSARY, A1, item, started=at + 4.06, finished=at + 4.18, output=output)
    w.message(ADVERSARY, A1, 1300.0, 1365.0)
    w.turn(ADVERSARY, A1, 1365.05, done=True)
    report = ("candidate_finding: true\n\nattacked: empty input, tabs, long words, justify widths.\n"
              "observation: justify('solo', 8) pads on the left; the task does not say how one word is justified.")
    w.at(1365.08)
    w.log({"type": "adversary_report", "adversary_run_count": 1, "max_adversary_runs": 1, "candidate_finding": True,
           "completion_wake_sequence": adversary_wake, "generation": 0, "latest_relevant_change_sequence": edit_seq,
           "report_chars": len(report), "report_sha256": hashlib.sha256(report.encode()).hexdigest(),
           "thread_id": ADVERSARY, "turn_id": A1, "validation_sequence": checked_seq,
           "workspace_state_id": hashlib.sha256(b"wrapkit-workspace-after-fixes").hexdigest()})
    w.at(1365.1)
    w.supervisor("adversary/report_ready", decision="normalize",
                 reason="pre-complete adversarial report is ready for normalization")
    w.thread_closed(ADVERSARY, 1365.12)

    # 22:45 the normalizer: a failed first answer, then nothing for the coder.
    w.thread_started(NORMALIZER, 1365.3)
    w.turn(NORMALIZER, N1, 1365.35)
    w.message(NORMALIZER, N1, 1367.0, 1369.0)
    w.at(1369.02)
    normalizer_packet = {"latest_event_sequence": w.seq + 1, "task_path": f"{ROOT}/TASK.md"}
    w.raw_wake({"use_case": "adv_report_controller_parse_retry", "wake_sequence": adversary_wake, "generation": 0,
                "restart_count": 0, "thread_id": NORMALIZER, "turn_id": N1, "status": "error",
                "error": "adv_report_controller decision failed", "decision": None, "packet": normalizer_packet})
    w.turn(NORMALIZER, N1, 1369.05, done=True)
    w.turn(NORMALIZER, N2, 1369.1)
    w.message(NORMALIZER, N2, 1370.0, 1371.0)
    w.tool(NORMALIZER, N2, "norm-1", 1371.05, 1371.1)
    w.message(NORMALIZER, N2, 1372.0, 1373.0)
    w.tool(NORMALIZER, N2, "norm-2", 1373.05, 1373.1)
    w.message(NORMALIZER, N2, 1374.0, 1381.0)
    normalized = AdvReportControllerDecision(
        forward_to_coder=False, reason="Nothing to fix: the report has no confirmed defect and 1 observation about unspecified behavior",
        report_to_coder=None)
    w.at(1381.02)
    w.raw_wake({"use_case": "adv_report_controller", "wake_sequence": adversary_wake, "generation": 0, "restart_count": 0,
                "thread_id": NORMALIZER, "turn_id": N2, "status": "decision",
                "decision": normalized.model_dump(mode="json"), "packet": normalizer_packet})
    w.structured_result(NORMALIZER, N2, 1381.03)
    w.turn(NORMALIZER, N2, 1381.05, done=True)
    w.thread_closed(NORMALIZER, 1381.07)
    w.at(1381.08)
    w.log({"type": "adv_report_controller_decision", "completion_wake_sequence": adversary_wake, "forward_to_coder": False,
           "generation": 0, "reason": normalized.reason, "report_to_coder": None})
    w.at(1381.1)
    w.supervisor("adversary/report_normalized", decision="complete", reason=normalized.reason)
    w.at(1381.12)
    w.supervisor("completion/budget_finalize", decision={
        "kind": "complete", "completion_return_count": 1, "completion_returns_since_adversary": 0,
        "adversary_run_count": 1, "max_adversary_runs": 1},
        reason="completion review budget reached and the normalized adversary report had nothing for the coder")
    w.at(1381.15)
    w.log({"type": "coder_snapshot_patch_applied", "applied": True, "changed_paths": both,
           "ignored_paths": ["__pycache__/wrap.cpython-313.pyc"], "original_root": ROOT, "snapshot_root": WORKSPACE,
           "patch_bytes": 4113})
    last_seq = w.seq

    # The documents as the run left them.
    w.at(1381.2)
    store: StateStore = w.store
    store.atomic_write_json(state / "config.json", _config(
        coder_thread_id=CODER, status="complete", last_event_sequence=last_seq,
        last_applied_supervisor_sequence=runtime_wake, adversary_run_count=1, completion_return_count=1,
        completion_returns_since_adversary=0, last_relevant_edit_sequence=edit_seq,
        last_validation_sequence=checked_seq, last_trusted_behavioral_validation_sequence=checked_seq,
        last_trusted_passing_behavioral_validation_sequence=checked_seq, task_hash=hashlib.sha256(TASK.encode()).hexdigest()))
    store.atomic_write_json(state / "run_checkpoint.json", {
        "version": 1, "state": "terminal", "phase": "terminal", "status": "complete", "detail": "completed normally",
        "generation": 0, "coder_thread_id": CODER, "active_coder_turn_id": None,
        "active_review": {"completion_review": True, "triggering_item_id": None,
                          "summary": "Coder provided exact readiness marker; running configured final reviews."},
        "adversary_run_count": 1, "completion_return_count": 1, "last_applied_supervisor_sequence": runtime_wake,
        "last_event_sequence": last_seq, "revision_coder_active": False, "transport_recovery_total": 0,
        "workspace_path": WORKSPACE, "updated_at": w.iso(),
        "pending_adversary_report": {"enabled": True, "status": "completed", "candidate_finding": True, "generation": 0,
                                     "thread_id": ADVERSARY, "turn_id": A1, "completion_wake_sequence": adversary_wake,
                                     "latest_relevant_change_sequence": edit_seq, "validation_sequence": checked_seq,
                                     "report_text": report}})
    store.atomic_write_json(state / "runtime_metrics.json", {
        "completion_return_total": 1, "runtime_events_total": 17, "runtime_intervene_total": 1,
        "runtime_skipped_noop_total": 16, "runtime_trigger_reason_counts": {"suspicious_file_touched": 1},
        "runtime_trigger_suspicious_file_touched_total": 1, "runtime_wakes_total": 1,
        "supervisor_decision_counts": {"completion": {"return": 1}, "runtime": {"intervene": 1}}})
    w.finish()
    for lock in state.glob("*.lock"):
        lock.unlink()  # the archive keeps no lock files
    for name in _NOT_ARCHIVED:
        path = state / name
        if path.is_dir():
            for child in sorted(path.rglob("*"), reverse=True):
                child.rmdir() if child.is_dir() else child.unlink()
            path.rmdir()
        elif path.exists():
            path.unlink()
    (w.project_files / "TASK.md").unlink()
    return root


if __name__ == "__main__":
    print(write_run(Path(sys.argv[1])))
