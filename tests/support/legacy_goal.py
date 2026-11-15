"""An old-format (Bello 0.8.1 and earlier) Goal-mode run with a Claude Code coder.

The invented task has two steps done in two coder turns: list the modules of a
small package that still import a deprecated helper (keeping GOAL_MAP.md up to
date), then add a ``warn_deprecated()`` helper with tests. Goal mode continues
the coder after the first turn (``goal/auto_next``); No Need For Context
compresses the coder context several times and skips two compressions
(``thread/contextCompactionFailed``); one completion review accepts with a
behavior surface and the snapshot patch is applied. Items are recorded by id
only: the map joins their content from the runtime trace, the Claude Code
transcript (``engines/claude/threads.json``) and the command-session registry.
Task files live under ``project/`` the way the recorded samples keep them.
Every id, number and text here is made up.

    python -m tests.support.legacy_goal OUT_DIR
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from supervisor.controller_parts.event_protocol import _bounded_context_event_payload
from supervisor.runtime import claude_context
from supervisor.schemas import BelloConfig, BelloStatus
from supervisor.schemas.models import (
    BehaviorSurfaceItem,
    CompletionDecisionArtifact,
    CompletionReviewDecision,
    FinalReport,
    HealthState,
    ReviewedFile,
    SupervisorWakePacket,
)
from supervisor.state import DECISIONS, HEALTH, LAST_ACTION, PROGRESS

from .legacy_run import LegacyWriter, fake_id

START = 1791203000.0  # 2026-10-05T03:43:20Z
CODER_MODEL = "claude-code/claude-opus-5-1"
WATCH_MODEL = "claude-code/claude-haiku-5-1"
REVIEW_MODEL = CODER_MODEL
RUNTIME = fake_id("legacy-goal", "runtime probe thread")
CODER = fake_id("legacy-goal", "ledgerkit coder thread")
REVIEW = fake_id("legacy-goal", "ledgerkit review thread")
RT, T1, T2, RV = (fake_id("legacy-goal", "turn", name) for name in ("probe", "inventory", "helper", "verdict"))
PROJECT = "/work/ledgerkit"  # where the invented run says it worked, not where it is written
SNAPSHOT = "/tmp/bello-coder-tb4kwl/workspace"  # the coder works in a snapshot of the project
CWD = SNAPSHOT
REVIEW_CWD = "/tmp/bello-review-2mgcp7/scratch"
PROBE_CWD = "/tmp/bello-runtime-self-test-ljf85k"
THRESHOLD, RETAIN = 20000, 5000
TASK = """# Retire compat.old_round

`ledgerkit.compat.old_round` is deprecated. There are two steps: do step 1 in
one turn and step 2 in the next.

1. Find every module of `ledgerkit` that imports `old_round`, directly or
   through a star import (`tools/import_graph.py` maps the imports). List them
   in GOAL_MAP.md and add a one-line note to CHANGELOG.md.
2. Add `ledgerkit/deprecation.py` with `warn_deprecated(name, replacement)`: it
   issues a DeprecationWarning naming the replacement, once per name, and
   returns whether it warned. Test it in tests/test_deprecation.py.
"""
GOAL_MAP = """# Goal map

