"""Records the run graph needs, written beside the run (activity.jsonl) and nowhere else.

Smart Execution batches, compaction start marks, the context size of Claude Code requests and
the command a distilled output belongs to. Each test also checks that what the models see and
what the engines emit is the same with the record and without it.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from types import SimpleNamespace

import pytest
from claude_agent_sdk import SystemMessage

from supervisor.activity import ActivityLog, compaction_record, iter_records
from supervisor.runtime.journal import RuntimeJournal
from supervisor.runtime.tools import ToolHost, ToolScope
from tests.test_runtime_claude import backend, wait_completed
from tests.test_runtime_claude_context import ContextFactory, context_thread
from tests.test_runtime_command_sessions import QueueRunner, THREAD, TURN


class Clock:
    def __init__(self, start: float = 1_800_000_000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now


def _log(tmp_path, clock=None) -> ActivityLog:
    log = ActivityLog(tmp_path / "activity.jsonl", enabled=True, clock=clock or Clock())
    log.arm(run_id="run-1", mode="fresh", generation=0, first_seq=0)
    return log


def _records(tmp_path, kind=None):
    records = list(iter_records((tmp_path / "activity.jsonl").read_text(encoding="utf-8").splitlines()))
    return [record for record in records if kind is None or record["kind"] == kind]


def _item_id(turn: str, call: str) -> str:
    return "tool-" + hashlib.sha256(json.dumps([turn, call]).encode()).hexdigest()


async def _until(predicate, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.001)


@pytest.mark.asyncio
async def test_smart_execution_batch_record_lists_the_calls_that_ran_side_by_side(tmp_path):
    """Five commands in one turn: four run at once, the fifth waits for a slot. One batch record names
    every command's item, when it started and ended, and how long it waited; a lone command makes none."""

    root = tmp_path / "workspace"
    root.mkdir()
    journal = RuntimeJournal(tmp_path / "state")
    clock = Clock()
    log = _log(tmp_path, clock)
    runners: list[QueueRunner] = []

    def factory(_policy):
        runner = QueueRunner()
        runners.append(runner)
        return runner

    emitted: list[dict] = []

    async def emit(event):
        emitted.append(event)

    async def allow(*_args):
        return True

    host = ToolHost(journal, lambda *_: ToolScope(root, "workspace-write", async_tools=True), allow, emit, allow,
                    runner_factory=factory)
    host.observer = log.client_event
    assert host.sessions.max_active_per_turn == 4
    calls = [asyncio.create_task(host.call({"threadId": THREAD, "turnId": TURN, "callId": f"c{index}", "name": "exec_command",
                                            "arguments": {"command": f"tests {index}", "yield_time_ms": 0}}))
             for index in range(5)]
    try:
        await _until(lambda: len(runners) == 4 and all(runner.started.is_set() for runner in runners))
        assert [record["state"] for record in _records(tmp_path, "job")] == ["queued"]
        clock.now += 1.5
        runners[0].finish()
        await _until(lambda: len(runners) == 5 and runners[4].started.is_set())
        clock.now += 2.0
        for runner in runners[1:4]:
            runner.finish()
        await asyncio.sleep(0.01)
        assert not _records(tmp_path, "batch"), "the batch is written once its last call ended"
        clock.now += 0.5
        runners[4].finish(1)
        results = await asyncio.wait_for(asyncio.gather(*calls), 5)
        assert [result["isError"] for result in results] == [False, False, False, False, True]  # the last one exited 1

        (batch,) = _records(tmp_path, "batch")
        items = [_item_id(TURN, f"c{index}") for index in range(5)]
        started = [event["params"]["itemId"] for event in emitted if event["method"] == "item/started"]
        assert sorted(started) == sorted(items), "the record's ids are the item records' ids"
        assert batch["thread"] == THREAD and batch["turn"] == TURN
        assert batch["count"] == 5 and batch["parallel"] == 4 and batch["queued"] == 1
        by_item = {call["item"]: call for call in batch["calls"]}
        assert set(by_item) == set(items)
        assert all(call["tool"] == "exec_command" for call in batch["calls"])
        assert [by_item[item]["status"] for item in items] == ["ok", "ok", "ok", "ok", "error"]
        assert by_item[items[0]]["t1"] - by_item[items[0]]["t0"] == pytest.approx(1.5)
        assert by_item[items[4]]["queued_ms"] >= 0 and "queued_ms" not in by_item[items[1]]
        assert batch["t0"] == min(call["t0"] for call in batch["calls"])
        assert batch["t1"] == max(call["t1"] for call in batch["calls"]) == clock.now

        # A command that runs alone is no batch.
        single = asyncio.create_task(host.call({"threadId": THREAD, "turnId": "turn-2", "callId": "solo",
                                                "name": "exec_command", "arguments": {"command": "solo", "yield_time_ms": 0}}))
        await _until(lambda: len(runners) == 6 and runners[5].started.is_set())
        runners[5].finish()
        await asyncio.wait_for(single, 5)
        assert len(_records(tmp_path, "batch")) == 1
    finally:
        await host.close()
        journal.close()


