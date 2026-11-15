"""With the activity log on, model inputs and recovery data stay byte-for-byte the same.

The same scenario runs twice in the same directory, once with the UI-only
activity log armed and once without it. Everything a model or recovery reads
is compared byte for byte: ``events.jsonl`` (its tail is pasted into runtime
prompts), the runtime trace, ``log.jsonl``, the wake audit with its packets,
the exact prompt text sent to the reviewer, the recent-events window, and the
digests of the files bound into the recovery record.
"""
from __future__ import annotations

import datetime as real_datetime
import json
import shutil
from pathlib import Path

import pytest

import supervisor.controller as controller_module
import supervisor.schemas.models as models_module
import supervisor.supervisor_agent as supervisor_agent_module
from supervisor.activity import ActivityLog, iter_records
from supervisor.appserver import AppServerMessage
from supervisor.controller_recovery import _STATE_FILES
from supervisor.schemas import SupervisorDecision, SupervisorDecisionKind
from supervisor.state import ACTIVITY, EVENTS, LOG, RUNTIME_TRACE, SUPERVISOR_WAKES, StateStore
from supervisor.supervisor_agent import StatelessSupervisorAgent
from tests.support.controller import _runtime_controller

FIXED = real_datetime.datetime(2026, 11, 15, 12, 0, 0, tzinfo=real_datetime.timezone.utc)


class _FrozenDatetime(real_datetime.datetime):
    @classmethod
    def now(cls, tz=None):  # noqa: D401 - mirrors datetime.now
        return FIXED if tz is not None else FIXED.replace(tzinfo=None)


class _ReviewerClient:
    """Answers every reviewer turn with one structured decision and keeps the prompts."""

    def __init__(self, decision: SupervisorDecision) -> None:
        self.decision = decision
        self.prompts: list[str] = []
        self.threads = 0

    async def thread_start(self, params, *, timeout):
        self.threads += 1
        return {"thread": {"id": f"runtime-thread-{self.threads}"}}

    async def turn_start(self, params, *, timeout):
        self.prompts.append(params["input"][0]["text"])
        payload = self.decision.model_copy(update={"wake_sequence": None, "generation": None}).model_dump(mode="json")
        return {"turn": {"id": f"turn-{len(self.prompts)}", "status": "completed",
                         "items": [{"type": "agentMessage", "text": json.dumps(payload)}]}}

    async def thread_turns_list(self, thread_id, *, limit, items_view, timeout):
        return {"data": []}

    async def thread_archive(self, thread_id, *, timeout):
        return {}

    async def thread_unsubscribe(self, thread_id, *, timeout=None):
        return {}


def _notifications() -> list[dict]:
    coder = "thread"
    return [
        {"method": "thread/started", "params": {"threadId": coder, "thread": {"id": coder, "model": "openai-codex/gpt-5.6-sol",
                                                                            "reasoningEffort": "high", "parentThreadId": None}}},
        {"method": "turn/started", "params": {"threadId": coder, "turnId": "turn-a", "turn": {"id": "turn-a", "status": "inProgress"}}},
        {"method": "item/completed", "params": {"threadId": coder, "turnId": "turn-a", "item": {
            "id": "msg-1", "type": "agentMessage", "text": "I will read TASK.md, then write the formatter and run the tests."}}},
        {"method": "item/started", "params": {"threadId": coder, "turnId": "turn-a", "item": {
            "id": "cmd-1", "type": "commandExecution", "command": "/bin/zsh -lc 'npm test'", "cwd": "/w", "status": "inProgress"}}},
        {"method": "item/commandExecution/outputDelta", "params": {"threadId": coder, "turnId": "turn-a", "itemId": "cmd-1",
                                                                   "delta": "1 failing\n"}},
        {"method": "item/completed", "params": {"threadId": coder, "turnId": "turn-a", "itemId": "cmd-1", "item": {
            "id": "cmd-1", "type": "commandExecution", "command": "/bin/zsh -lc 'npm test'", "cwd": "/w",
            "status": "failed", "exitCode": 1, "durationMs": 2100, "aggregatedOutput": "6 passing\n2 failing\n"}}},
        {"method": "thread/tokenUsage/updated", "params": {"threadId": coder, "turnId": "turn-a", "tokenUsage": {
            "total": {"inputTokens": 12000, "cachedInputTokens": 9000, "outputTokens": 800, "totalTokens": 12800},
            "last": {"inputTokens": 11000, "outputTokens": 300}, "modelContextWindow": 272000}}},
        {"method": "account/rateLimits/updated", "params": {"rateLimits": {"primary": {"usedPercent": 31.0, "windowDurationMins": 300}}}},
        {"method": "turn/plan/updated", "params": {"threadId": coder, "turnId": "turn-a", "explanation": "fix tests",
                                                   "plan": [{"step": "fix padding", "status": "inProgress"}]}},
        {"method": "item/completed", "params": {"threadId": coder, "turnId": "turn-a", "itemId": "chg-1", "item": {
            "id": "chg-1", "type": "fileChange", "status": "completed",
            "changes": [{"path": "src/format.js", "kind": {"type": "update"}, "diff": "+x\n"}]}}},
        {"method": "item/completed", "params": {"threadId": coder, "turnId": "turn-a", "itemId": "cmd-2", "item": {
            "id": "cmd-2", "type": "commandExecution", "command": "python3 -c 'print(1)'", "exitCode": 0, "status": "completed"}}},
    ]