- [x] Import edges of ledgerkit in deps.csv (tools/import_graph.py --csv)
- [x] Direct importers: invoice, tax, report.totals
- [x] Star import: report/__init__.py
- [x] ledgerkit/deprecation.py and tests/test_deprecation.py
"""
CHANGELOG_NOTE = "- compat.old_round: 4 importers left (see GOAL_MAP.md)"
HELPER = '''cat >ledgerkit/deprecation.py <<'PY'
import warnings

_WARNED = set()


def warn_deprecated(name, replacement):
    """Warn once per name that it is deprecated in favour of replacement."""
    if name in _WARNED:
        return False
    _WARNED.add(name)
    warnings.warn(f"{name} is deprecated; use {replacement}", DeprecationWarning, stacklevel=2)
    return True
PY
cat >tests/test_deprecation.py <<'PY'
import pytest
from ledgerkit.deprecation import warn_deprecated


def test_warns_once_per_name():
    with pytest.warns(DeprecationWarning, match="use round_half_even"):
        assert warn_deprecated("old_round", "round_half_even")
    assert not warn_deprecated("old_round", "round_half_even")


def test_each_name_warns():
    with pytest.warns(DeprecationWarning, match="use math.floor"):
        assert warn_deprecated("old_floor", "math.floor")
PY
python3 -m pytest -q tests/test_deprecation.py'''
CHANGED = ["CHANGELOG.md", "GOAL_MAP.md", "deps.csv", "ledgerkit/deprecation.py", "tests/test_deprecation.py"]
MODULES = ("cli", "config", "invoice", "tax", "ledger", "money_fmt", "report", "report.totals", "report.export", "compat")


def _tool(turn: str, n: int) -> str:
    """A Claude Code tool-call item id, shaped the way runtime/tools.py builds it."""

    return "tool-" + hashlib.sha256(json.dumps([turn, f"toolu_ledger_{n:02d}"]).encode()).hexdigest()


def _validation(name: str) -> str:
    return "validation-" + hashlib.sha256(("legacy-goal", name).__repr__().encode()).hexdigest()[:16]


def _usage(fresh: int, cached: int, output: int) -> dict[str, Any]:
    return {"input_tokens": 3, "cache_creation_input_tokens": fresh, "cache_read_input_tokens": cached,
            "output_tokens": output, "service_tier": "standard"}


class GoalWriter(LegacyWriter):
    """LegacyWriter plus the Claude Code pieces this story needs."""

    def __init__(self, root: Path, config: BelloConfig) -> None:
        super().__init__(root, config, start=START, task=TASK, sample_layout=True)
        self.messages: dict[str, list[dict[str, Any]]] = {}
        self.actions: list[str] = []
        self.validations: list[str] = []

    def tool(self, thread: str, turn: str, call: str, command: str, *, start: float, end: float, exit_code: int = 0,
             output: str = "", trace: bool = True, **row: Any) -> int:
        """One Claude Code shell call: id-only events, its trace row (coder only) and its session."""

        if trace:
            seq = self.command(thread, turn, call, command, start=start, end=end, exit_code=exit_code, cwd=CWD, **row)
            self.actions.append(f"command completed: {command.splitlines()[0]} exit={exit_code}")
            if row.get("validation_id"):
                self.validations.append(row["validation_id"])
        else:
            seq = self.item(thread, turn, call, start=start, end=end)
        self.session(thread, turn, call, started=start + 0.2, finished=end - 0.1, exit_code=exit_code,
                     status="completed" if exit_code == 0 else "failed", output=output)
        return seq

    def say(self, thread: str, turn: str, key: str, text: str, at: float) -> int:
        """An agent message: one id-only completion; its text lives in the Claude transcript."""

        item = fake_id("legacy-goal", "message", key)
        self.messages.setdefault(turn, []).append({"id": item, "type": "agentMessage", "text": text})
        self.at(at)
        return self.event("item/completed", thread=thread, turn=turn, item=item)

    def receipt(self, method: str, at: float, **params: Any) -> int:
        """A No Need For Context receipt, bounded by Bello's own receipt filter."""

        self.at(at)
        params = {"threadId": CODER, **params, "summaryTimeoutSeconds": claude_context.SUMMARY_TIMEOUT_SECONDS,
                  "summaryMaxOutputTokens": claude_context.SUMMARY_MAX_OUTPUT_TOKENS}
        return self.event(method, thread=CODER, payload=_bounded_context_event_payload(params))

    def compacted(self, at: float, generation: int, before: int, after: int, summarized: int, retained: int,
                  chars: int) -> int:
        return self.receipt("thread/contextCompacted", at, generation=generation, retainedRounds=retained,
                            summarizedRounds=summarized, previousTokens=before, freshTokens=after,
                            configuredThresholdTokens=THRESHOLD, effectiveThresholdTokens=THRESHOLD,
                            historyRepresentation="quoted-transcript", trigger="threshold",
                            summaryFormat="structured_output", summaryChars=chars, priorFailedCheckpoints=0,
                            attempts=[{"attempt": 1, "outcome": "accepted", "summaryFormat": "structured_output",
                                       "summaryChars": chars, "durationMs": 8150 + 35 * generation}])

    def skipped(self, at: float, before: int, projected: int, failures: int, summarized: int, retained: int) -> int:
        state = {"failedCheckpoints": failures - 1}
        schedule = claude_context.note_checkpoint_failure(state, THRESHOLD, projected)
        return self.receipt("thread/contextCompactionFailed", at,
                            message="Context checkpoint failed; the original session was preserved.",
                            generation=0, trigger="threshold", stage="replacement", category="not_reducing",
                            attempts=[{"attempt": 1, "outcome": "accepted", "summaryFormat": "structured_output",
                                       "summaryChars": 2630 + 75 * failures, "durationMs": 5480 + 430 * failures}],
                            previousTokens=before, projectedTokens=projected, summarizedRounds=summarized,
                            retainedRounds=retained, configuredThresholdTokens=THRESHOLD, **schedule,
                            originalContextContinues=True)

    def thread_journal(self, thread: str, role: str, model: str, cwd: str, *, last_turn: str, closed: bool,
                       sandbox: str, approval: str) -> None:
        self.journal_thread(thread, cwd=cwd, runtimeWorkspaceRoots=[cwd], approvalPolicy=approval, approvalsReviewer="user",
                            sandbox=sandbox, serviceTier=None, ephemeral=False, config={"agents": {"enabled": False}},
                            belloRole=role, model=model.split("/", 1)[1], effort="medium", asyncTools=role != "runtime",
                            noNeedForContext={"enabled": role != "runtime", "thresholdTokens": THRESHOLD,
                                              "retainTokens": RETAIN},
                            engine="claude-code", qualifiedModel=model, provider="claude-code",
                            tools=["exec_command", "poll_command", "read_file", "write_file", "edit_file"], turns=[],
                            closed=closed, lastTurnId=last_turn, lastTurnStatus="completed")

    def transcript(self, thread: str, model: str, cwd: str, turns: list[tuple[str, dict[str, Any]]], *, closed: bool,
                   nnfc: bool, generation: int = 0) -> None:
        record = self.claude_thread(thread, model=model.split("/", 1)[1], effort="medium", cwd=cwd, closed=closed, turns=[
            {"id": turn, "status": "completed", "items": self.messages.get(turn, []), "usage": usage}
            for turn, usage in turns])
        record["asyncTools"] = nnfc
        record["ephemeral"] = False
        record["noNeedForContext"] = claude_context.context_policy(
            {"enabled": nnfc, "thresholdTokens": THRESHOLD, "retainTokens": RETAIN})
        if nnfc:
            record["contextState"] = {**claude_context.new_context(), "generation": generation}