@pytest.mark.asyncio
async def test_batch_record_without_any_wait_and_unchanged_results(tmp_path):
    """Two overlapping reads and a command: a batch with nothing queued. The observer changes no result."""

    root = tmp_path / "workspace"
    root.mkdir()
    (root / "a.txt").write_text("alpha\n", encoding="utf-8")

    async def run(observe: bool):
        journal = RuntimeJournal(tmp_path / ("state-on" if observe else "state-off"))
        runner = QueueRunner()

        async def allow(*_args):
            return True

        host = ToolHost(journal, lambda *_: ToolScope(root, "workspace-write", async_tools=True), allow, allow, allow,
                        runner_factory=lambda _policy: runner)
        if observe:
            host.observer = _log(tmp_path).client_event
        command = asyncio.create_task(host.call({"threadId": THREAD, "turnId": TURN, "callId": "cmd", "name": "exec_command",
                                                 "arguments": {"command": "slow", "yield_time_ms": 0}}))
        await _until(lambda: runner.started.is_set())
        read = await host.call({"threadId": THREAD, "turnId": TURN, "callId": "read", "name": "read_file",
                                "arguments": {"path": "a.txt"}})
        runner.emit("done\n")
        runner.finish()
        result = await asyncio.wait_for(command, 5)
        await host.close()
        journal.close()
        return read, result

    plain = await run(False)
    observed = await run(True)
    assert json.dumps(plain[0]["content"]) == json.dumps(observed[0]["content"])
    assert plain[1]["details"]["output"] == observed[1]["details"]["output"]
    (batch,) = _records(tmp_path, "batch")
    assert batch["count"] == 2 and batch["parallel"] == 2 and batch["queued"] == 0
    assert {call["tool"] for call in batch["calls"]} == {"exec_command", "read_file"}