async def _run_scenario(tmp_path: Path, *, activity_on: bool, decision: SupervisorDecision,
                        monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    shutil.rmtree(tmp_path / ".supervisor", ignore_errors=True)
    monkeypatch.setattr(models_module, "datetime", _FrozenDatetime)
    monkeypatch.setattr(controller_module, "datetime", _FrozenDatetime)
    monkeypatch.setattr(supervisor_agent_module, "datetime", _FrozenDatetime)
    controller, store, _fake = _runtime_controller(tmp_path)
    store.patch_health(lambda health: health.model_copy(update={"restart_count": 100}))
    client = _ReviewerClient(decision)
    controller.supervisor = StatelessSupervisorAgent(
        client, store, controller.task_path, workspace_root=tmp_path,
        on_thread_start=lambda thread_id: controller._bind_reviewer_thread(thread_id, "runtime"),
    )
    if activity_on:
        controller._activity = ActivityLog(store.state_dir / ACTIVITY, enabled=True,
                                           private_filter=lambda value: controller._exposes_review_private_input(value))
        controller._activity.arm(run_id="run-1", mode="fresh", generation=0, first_seq=0)
    for raw in _notifications():
        await controller.handle_notification(AppServerMessage(raw))
        if getattr(controller, "_supervisor_task", None) is not None:
            await controller._supervisor_task
    files = {name: (store.path(name).read_bytes() if store.path(name).exists() else b"")
             for name in (EVENTS, RUNTIME_TRACE, LOG, SUPERVISOR_WAKES, "config.json", "HEALTH.json",
                          "PROGRESS.md", "DECISIONS.md", "LAST_ACTION.md", "HANDOFF.md")}
    return {
        "files": files,
        "prompts": list(client.prompts),
        "recent_events": json.dumps(store.read_recent_events(40), sort_keys=True),
        "recovery_digests": {name: store.content_digest(name) for name in _STATE_FILES},
        "activity": (store.path(ACTIVITY).read_text(encoding="utf-8") if store.path(ACTIVITY).exists() else ""),
    }


@pytest.mark.parametrize("decision_kind", [SupervisorDecisionKind.NOOP, SupervisorDecisionKind.INTERVENE])
async def test_model_inputs_and_recovery_data_are_byte_identical_with_the_activity_log(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision_kind) -> None:
    decision = SupervisorDecision(
        decision=decision_kind, reason="observed",
        message_to_coder="Inspect the two failing assertions." if decision_kind == SupervisorDecisionKind.INTERVENE else None,
    )
    off = await _run_scenario(tmp_path, activity_on=False, decision=decision, monkeypatch=monkeypatch)
    on = await _run_scenario(tmp_path, activity_on=True, decision=decision, monkeypatch=monkeypatch)

    # The scenario really woke the reviewer and produced model input.
    assert off["prompts"], "the scenario must reach a real runtime review"
    assert off["files"][SUPERVISOR_WAKES], "the wake audit (packets) must be written"
    for name, data in off["files"].items():
        assert on["files"][name] == data, f"{name} changed when the activity log was on"
    assert on["prompts"] == off["prompts"]
    assert on["recent_events"] == off["recent_events"]
    assert on["recovery_digests"] == off["recovery_digests"]
    assert off["activity"] == ""

    # And the activity log carried the content events.jsonl does not.
    records = list(iter_records(on["activity"].splitlines()))
    kinds = [record["kind"] for record in records]
    assert kinds[0] == "run.meta"
    commands = [r for r in records if r["kind"] == "item" and r.get("type") == "commandExecution" and r.get("phase") == "completed"]
    assert commands[0]["command"] == "/bin/zsh -lc 'npm test'" and commands[0]["exit"] == 1
    events = [json.loads(line) for line in off["files"][EVENTS].decode().splitlines()]
    by_item = {event["item_id"]: event["sequence"] for event in events if event["event_type"] == "item/completed" and event["item_id"]}
    assert commands[0]["seq"] == by_item["cmd-1"], "activity records point at the matching events.jsonl sequence"
    assert any(r["kind"] == "usage" and r["context"] == 11300 for r in records)
    assert any(r["kind"] == "plan" for r in records)
    reviews = [r for r in records if r["kind"] == "review" and r["use_case"] == "runtime"]
    assert [r["phase"] for r in reviews] == ["started", "finished"]
    assert reviews[1]["decision"] == decision_kind.value
    assert any(r["kind"] == "bind" and r["role"] == "runtime" for r in records)
    # Nothing new reached events.jsonl: item payloads stay skeletons.
    assert all(event["payload"] == {} for event in events if event["event_type"] in {"item/completed", "item/started",
                                                                                  "thread/tokenUsage/updated", "turn/plan/updated"})


async def test_private_plan_reads_never_reach_the_activity_log(tmp_path: Path) -> None:
    """Same scenario as the existing plan-privacy test, with the activity log on."""
    from tests.support.controller import _runtime_controller_with_plan

    sentinel = "PRIVATE_PLAN_SENTINEL_42"
    controller, store, _fake, snapshot, plan = _runtime_controller_with_plan(tmp_path, f"{sentinel}\npytest -q\n")
    controller._activity = ActivityLog(store.state_dir / ACTIVITY, enabled=True,
                                       private_filter=lambda value: controller._exposes_review_private_input(value))
    controller._activity.arm(run_id="run-1", mode="fresh", generation=0, first_seq=0)
    try:
        await controller.handle_notification(AppServerMessage({"method": "item/started", "params": {
            "threadId": "thread", "turnId": "turn", "itemId": "cmd-read-plan", "item": {
                "id": "cmd-read-plan", "type": "commandExecution", "command": f"cat {snapshot.plan_path}",
                "cwd": str(snapshot.snapshot_root), "status": "inProgress"}}}))
        await controller.handle_notification(AppServerMessage({"method": "item/completed", "params": {
            "threadId": "thread", "turnId": "turn", "itemId": "cmd-read-plan", "item": {
                "id": "cmd-read-plan", "type": "commandExecution", "command": f"cat {snapshot.plan_path}",
                "cwd": str(snapshot.snapshot_root), "exitCode": 0, "status": "completed",
                "aggregatedOutput": f"{sentinel}\npytest -q\n"}}}))
        if controller._supervisor_task is not None:
            await controller._supervisor_task
        forbidden = (sentinel.encode(), str(snapshot.plan_path).encode(), str(plan.resolve()).encode())
        activity_bytes = store.path(ACTIVITY).read_bytes()
        assert all(marker not in activity_bytes for marker in forbidden)
        records = [r for r in iter_records(activity_bytes.decode().splitlines()) if r.get("item") == "cmd-read-plan"]
        assert [r["phase"] for r in records] == ["started", "completed"]
        assert all(r["redacted"] is True for r in records)
        assert records[1]["exit"] == 0
        for state_path in store.state_dir.rglob("*"):
            if state_path.is_file():
                payload = state_path.read_bytes()
                assert all(marker not in payload for marker in forbidden)
    finally:
        snapshot.cleanup()


def test_resume_keeps_the_activity_log_and_a_fresh_run_clears_it(tmp_path: Path) -> None:
    from supervisor.schemas import BelloConfig

    task = tmp_path / "TASK.md"
    task.write_text("# Task", encoding="utf-8")
    store = StateStore(tmp_path)
    config = BelloConfig(project_root=str(tmp_path), task_path=str(task))
    store.initialize_bello(config, mode="fresh")
    store.path(ACTIVITY).write_text('{"v":1,"kind":"run.meta"}\n', encoding="utf-8")
    store.initialize_bello(config, mode="resume")
    assert store.path(ACTIVITY).read_text(encoding="utf-8") == '{"v":1,"kind":"run.meta"}\n'
    store.initialize_bello(config, mode="fresh")
    assert not store.path(ACTIVITY).exists()