def _config() -> BelloConfig:
    return BelloConfig(
        project_root=PROJECT, task="TASK.md", task_path="TASK.md", coder_thread_id=CODER, status="running",
        coder_mod=CODER_MODEL, runtime_mod=WATCH_MODEL, super_mod=WATCH_MODEL, completion_mod=REVIEW_MODEL,
        adversary_mod=WATCH_MODEL, coder_model=CODER_MODEL, supervisor_model=WATCH_MODEL, runtime_model=WATCH_MODEL,
        completion_model=REVIEW_MODEL, adversary_model=WATCH_MODEL, coder_intelligence="medium",
        supervisor_intelligence="medium", runtime_intelligence="medium", completion_intelligence="medium",
        adversary_intelligence="medium", adversary=False, max_adversary_runs=0, goal=True, goal_runtime=True,
        async_tools=True, cheap_runtime=False, log_distiller={"enabled": False, "model_path": None},
        no_need_for_context={"enabled": True, "threshold_tokens": THRESHOLD, "retain_tokens": RETAIN})


def _graph() -> str:
    """The import graph tool's plain listing: one edge per line, every module of the package."""

    edges = [(a, b) for i, a in enumerate(MODULES) for j, b in enumerate(MODULES) if a != b and (3 * i + j) % 4 == 1]
    return "".join(f"ledgerkit.{a} -> ledgerkit.{b}\n" for a, b in edges) + f"{len(edges)} edges, {len(MODULES)} modules\n"