@pytest.mark.asyncio
async def test_claude_checkpoint_start_mark_and_request_context_sizes(tmp_path):
    """Bello's own Claude compaction is marked when it starts, before its receipt; every model request's
    prompt size is recorded once. With the observer the queries and the emitted events are the same."""

    async def run(observe: bool):
        factory = ContextFactory()
        events: list[dict] = []
        seen: list[tuple[str, dict, int]] = []
        folder = tmp_path / ("on" if observe else "off")
        folder.mkdir()
        instance = backend(folder, factory, events)
        if observe:
            instance.activity_observer = lambda kind, payload: seen.append((kind, dict(payload), len(events)))
        try:
            await context_thread(instance, folder)
            await instance.request("turn/start", {"threadId": "thread-1", "turnId": "outer",
                                                  "input": [{"type": "text", "text": "Implement the original request."}]})
            await wait_completed(events)
        finally:
            await instance.stop()
        queries = [query for client in factory.clients for query in client.queries]
        return queries, events, seen

    queries_off, events_off, _ = await run(False)
    queries_on, events_on, seen = await run(True)
    assert queries_on == queries_off, "the model sees the same prompts"
    assert [e["method"] for e in events_on] == [e["method"] for e in events_off], "the engine emits the same events"

    starts = [entry for entry in seen if entry[0] == "compaction.start"]
    assert len(starts) == 1
    kind, start, position = starts[0]
    compacted = next(i for i, e in enumerate(events_on) if e["method"] == "thread/contextCompacted")
    assert position <= compacted, "the start mark comes before the receipt"
    receipt = events_on[compacted]["params"]
    assert start["thread"] == "thread-1" and start["turn"] == "outer" and start["engine"] == "claude-code"
    assert start["before"] == receipt["previousTokens"] and start["threshold"] == 1000
    assert start["summarized_rounds"] == receipt["summarizedRounds"] and start["trigger"] == receipt["trigger"]

    contexts = [entry[1] for entry in seen if entry[0] == "context"]
    assert contexts and all(entry["thread"] == "thread-1" for entry in contexts)
    assert contexts[0]["prompt"] == 10 + 90_000 + 10_000 and contexts[0]["cache_read"] == 90_000

    log = _log(tmp_path)
    for kind, payload, _ in seen:
        log.client_event(kind, payload)
    (mark,) = _records(tmp_path, "compaction.start")
    assert mark["before"] == receipt["previousTokens"] and mark["projected"] >= mark["before"]
    context = _records(tmp_path, "context")[0]
    assert context == {**context, "engine": "claude-code", "thread": "thread-1", "turn": "outer", "prompt": 100_010,
                       "input": 10, "cache_read": 90_000, "cache_write": 10_000}


def test_claude_request_context_once_per_request_and_not_a_subagents(tmp_path):
    seen = []
    instance = SimpleNamespace(activity_observer=lambda kind, payload: seen.append((kind, payload)), _context_seen={})
    from supervisor.runtime.claude import ClaudeBackend
    instance._observe_activity = lambda kind, payload: ClaudeBackend._observe_activity(instance, kind, payload)
    record = {"id": "thread-1"}
    usage = {"input_tokens": 3, "cache_read_input_tokens": 12_000, "cache_creation_input_tokens": 400, "output_tokens": 50}
    for message in (SimpleNamespace(usage=usage, message_id="msg-1", parent_tool_use_id=None),
                    SimpleNamespace(usage=usage, message_id="msg-1", parent_tool_use_id=None),  # a second block of it
                    SimpleNamespace(usage=usage, message_id="msg-2", parent_tool_use_id="toolu-sub"),  # a subagent's
                    SimpleNamespace(usage={"input_tokens": 0}, message_id="msg-3", parent_tool_use_id=None),
                    SimpleNamespace(usage=dict(usage, cache_read_input_tokens=13_000), message_id="msg-4", parent_tool_use_id=None)):
        ClaudeBackend._observe_context(instance, record, "turn-1", message)
    assert [payload["prompt"] for _, payload in seen] == [12_403, 13_403]


def test_claude_own_compaction_start_and_end(tmp_path):
    from supervisor.runtime.claude import ClaudeBackend
    seen = []
    instance = SimpleNamespace(activity_observer=lambda kind, payload: seen.append((kind, payload)))
    instance._observe_activity = lambda kind, payload: ClaudeBackend._observe_activity(instance, kind, payload)
    record = {"id": "thread-1"}
    ClaudeBackend._observe_system(instance, record, "turn-1", SystemMessage(subtype="status", data={"status": "compacting"}))
    ClaudeBackend._observe_system(instance, record, "turn-1", SystemMessage(subtype="compact_boundary", data={
        "compact_metadata": {"trigger": "auto", "pre_tokens": 167_000}}))
    ClaudeBackend._observe_system(instance, record, "turn-1", SystemMessage(subtype="init", data={"session_id": "x"}))
    log = _log(tmp_path)
    for kind, payload in seen:
        log.client_event(kind, payload)
    start, end = _records(tmp_path)[1:]
    assert start["kind"] == "compaction.start" and start["own"] is True and start["thread"] == "thread-1"
    assert end["kind"] == "compaction" and end["own"] is True and end["before"] == 167_000 and end["trigger"] == "auto"


