"""One readiness reminder per idle episode after a no-marker coder turn end; no provider/model calls."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from supervisor.appserver import AppServerError, AppServerMessage
from supervisor.controller import NO_MARKER_IDLE_NUDGE, NO_MARKER_TURN_END_NUDGE, BelloController, ControllerEvent
from supervisor.controller_recovery import DurableRun, RecoveryBlocked, RunOwner
from supervisor.schemas import AppEventSource, BelloStatus, CheapRuntimeDecision, CoderMessage, SupervisorDecisionKind
from supervisor.state import EVENTS, LOG
from supervisor.tui import UserCommand
from tests.support.controller import _CheapRuntimeNoopReviewer, _FakeTUI, _runtime_controller

REMINDER_LINE = ("SUPERVISOR", "coder turn ended without the readiness marker; sent one reminder")


class _Coder:
    thread_id = "thread"

    def __init__(self, store):
        self.store = store
        self.active_turn_id = "turn-1"
        self.messages: list[str] = []
        self.on_message = None
        self.gate: asyncio.Event | None = None  # holds turn/start in flight
        self.entered = asyncio.Event()

    def mark_turn_completed(self, turn_id):
        if self.active_turn_id == turn_id:
            self.active_turn_id = None
            self.store.update_bello_config(lambda cfg: cfg.model_copy(update={"active_coder_turn_id": None}))

    async def steer_or_start(self, message):
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        self.messages.append(message)
        if not self.active_turn_id:
            turn_id = f"turn-{len(self.messages) + 1}"
            self.active_turn_id = turn_id
            self.store.update_bello_config(lambda cfg: cfg.model_copy(update={"active_coder_turn_id": turn_id}))
        if self.on_message is not None:
            self.on_message(message)
        return self.active_turn_id


@pytest.fixture
def run(tmp_path, monkeypatch):
    controller, store, reviewer = _runtime_controller(tmp_path)
    store.update_bello_config(lambda cfg: cfg.model_copy(update={
        "status": BelloStatus.RUNNING, "active_coder_turn_id": "turn-1",
    }))
    controller.coder = _Coder(store)
    controller._generation_has_coder_turn = True
    controller._current_turn_action_count = 1
    monkeypatch.setattr(controller, "_track_subagent_notification", AsyncMock())
    return controller, store, reviewer


def _completed(turn_id="turn-1", status="completed"):
    return AppServerMessage({"method": "turn/completed", "params": {
        "threadId": "thread", "turn": {"id": turn_id, "status": status, "items": []},
    }})


def _closed(thread_id):
    return ControllerEvent(kind="notification", message=AppServerMessage({
        "method": "thread/closed", "params": {"threadId": thread_id},
    }))


def _runtime_off(store):
    store.update_bello_config(lambda cfg: cfg.model_copy(update={"runtime_enabled": False}))


async def _run_event_loop_until_reminder(controller):
    # The reminder's delivery queues a shutdown, so the loop stops right after it.
    def stop_after_reminder(message):
        if message == NO_MARKER_TURN_END_NUDGE:
            controller.event_queue.put_nowait(ControllerEvent(kind="shutdown"))
    controller.coder.on_message = stop_after_reminder
    # No 60-second guard tick is due during this loop: only the retry after handled events can send it.
    controller._last_active_guard_tick = time.monotonic()
    await asyncio.wait_for(controller.event_loop(), timeout=5)


@pytest.mark.parametrize("path", ["runtime_off", "zero_action_turn"])
async def test_idle_no_marker_turn_end_gets_one_reminder_right_away(run, path):
    controller, store, reviewer = run
    if path == "runtime_off":
        _runtime_off(store)
    else:
        controller._current_turn_action_count = 0
    await controller.handle_notification(_completed())
    assert controller.coder.messages == [NO_MARKER_TURN_END_NUDGE]
    assert controller._supervisor_task is None and reviewer.runtime_packets == []
    assert REMINDER_LINE in controller.tui.messages
    assert controller.no_marker_idle_nudge_count == 1
    events = [json.loads(line) for line in store.path(EVENTS).read_text(encoding="utf-8").splitlines()]
    assert [row["event_type"] for row in events].count("completion/no_marker_nudge") == 1
    log = [json.loads(line) for line in store.path(LOG).read_text(encoding="utf-8").splitlines()]
    assert [row["type"] for row in log].count("no_marker_nudge") == 1
    # Later guard ticks and the retry after handled events do not repeat it.
    await controller._handle_controller_idle_guard()
    await controller._resume_no_marker_nudge()
    assert controller.coder.messages == [NO_MARKER_TURN_END_NUDGE]


@pytest.mark.parametrize("cheap_runtime", [False, True])
async def test_runtime_noop_is_followed_by_the_reminder_at_once(run, cheap_runtime):
    controller, _, reviewer = run
    cheap = _CheapRuntimeNoopReviewer()
    if cheap_runtime:
        controller.runtime_triage_reviewer = cheap
        controller.runtime_triage_config = SimpleNamespace(model=cheap.model)
    await controller.handle_notification(_completed())
    # The runtime check runs first; nothing reaches the coder before its verdict.
    assert controller.coder.messages == []
    await controller._supervisor_task
    assert len(cheap.calls) == int(cheap_runtime)
    assert len(reviewer.runtime_packets) == int(not cheap_runtime)
    assert controller.coder.messages == [NO_MARKER_TURN_END_NUDGE]


async def test_queued_reviewer_thread_closed_does_not_delay_the_reminder(run):
    # M41: the reviewer's own thread/closed is still queued when its noop resumes the idle coder.
    controller, _, reviewer = run
    reviewer.runtime_thread_id = "runtime-reviewer"
    reviewer.before_runtime_decision = lambda: controller.event_queue.put_nowait(_closed("runtime-reviewer"))
    await controller.handle_notification(_completed())
    await controller._supervisor_task
    assert controller.coder.messages == [NO_MARKER_TURN_END_NUDGE]
    assert controller.event_queue.qsize() == 1


async def test_unknown_thread_notice_after_triage_noop_releases_reminder_when_handled(run):
    controller, _, _ = run
    cheap = _CheapRuntimeNoopReviewer()

    async def review(packet):
        cheap.calls.append(packet)
        controller.event_queue.put_nowait(_closed("triage-thread"))
        return CheapRuntimeDecision(decision="noop", reason_code="routine_progress")

    cheap.review = review
    controller.runtime_triage_reviewer = cheap
    controller.runtime_triage_config = SimpleNamespace(model=cheap.model)
    await controller.handle_notification(_completed())
    await controller._supervisor_task
    assert controller.coder.messages == []
    # Not the 60-second tick: the event loop retries right after handling the notice.
    await _run_event_loop_until_reminder(controller)
    assert controller.coder.messages == [NO_MARKER_TURN_END_NUDGE]


async def test_unregistered_thread_activity_during_triage_still_ends_with_the_reminder(run):
    # M05: triage thread events journaled during the review make the noop's own idle
    # resume stand down; the end of the review sends the reminder, with no further event.
    controller, _, _ = run
    cheap = _CheapRuntimeNoopReviewer()

    async def review(packet):
        cheap.calls.append(packet)
        controller._append_event(AppEventSource.APP_SERVER, "thread/started", thread_id="triage-thread")
        return CheapRuntimeDecision(decision="noop", reason_code="routine_progress")

    cheap.review = review
    controller.runtime_triage_reviewer = cheap
    controller.runtime_triage_config = SimpleNamespace(model=cheap.model)
    await controller.handle_notification(_completed())
    await controller._supervisor_task
    assert controller.coder.messages == [NO_MARKER_TURN_END_NUDGE]


async def test_queued_coder_event_still_blocks_the_reminder_until_handled(run):
    controller, store, _ = run
    _runtime_off(store)
    controller.event_queue.put_nowait(ControllerEvent(kind="notification", message=AppServerMessage({
        "method": "item/completed", "params": {"threadId": "thread", "turnId": "turn-1",
                                               "item": {"id": "m", "type": "agentMessage", "text": "Late output."}},
    })))
    await controller.handle_notification(_completed())
    assert controller.coder.messages == []
    await _run_event_loop_until_reminder(controller)
    assert controller.coder.messages == [NO_MARKER_TURN_END_NUDGE]


async def test_reply_without_marker_keeps_the_40_minute_review(run, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr("supervisor.controller.time.monotonic", lambda: clock[0])
    controller, store, reviewer = run
    _runtime_off(store)
    await controller.handle_notification(_completed("turn-1"))
    assert controller.coder.messages == [NO_MARKER_TURN_END_NUDGE]
    await controller.handle_notification(_completed("turn-2"))
    await controller._handle_controller_idle_guard()
    assert controller.coder.messages == [NO_MARKER_TURN_END_NUDGE]
    clock[0] = 2399
    await controller._handle_controller_idle_guard()
    assert controller._supervisor_task is None
    clock[0] = 2400
    await controller._handle_controller_idle_guard()
    await controller._supervisor_task
    assert len(reviewer.completion_packets) == 1
    assert controller.coder.messages.count(NO_MARKER_TURN_END_NUDGE) == 1


async def test_reply_without_marker_keeps_the_review_off_steer(run):
    controller, store, reviewer = run
    controller.adversary_enabled = False
    _runtime_off(store)
    store.update_bello_config(lambda cfg: cfg.model_copy(update={"completion_review_enabled": False}))
    await controller.handle_notification(_completed("turn-1"))
    await controller.handle_notification(_completed("turn-2"))
    assert controller.coder.messages == [NO_MARKER_TURN_END_NUDGE, NO_MARKER_IDLE_NUDGE]
    assert reviewer.completion_packets == []


async def test_runtime_intervention_replaces_the_reminder_and_starts_a_new_episode(run):
    controller, _, reviewer = run
    reviewer.runtime_decision_kind = SupervisorDecisionKind.INTERVENE
    await controller.handle_notification(_completed("turn-1"))
    await controller._supervisor_task
    assert controller.coder.messages == ["Run a task-relevant behavioral validation."]
    await controller._handle_controller_idle_guard()
    assert NO_MARKER_TURN_END_NUDGE not in controller.coder.messages
    reviewer.runtime_decision_kind = SupervisorDecisionKind.NOOP
    await controller.handle_notification(_completed("turn-2"))
    await controller._supervisor_task
    assert controller.coder.messages[-1] == NO_MARKER_TURN_END_NUDGE
    assert controller.coder.messages.count(NO_MARKER_TURN_END_NUDGE) == 1


@pytest.mark.parametrize("blocker", ["approval", "persisted_request", "child"])
async def test_blocked_reminder_is_sent_once_when_the_blocker_clears(run, blocker, monkeypatch):
    controller, store, _ = run
    _runtime_off(store)
    children = []
    if blocker == "approval":
        controller.pending_approvals["approval"] = SimpleNamespace()
    elif blocker == "persisted_request":
        store.update_bello_config(lambda cfg: cfg.model_copy(update={"pending_server_request_ids": ["request"]}))
    else:
        children.append(SimpleNamespace(thread_id="child"))
        monkeypatch.setattr(controller, "_active_coder_subagents", lambda: children)
    await controller.handle_notification(_completed())
    await controller._handle_controller_idle_guard()
    assert controller.coder.messages == []
    controller.pending_approvals.clear()
    children.clear()
    store.update_bello_config(lambda cfg: cfg.model_copy(update={"pending_server_request_ids": []}))
    await controller._handle_controller_idle_guard()
    await controller._resume_no_marker_nudge()
    assert controller.coder.messages == [NO_MARKER_TURN_END_NUDGE]


async def test_runtime_pause_holds_the_reminder_until_resume(run, monkeypatch):
    # M23: the runtime paused the run on a quota notice right after the no-marker turn end.
    controller, store, reviewer = run
    for name in ("_wait_for_revision_switch", "_wait_for_coder_activity", "_quiesce_coder_tree",
                 "_resolve_pending_approvals", "_close_completion_review_session"):
        monkeypatch.setattr(controller, name, AsyncMock())
    reviewer.runtime_decision_kind = SupervisorDecisionKind.PAUSE
    await controller.handle_notification(_completed())
    await controller._supervisor_task
    assert controller.paused and store.get_bello_config().status == BelloStatus.PAUSED
    await controller._handle_controller_idle_guard()
    await controller._resume_no_marker_nudge()
    assert controller.coder.messages == []
    controller.tui.input_queue.put_nowait(UserCommand(text="/resume"))
    await _run_event_loop_until_reminder(controller)
    assert controller.coder.messages == [NO_MARKER_TURN_END_NUDGE]


async def test_goal_mode_keeps_its_own_continuation(run):
    controller, store, _ = run
    store.update_bello_config(lambda cfg: cfg.model_copy(update={"goal": True}))
    await controller.handle_notification(_completed())
    await controller._handle_controller_idle_guard()
    assert len(controller.coder.messages) == 1
    assert "Continue toward the original Goal" in controller.coder.messages[0]
    assert getattr(controller, "_no_marker_nudge_pending", None) is None


async def test_duplicate_or_replayed_turn_end_sends_one_reminder(run):
    controller, store, _ = run
    _runtime_off(store)
    await controller.handle_notification(_completed())
    await controller.handle_notification(_completed())
    await controller._handle_coder_turn_completed(item_id=None)
    controller.coder.mark_turn_completed(controller.coder.active_turn_id)
    await controller._handle_coder_turn_completed(item_id=None)
    assert controller.coder.messages.count(NO_MARKER_TURN_END_NUDGE) == 1


async def test_marker_after_the_reminder_proceeds_to_completion_review(run):
    controller, store, reviewer = run
    _runtime_off(store)
    await controller.handle_notification(_completed("turn-1"))
    assert controller.coder.messages == [NO_MARKER_TURN_END_NUDGE]
    controller.last_coder_message = CoderMessage(text="Summary: done.\nBELLO_READY_FOR_REVIEW", sequence=40)
    await controller.handle_notification(_completed("turn-2"))
    await controller._supervisor_task
    assert len(reviewer.completion_packets) == 1
    # The final report keeps the reminder after the marker was accepted.
    assert controller.no_marker_idle_nudge_count == 1
    assert reviewer.completion_packets[0].no_marker_idle_nudge_count == 1
    assert controller.coder.messages.count(NO_MARKER_TURN_END_NUDGE) == 1


@pytest.mark.parametrize("transport_error_pending", [False, True])
async def test_reminder_rpc_failure_in_the_event_loop_is_handled_like_an_event(run, monkeypatch, transport_error_pending):
    controller, _, _ = run

    async def broken(**_):
        raise AppServerError("transport closed")

    failures: list[str] = []

    async def fail_provider(reason):
        failures.append(reason)

    monkeypatch.setattr(controller, "_resume_no_marker_nudge", broken)
    monkeypatch.setattr(controller, "fail_provider", fail_provider)
    controller._no_marker_nudge_pending = (0, "thread", id(controller.coder), 0)
    controller._transport_error_pending = transport_error_pending
    controller.event_queue.put_nowait(ControllerEvent(kind="shutdown"))
    controller._last_active_guard_tick = time.monotonic()
    await asyncio.wait_for(controller.event_loop(), timeout=5)
    # A pending transport error is recovered by its own handler; otherwise the run fails as for an event.
    assert len(failures) == int(not transport_error_pending)
    assert all("readiness reminder" in reason for reason in failures)


def _triage_with_unregistered_thread_activity(controller):
    # M05: the triage thread's own events make the noop's idle resume stand down,
    # so the reminder goes out at the end of the review loop.
    cheap = _CheapRuntimeNoopReviewer()

    async def review(packet):
        cheap.calls.append(packet)
        controller._append_event(AppEventSource.APP_SERVER, "thread/started", thread_id="triage-thread")
        return CheapRuntimeDecision(decision="noop", reason_code="routine_progress")

    cheap.review = review
    controller.runtime_triage_reviewer = cheap
    controller.runtime_triage_config = SimpleNamespace(model=cheap.model)


async def test_message_typed_while_the_end_of_review_reminder_goes_out_is_still_reviewed(run):
    controller, _, reviewer = run
    _triage_with_unregistered_thread_activity(controller)
    controller.coder.gate = asyncio.Event()
    await controller.handle_notification(_completed())
    task = controller._supervisor_task
    await asyncio.wait_for(controller.coder.entered.wait(), timeout=5)
    # The user types while the reminder's turn/start is in flight.
    await controller.handle_user_command(UserCommand(text="Please also update the README."))
    controller.coder.gate.set()
    await asyncio.wait_for(task, timeout=5)
    assert controller.coder.messages[0] == NO_MARKER_TURN_END_NUDGE
    assert controller._supervisor_next_runtime_summary is None
    assert len(reviewer.runtime_packets) == 1


@pytest.mark.parametrize("completion_review", [False, True])
async def test_message_typed_before_the_reminder_is_claimed_is_reviewed_and_the_reminder_follows(
    run, monkeypatch, completion_review,
):
    controller, store, reviewer = run
    _triage_with_unregistered_thread_activity(controller)
    if not completion_review:
        controller.adversary_enabled = False
        store.update_bello_config(lambda cfg: cfg.model_copy(update={"completion_review_enabled": False}))
    gate, entered, refreshes = asyncio.Event(), asyncio.Event(), []

    async def refresh():
        refreshes.append(1)
        if len(refreshes) == 1:  # the reminder's subagent refresh, before its claim
            entered.set()
            await gate.wait()

    monkeypatch.setattr(controller, "_refresh_coder_subagents", refresh)
    await controller.handle_notification(_completed())
    task = controller._supervisor_task
    await asyncio.wait_for(entered.wait(), timeout=5)
    await controller.handle_user_command(UserCommand(text="Please also update the README."))
    gate.set()
    await asyncio.wait_for(task, timeout=5)
    assert controller._supervisor_next_runtime_summary is None
    assert len(reviewer.runtime_packets) == 1
    assert controller.coder.messages == [NO_MARKER_TURN_END_NUDGE]


class _ReminderCoder:
    def __init__(self, store):
        self.store, self.thread_id, self.active_turn_id, self.messages = store, "persisted-coder-thread", None, []

    def mark_turn_completed(self, turn_id):
        pass

    async def steer_or_start(self, message):
        self.messages.append(message)
        self.active_turn_id = "reminder-turn"
        self.store.update_bello_config(lambda cfg: cfg.model_copy(update={"active_coder_turn_id": "reminder-turn"}))
        return self.active_turn_id


def _recoverable_controller(project: Path) -> BelloController:
    return BelloController(project, task_path=project / "TASK.md", client=SimpleNamespace(), tui=_FakeTUI(),
                           runtime_enabled=False, completion_review=False, adversary_enabled=False, use_git_diff=False)


async def test_event_loop_reminder_is_sealed_like_a_handled_event(tmp_path):
    (tmp_path / "TASK.md").write_text("Implement the task.\n")
    (tmp_path / "solution.py").write_text("VALUE = 0\n")
    c = _recoverable_controller(tmp_path)
    with RunOwner(tmp_path, controller=True):
        c._durable_run = DurableRun(c)
        c.initialize_state()
        c._prepare_coder_workspace()
        c.store.update_bello_config(lambda cfg: cfg.model_copy(update={
            "status": BelloStatus.RUNNING, "coder_thread_id": "persisted-coder-thread"}))
        c._write_run_checkpoint("coder", state="active")
    try:
        c.running = True
        c.coder = _ReminderCoder(c.store)
        c._generation_has_coder_turn = True
        c.event_queue.put_nowait(ControllerEvent(kind="notification", message=AppServerMessage({
            "method": "thread/tokenUsage/updated", "params": {"threadId": "persisted-coder-thread"}})))
        await c._handle_coder_turn_completed(item_id=None)
        assert c.coder.messages == [] and c._no_marker_nudge_pending is not None
        c.event_queue.get_nowait()
        c._write_run_checkpoint("coder", state="stable")
        # The event loop's retry sends the reminder; its bookkeeping is sealed with it.
        await c._send_pending_no_marker_nudge()
        assert c.coder.messages == [NO_MARKER_TURN_END_NUDGE]
        restored = _recoverable_controller(tmp_path)
        with RunOwner(tmp_path, controller=True), pytest.raises(RecoveryBlocked) as refused:
            restored._durable_run = DurableRun(restored)
            restored.initialize_state()
        assert "run state changed after its last complete checkpoint" not in str(refused.value)
    finally:
        if c._coder_snapshot is not None and c._coder_snapshot.temp_root.exists():
            c._coder_snapshot.cleanup()