def write_run(root: Path) -> Path:  # noqa: PLR0915 - one scripted story
    w = GoalWriter(root, _config())
    w.at(-5)
    w.log({"type": "coder_workspace_snapshot_created", "original_root": PROJECT, "snapshot_root": SNAPSHOT,
           "excluded_external_symlinks": [], "rewritten_symlinks": []})

    # 00:00 the runtime's structured-output self-test (Bello's own packet, an invented answer)
    w.at(-1.5)
    self_test_task = PROBE_CWD + "/TASK.md"
    packet = SupervisorWakePacket(
        wake_sequence=1, latest_event_sequence=0, generation=0, restart_count=0, task_path=self_test_task,
        task_contents="Structured output self-test. Return noop.", progress="", decisions="", last_actions=[], health={},
        recent_events=[], current_summary="Startup structured-output self-test. Return decision noop.",
        coder_thread_id=None, active_coder_turn_id=None).model_dump(mode="json")
    w.wake("runtime_monitor", 1, RUNTIME, {
        "decision": "noop", "reason": "Startup probe: the coder has not begun, so nothing needs a correction.",
        "display_message": "Self-test returned noop."}, packet, turn=RT)
    w.at(0)
    w.event("thread/started", thread=RUNTIME)
    w.event("turn/started", thread=RUNTIME, turn=RT)
    w.say(RUNTIME, RT, "probe-1", '{"decision": "noop", "reason": "Startup probe."}', 0.3)
    w.event("turn/completed", thread=RUNTIME, turn=RT)
    w.event("thread/closed", thread=RUNTIME)

    # 00:01 coder, turn 1: map the imports and list the modules that still use old_round
    w.at(1)
    w.event("thread/started", thread=CODER)
    w.event("turn/started", thread=CODER, turn=T1)
    w.tool(CODER, T1, _tool(T1, 1), "cat TASK.md; cat CONTRIBUTING.md", start=2.5, end=2.9, exit_code=1,
           output=TASK + "cat: CONTRIBUTING.md: No such file or directory\n")
    w.tool(CODER, T1, _tool(T1, 2), "python3 tools/import_graph.py ledgerkit", start=5.2, end=6.4, output=_graph(),
           validation_id=_validation("graph-1"), validation_type="behavior_demo", trusted_validation_outcome="passed")
    w.skipped(17, before=21480, projected=20930, failures=1, summarized=2, retained=2)
    w.say(CODER, T1, "coder-1", "The graph shows module edges but not which names they import; asking it for old_round.", 21)
    w.tool(CODER, T1, _tool(T1, 3), "python3 tools/import_graph.py ledgerkit --names old_round", start=22.1, end=22.6,
           exit_code=1, output="usage: import_graph.py [-h] [--csv FILE] PACKAGE\n"
                               "import_graph.py: error: unrecognized arguments: --names old_round\n",
           validation_id=_validation("graph-2"), validation_type="behavior_demo", trusted_validation_outcome="failed")
    w.tool(CODER, T1, _tool(T1, 4), "cat ledgerkit/compat/__init__.py", start=22.8, end=23.1,
           exit_code=1, output="cat: ledgerkit/compat/__init__.py: No such file or directory\n")
    w.skipped(33, before=22370, projected=21815, failures=2, summarized=3, retained=2)
    w.say(CODER, T1, "coder-2", "compat is a plain module, and the usage line offers --csv; writing the edges with names "
          "to deps.csv.", 35)
    w.tool(CODER, T1, _tool(T1, 5), "python3 tools/import_graph.py ledgerkit --csv deps.csv; wc -l deps.csv; head -n 3 deps.csv",
           start=36.4, end=37.5, output="57 deps.csv\nimporter,imported,name\nledgerkit.cli,ledgerkit.config,load\n",
           changed_files=["deps.csv"], changed_files_count=1,
           validation_id=_validation("graph-3"), validation_type="behavior_demo", trusted_validation_outcome="passed")
    w.compacted(49, 1, before=38640, after=9720, summarized=5, retained=2, chars=3460)
    w.tool(CODER, T1, _tool(T1, 6), "cat deps.csv | grep -c ',ledgerkit.compat,'", start=52.3, end=52.6,
           output="9\n", changed_files=["deps.csv"], changed_files_count=1)
    w.compacted(64, 2, before=27390, after=8860, summarized=4, retained=2, chars=3185)
    # A Write-tool edit of GOAL_MAP.md: the trace lists only the workspace diff so far.
    w.file_change(CODER, T1, _tool(T1, 7), ["GOAL_MAP.md", "deps.csv"], start=69, end=69.4)
    w.actions.append("file change completed: 1 changes")
    w.tool(CODER, T1, _tool(T1, 8), "grep -w old_round deps.csv | cut -d, -f1", start=69.6, end=69.9,
           output="ledgerkit.invoice\nledgerkit.tax\nledgerkit.report.totals\n",
           changed_files=["GOAL_MAP.md", "deps.csv"], changed_files_count=2)
    w.compacted(82, 3, before=31745, after=9310, summarized=6, retained=2, chars=3370)
    w.say(CODER, T1, "coder-3", "Three modules name old_round directly; adding them to the goal map, then looking for star "
          "imports of compat.", 87)
    w.tool(CODER, T1, _tool(T1, 9), "printf '%s\\n' '- [x] Direct importers: invoice, tax, report.totals' >> GOAL_MAP.md; "
           "grep -rn 'from ledgerkit.compat import \\*' ledgerkit",
           start=88.2, end=88.6, output="ledgerkit/report/__init__.py:3:from ledgerkit.compat import *\n",
           changed_files=["GOAL_MAP.md", "deps.csv"], changed_files_count=2)
    w.compacted(101, 4, before=29860, after=9145, summarized=5, retained=2, chars=3290)
    w.say(CODER, T1, "coder-4", "The report package star-imports compat, so it picks up old_round as well: four importers.", 103)
    w.tool(CODER, T1, _tool(T1, 10),
           f"printf '%s\\n' '{CHANGELOG_NOTE}' >> CHANGELOG.md; "
           "printf '%s\\n' '- [x] Star import: report/__init__.py' >> GOAL_MAP.md; "
           "tail -n 1 CHANGELOG.md",
           start=104, end=104.4, output=CHANGELOG_NOTE + "\n",
           changed_files=["CHANGELOG.md", "GOAL_MAP.md", "deps.csv"], changed_files_count=3)
    w.compacted(117, 5, before=23415, after=2735, summarized=6, retained=1, chars=2045)
    w.say(CODER, T1, "coder-5", "Step 1 is done: GOAL_MAP.md lists the four importers and CHANGELOG.md notes them.", 119)
    w.event("turn/completed", thread=CODER, turn=T1)
    w.supervisor("goal/auto_next", reason="successful coder turn continued without a readiness marker")

    # 02:00 turn 2: the deprecation helper
    w.at(120)
    w.event("turn/started", thread=CODER, turn=T2)
    w.tool(CODER, T2, _tool(T2, 1), "tail -n 4 TASK.md; tail -n 1 CHANGELOG.md; nl GOAL_MAP.md; ls tests",
           start=123, end=123.3, output=CHANGELOG_NOTE + "\n     1\t# Goal map\n__init__.py\ntest_invoice.py\n",
           changed_files=CHANGED[:3], changed_files_count=3)
    w.tool(CODER, T2, _tool(T2, 2), HELPER, start=127, end=128.4, output="..  [100%]\n2 passed in 0.06s\n",
           changed_files=CHANGED, changed_files_count=5, changed_lines=27, diff_additions=26, diff_deletions=1,
           validation_id=_validation("pytest-1"), validation_type="behavior_demo", trusted_validation_outcome="passed")
    ready = w.say(CODER, T2, "coder-ready", "GOAL_MAP.md lists the four old_round importers and warn_deprecated() is "
                  "tested (2 passed)\n\nBELLO_READY_FOR_REVIEW", 131)
    w.event("turn/completed", thread=CODER, turn=T2)

    # 02:12 completion review (no activity log: it is recorded only when it ends)
    w.at(132)
    review_wake = w.event("thread/started", thread=REVIEW)
    w.event("turn/started", thread=REVIEW, turn=RV)
    w.tool(REVIEW, RV, _tool(RV, 1), "python3 -m pytest -q tests/test_deprecation.py; grep -cw old_round deps.csv",
           start=135, end=136.3, trace=False, output="..  [100%]\n2 passed in 0.07s\n3\n")
    w.say(REVIEW, RV, "review-1", "deps.csv has three direct importers and the star import adds a fourth, as GOAL_MAP.md "
          "says; both deprecation tests pass.", 147)
    w.event("turn/completed", thread=REVIEW, turn=RV)
    w.at(147.2)
    reason = ("GOAL_MAP.md names invoice, tax and report.totals, which import old_round directly, and report/__init__.py, "
              "which star-imports compat. warn_deprecated() warns once per name and names the replacement; pytest "
              "reports 2 passed.")
    decision = CompletionReviewDecision(
        decision="accept", reason=reason, message_to_coder=None, persistent_decision=None,
        progress_update="Readiness accepted; importers listed and the warning helper tested.", clear_handoff=False,
        display_message=None, handoff=None, wake_sequence=review_wake, generation=0,
        decision_artifact=CompletionDecisionArtifact(
            current_state="Four importers listed; ledgerkit/deprecation.py covered by 2 passing tests."),
        files_reviewed=[ReviewedFile(path="ledgerkit/deprecation.py", reason="new helper", kind="source", inspected=True)],
        behavior_surface=[BehaviorSurfaceItem(category="GOAL_MAP.md lists every module that imports old_round"),
                          BehaviorSurfaceItem(category="warn_deprecated() warns only once per name")])
    summary = "Coder provided exact readiness marker; running configured final reviews."
    w.wake("completion_review", review_wake, REVIEW, decision.model_dump(mode="json"), SupervisorWakePacket(
        wake_sequence=review_wake, latest_event_sequence=w.seq, generation=0, restart_count=0, task_path="TASK.md",
        task_contents=TASK, goal=True, current_summary=summary, coder_thread_id=CODER,
        last_readiness_marker_sequence=ready, completion_attempt_count=0, completion_payload_mode="full",
        completion_review_thread_id=REVIEW).model_dump(mode="json"), turn=RV)
    w.log({"type": "completion_review_anchor", "decision": "accept", "wake_sequence": review_wake, "generation": 0,
           "reason": reason, "packet_mode": "full", "packet_since_sequence": None, "changed_files": CHANGED,
           "validation_ids": w.validations})
    # Bello audits the wake before it records the accept.
    w.at(147.21)
    w.supervisor("completion/accept", decision="accept", reason=reason)
    w.at(148)
    w.event("thread/closed", thread=REVIEW)
    w.log({"type": "coder_snapshot_patch_applied", "applied": True, "changed_paths": CHANGED,
           "ignored_paths": [".pytest_cache/v/cache/nodeids"], "patch_bytes": 47318,
           "original_root": PROJECT, "snapshot_root": SNAPSHOT})

    # Engine files: the thread journal, the Claude Code transcript and the command sessions.
    w.thread_journal(RUNTIME, "runtime", WATCH_MODEL, PROBE_CWD, last_turn=RT, closed=True,
                     sandbox="read-only", approval="never")
    w.thread_journal(CODER, "coder", CODER_MODEL, CWD, last_turn=T2, closed=False, sandbox="workspace-write",
                     approval="on-request")
    w.thread_journal(REVIEW, "completion_review", REVIEW_MODEL, REVIEW_CWD, last_turn=RV, closed=True,
                     sandbox="workspace-write", approval="never")
    w.transcript(RUNTIME, WATCH_MODEL, PROBE_CWD, [(RT, _usage(4125, 3370, 187))], closed=True, nnfc=False)
    w.transcript(CODER, CODER_MODEL, CWD, [(T1, _usage(162435, 61870, 8415)), (T2, _usage(3155, 17240, 912))],
                 closed=False, nnfc=True, generation=5)
    w.transcript(REVIEW, REVIEW_MODEL, REVIEW_CWD, [(RV, _usage(12680, 22315, 846))], closed=True, nnfc=True)
    w.finish()

    # Markdown state, health, metrics, checkpoint, final report and config as the run left them.
    store = w.store
    (w.project_files / "GOAL_MAP.md").write_text(GOAL_MAP, encoding="utf-8")
    (w.project_files / "CHANGELOG.md").write_text("# Changelog\n\n" + CHANGELOG_NOTE + "\n", encoding="utf-8")
    store.append_text_locked(PROGRESS, "- Readiness accepted; importers listed and the warning helper tested.\n"
                             "- Applied accepted coder snapshot patch to real workspace (5 paths; ignored 1 generated "
                             "artifact paths).\n")
    assert store.read_text(DECISIONS).startswith("# Decisions")
    store.write_text_locked(LAST_ACTION, "\n".join(w.actions[-10:]) + "\n")
    store.atomic_write_json(store.path(HEALTH), HealthState(last_progress_sequence=w.seq - 2))
    store.update_runtime_metrics(lambda _: {
        "completion_accept_total": 1, "runtime_events_total": len(w.actions), "runtime_skipped_noop_total": len(w.actions),
        "runtime_trigger_reason_counts": {}, "supervisor_decision_counts": {"completion": {"accept": 1}}})
    result = f"accepted by completion_review: {reason}"
    w.at(148.3)
    store.write_run_checkpoint({
        "version": 1, "phase": "terminal", "state": "terminal", "status": "complete", "generation": 0,
        "coder_thread_id": CODER, "active_coder_turn_id": None, "adversary_run_count": 0, "completion_return_count": 0,
        "accepted_completion_decision": decision.model_dump(mode="json"), "detail": result,
        "active_review": {"completion_review": True, "summary": summary, "triggering_item_id": None},
        "last_applied_supervisor_sequence": review_wake, "last_event_sequence": w.seq, "revision_coder_active": False,
        "transport_recovery_total": 0, "updated_at": w.iso(), "workspace_path": SNAPSHOT})
    store.write_final_report(FinalReport(
        task_path=PROJECT + "/TASK.md", status="complete", result=result, files_changed=CHANGED,
        validations=[f"{vid}: behavior_demo" for vid in w.validations], completion_review_accepted=True,
        diff_summary="5 files changed, 1 generated artifact ignored"))
    store.archive_completed_run(w.project_files / "TASK.md")
    store.update_bello_config(lambda cfg: cfg.model_copy(update={
        "status": BelloStatus.COMPLETE, "last_event_sequence": w.seq, "last_applied_supervisor_sequence": review_wake,
        "last_validation_sequence": ready - 1}))
    return root


if __name__ == "__main__":
    print(write_run(Path(sys.argv[1])))