def test_pi_compaction_record_keeps_when_it_started():
    record = compaction_record("thread/contextCompaction", {"status": "completed", "tokensBefore": 50_000, "tokensAfter": 9_000,
                                                            "startedAt": 1_800_000_000_250})
    assert record["started"] == 1_800_000_000.25 and record["before"] == 50_000
    assert "started" not in compaction_record("thread/contextCompaction", {"status": "completed", "startedAt": True})


@pytest.mark.asyncio
async def test_distilled_output_of_a_polled_command_names_the_command(tmp_path):
    """A command that yields and is polled later: the distilled poll output names the command's own item,
    with the sizes before and after. The output the coder reads is the distilled one either way."""

    root = tmp_path / "workspace"
    root.mkdir()
    journal = RuntimeJournal(tmp_path / "state")
    runner = QueueRunner()
    log = _log(tmp_path)

    async def allow(*_args):
        return True

    async def distill(text, focus, command):
        return "kept: " + focus

    emitted: list[dict] = []

    async def emit(event):
        emitted.append(event)

    host = ToolHost(journal, lambda *_: ToolScope(root, "workspace-write", async_tools=False, distiller_enabled=True),
                    allow, emit, allow, runner_factory=lambda _policy: runner, distill=distill)
    host.observer = log.client_event
    try:
        started = await host.call({"threadId": THREAD, "turnId": TURN, "callId": "run", "name": "exec_command",
                                   "arguments": {"command": "pytest -q", "yield_time_ms": 0}})
        session = started["details"]["sessionId"]
        runner.emit("x" * 4000 + "\nFAILED test_dates\n")
        runner.finish(1)
        # Poll once the command has ended. A short sleep is no wait on Windows before Python 3.13: asyncio runs a
        # timer due within the 15.6 ms resolution of its clock at once, before the command's output is taken.
        await _until(lambda: any(event["method"] == "item/completed" for event in emitted))
        polled = await host.call({"threadId": THREAD, "turnId": TURN, "callId": "poll", "name": "poll_command",
                                  "arguments": {"session_id": session, "focus": "the failing test"}})
        assert polled["details"]["output"] == "kept: the failing test"
        distilled = [record for record in _records(tmp_path, "distill") if record["outcome"] == "changed"]
        assert distilled, _records(tmp_path, "distill")
        record = distilled[-1]
        assert record["item"] == _item_id(TURN, "poll") and record["command_item"] == _item_id(TURN, "run")
        assert record["in_bytes"] > 4000 and record["out_bytes"] == len("kept: the failing test")
    finally:
        await host.close()
        journal.close()


@pytest.mark.asyncio
async def test_a_wait_for_subagents_is_marked_when_it_starts_and_ends(tmp_path):
    """wait_agent leaves no item on Claude Code and Pi: the activity log marks the wait itself."""

    root = tmp_path / "workspace"
    root.mkdir()
    journal = RuntimeJournal(tmp_path / "state")
    log = _log(tmp_path)
    release = asyncio.Event()

    async def allow(*_args):
        return True

    async def delegate(name, args, thread, turn):
        await release.wait()
        return {"content": [{"type": "text", "text": "Subagent 1: done"}], "details": {}, "isError": False}

    host = ToolHost(journal, lambda *_: ToolScope(root, "workspace-write", async_tools=True), allow, allow, delegate)
    host.observer = log.client_event
    try:
        waiting = asyncio.create_task(host.call({"threadId": THREAD, "turnId": TURN, "callId": "w", "name": "wait_agent",
                                                 "arguments": {"agent_id": "child-1"}}))
        await _until(lambda: len(_records(tmp_path, "wait")) == 1)
        release.set()
        result = await asyncio.wait_for(waiting, 5)
        assert result["content"][0]["text"] == "Subagent 1: done"
        start, end = _records(tmp_path, "wait")
        assert (start["phase"], end["phase"]) == ("started", "ended")
        assert start["item"] == end["item"] == _item_id(TURN, "w") and start["thread"] == THREAD
        assert not _records(tmp_path, "batch")
    finally:
        await host.close()
        journal.close()
