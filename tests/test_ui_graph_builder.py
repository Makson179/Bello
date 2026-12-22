"""What the builder gives the run graph: tracks per agent, wake-check ticks, Smart Execution batches,
compaction spans, context points, the skipped review, stage visits and the roles that are off.

Every run here is written with Bello's own writers (``tests/support/real_run.py``), in the order
Bello writes its records; the new records (batch, wait, context, compaction.start) go through
``ActivityLog.client_event`` as the runtime host sends them.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from supervisor.ui.engine import Engine
from supervisor.ui.sources import ReplayReader
from supervisor.ui.safe_files import RunFiles
from tests.support import scripted_runs
from tests.support.real_run import CODER, REVIEW_MODEL, T0, RealRun
from tests.test_ui_truthfix import build, one

SUB1 = "5b10000a-0000-4000-8000-0000000000a1"
SUB2 = "5b10000b-0000-4000-8000-0000000000b2"
SUB_MODEL = "claude-code/claude-haiku-5-5"


def segs(builder, agent: str) -> list[tuple[float, float | None, str, str | None]]:
    """An agent's track, in seconds after T0."""

    out = []
    for t0, t1, kind, caption in builder.snapshot()["segs"].get(agent, []):
        out.append((round(t0 - T0, 1), round(t1 - T0, 1) if t1 is not None else None, kind, caption))
    return out


def turn(run: RealRun, phase: str, *, thread: str = CODER, turn_id: str | None = None) -> None:
    method = "turn/started" if phase == "started" else "turn/completed"
    turn_id = turn_id or run.turn
    run.note(method, {"threadId": thread, "turn": {"id": turn_id, "status": "inProgress" if phase == "started" else "completed"}},
             thread=thread, turn=turn_id)


def spawn(run: RealRun, child: str, task: str) -> None:
    """A subagent: the spawn record, its thread and its first turn (client.py:885, controller.py)."""

    run.activity.client_event("spawn", {"parent": CODER, "child": child, "turn": run.turn, "model": SUB_MODEL,
                                        "effort": "low", "message": task})
    run.thread(child, model=SUB_MODEL, effort="low", role="coder", parent=CODER)
    turn(run, "started", thread=child, turn_id=f"turn-{child[:4]}")


def deliver_result(run: RealRun, child: str, text: str) -> None:
    run.message(text, thread=child)
    run.activity.client_event("child.result", {"parent": CODER, "child": child, "findings": [text]})
    turn(run, "completed", thread=child, turn_id=f"turn-{child[:4]}")


def wait_mark(run: RealRun, phase: str) -> None:
    run.activity.client_event("wait", {"phase": phase, "thread": CODER, "turn": run.turn, "item": "tool-wait-1"})


def team_run(project: Path) -> RealRun:
    """The coder starts two subagents and waits for them, runs the tests, declares ready; the review accepts,
    the adversary reports, the checker passes one observation on, the coder answers it; Bello finishes on its
    review budget and applies the patch."""

    run = RealRun(project)
    run.at(2)
    turn(run, "started")
    run.at(3).item({"type": "fileRead", "tool": "read_file", "paths": ["TASK.md"]}, took=0.1)
    run.at(10)
    spawn(run, SUB1, "Implement slugify in textkit/slug.py only.")
    run.at(11)
    spawn(run, SUB2, "Implement wrap in textkit/wrap.py only.")
    run.at(12)
    wait_mark(run, "started")
    run.at(14).command("python3 -m unittest tests.test_slug", output="Ran 4 tests in 0.1s\n\nOK", thread=SUB1, took=0.2)
    run.at(20)
    deliver_result(run, SUB1, "slugify is done; 4 of 4 pass.")
    run.at(24)
    deliver_result(run, SUB2, "wrap is done; 4 of 4 pass.")
    wait_mark(run, "ended")
    run.at(27).command("python3 -m unittest discover", output="Ran 8 tests in 0.1s\n\nOK", took=0.2)
    run.at(30).ready()
    turn(run, "completed")
    run.at(31)
    wake = run.completion_review("accept")
    run.at(34)
    run.adversary_report(wake=wake, findings=False, steps=2)
    run.at(41)
    run.checker_starts(wake=wake)
    run.at(46)
    run.checker_decides(wake=wake, forward=True, reason="0 findings; 1 observation carried verbatim.",
                        report="## Observations requiring investigation\n\n- wrap and tabs.")
    run.turn = "turn-coder-2"
    turn(run, "started")
    run.at(48).message("Tabs are fine: the tests cover them.")
    run.at(50).ready("Checked. BELLO_READY_FOR_REVIEW")
    turn(run, "completed")
    run.at(51).budget_finalize()
    run.patch_applied("textkit/slug.py", "textkit/wrap.py")
    run.at(52).finish("complete", "completed normally", accepted=True)
    return run


def test_every_agent_has_a_track_from_its_records(tmp_path: Path) -> None:
    _engine, builder = build(team_run(tmp_path / "proj").project)

    coder = segs(builder, "coder")
    kinds = [(kind, caption) for _a, _b, kind, caption in coder]
    assert kinds[0] == ("idle", None), "from the task to the coder's first turn"
    assert ("work", None) in kinds
    # Bello's wait marks: two subagents run, then one, while the coder waits for them.
    waits = [(a, b, caption) for a, b, kind, caption in coder if kind == "wait"]
    assert (12.0, 20.0, "waiting for 2 subagents") in [(round(a), round(b), c) for a, b, c in waits]
    assert any(c == "waiting for 1 subagent" for _a, _b, c in waits)
    # After the ready signal: one wait through the review, the adversary and the findings check.
    review_wait = [w for w in waits if w[2] == "waiting for the review and the adversary"]
    assert len(review_wait) == 1 and review_wait[0][0] <= 31.1 and review_wait[0][1] >= 46.0
    end = one(builder, "^Done: review budget used up")
    assert coder[-1][1] == round(end["t0"] - T0, 1), "the track ends at the end vertex"

    sub1, sub2 = segs(builder, f"sub:{SUB1}"), segs(builder, f"sub:{SUB2}")
    assert sub1[0][0] == 10.0 and sub1[-1][1] <= 20.1 and {kind for *_x, kind, _c in sub1} == {"work"}
    assert sub2[0][0] == 11.0 and sub2[-1][1] <= 24.1

    completion = segs(builder, "completion")
    assert completion[0][2:] == ("sleep", "sleeping until the coder says ready")
    assert completion[1][2] == "work" and completion[-1][2:] == ("idle", "done: accepted")
    adversary = segs(builder, "adversary")
    assert [kind for *_x, kind, _c in adversary] == ["sleep", "work", "idle"]
    checker = segs(builder, "checker")
    assert checker[0][3] == "waits for the adversary's report" and checker[1][2] == "work"
    runtime = segs(builder, "runtime")
    assert runtime == [(0.0, runtime[-1][1], "watch", "watching the coder")]


def test_a_live_track_is_open_until_now_and_the_ops_rebuild_it(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "proj")
    run.at(2)
    turn(run, "started")
    run.at(3).command("make build", took=0.5)
    _engine, builder = build(run.project)
    coder = segs(builder, "coder")
    assert coder[-1][1] is None and coder[-1][2] == "work", "the coder's turn runs until now"
    # The page applies ["segs", agent, from, tail]: the operations give the snapshot's tracks.
    rebuilt: dict[str, list[Any]] = {}
    for _cursor, ops in builder.ops:
        for op in ops:
            if op[0] == "segs":
                rebuilt[op[1]] = rebuilt.get(op[1], [])[: op[2]] + op[3]
    assert rebuilt == builder.snapshot()["segs"]


def test_wake_checks_are_ticks_on_the_runtime_lane(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "proj")
    run.at(2)
    turn(run, "started")
    run.at(4).command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK", took=0.2)
    run.trace(run.seq, command="python3 -m unittest", files=[], lines=0, additions=0, deletions=0)
    run.at(6).command("ls", took=0.1)
    run.trace(run.seq, command="ls", files=[], lines=0, additions=0, deletions=0)
    _engine, builder = build(run.project)
    ticks = builder.snapshot()["ticks"]
    assert [tick["t"] for tick in ticks] == ["Wake check after Run python3 -m unittest: no trigger",
                                             "Wake check after List files: no trigger"]
    test_row = one(builder, "Run python3 -m unittest")
    assert ticks[0]["a"] == "runtime" and ticks[0]["k"] == "wcheck" and ticks[0]["of"] == test_row["id"]
    assert ticks[0]["t0"] > test_row["t0"]
    details = builder.node_details(ticks[0]["id"])
    assert details["kindLabel"] == "wake check" and "no runtime model was called" in details["text"]
    # The trace also reaches its command now (Bello names the completed record): the test run is a behavioral check.
    assert builder.details[test_row["id"]].get("trace") is not None
    assert all(tick["id"] not in builder.rows for tick in ticks), "ticks are not terminal lines"


def batch_run(project: Path, *, record: bool = True, distill: bool = False) -> RealRun:
    """One coder turn runs five commands at once; the fifth waits for a slot (4 per turn)."""

    run = RealRun(project)
    run.at(2)
    turn(run, "started")
    run.at(5)
    items = []
    for index in range(5):
        run.items += 1
        item = f"tool-{run.items:064x}"
        items.append(item)
        if index < 4:
            run.note("item/started", {"threadId": CODER, "turnId": run.turn, "item": {
                "type": "commandExecution", "command": f"pytest tests/part{index}", "cwd": "/w", "id": item, "status": "inProgress"}},
                thread=CODER, turn=run.turn, item=item)
    run.at(9)
    output = "".join(f"tests/part0/test_{n}.py::test_case PASSED\n" for n in range(900)) + "2 failed, 898 passed in 3.9s\n"
    run.note("item/completed", {"threadId": CODER, "turnId": run.turn, "item": {
        "type": "commandExecution", "command": "pytest tests/part0", "cwd": "/w", "id": items[0], "exitCode": 1,
        "aggregatedOutput": output, "status": "failed", "durationMs": 4000}}, thread=CODER, turn=run.turn, item=items[0])
    if distill:
        run.activity.client_event("distill", {"engine": "host", "thread": CODER, "turn": run.turn, "item": items[0],
                                              "outcome": "changed", "in_bytes": 31_200, "out_bytes": 4_100})
    run.note("item/started", {"threadId": CODER, "turnId": run.turn, "item": {
        "type": "commandExecution", "command": "pytest tests/part4", "cwd": "/w", "id": items[4], "status": "inProgress"}},
        thread=CODER, turn=run.turn, item=items[4])
    run.at(11)
    for index in (1, 2, 3, 4):
        run.note("item/completed", {"threadId": CODER, "turnId": run.turn, "item": {
            "type": "commandExecution", "command": f"pytest tests/part{index}", "cwd": "/w", "id": items[index], "exitCode": 0,
            "aggregatedOutput": "1 passed in 0.1s\n", "status": "completed", "durationMs": 2000}}, thread=CODER, turn=run.turn,
            item=items[index])
    if record:
        calls = [{"item": item, "tool": "exec_command", "t0": T0 + 5, "t1": T0 + 11, "status": "ok"} for item in items]
        calls[4]["queued_ms"] = 4000
        run.activity.write("batch", {"thread": CODER, "turn": run.turn, "count": 5, "parallel": 4, "queued": 1,
                                     "t0": T0 + 5, "t1": T0 + 11, "calls": calls})
    run.at(14).message("Two tests fail in part0.")
    return run


def queued_run(project: Path) -> tuple[RealRun, list[str]]:
    """Five commands of one turn: four take the slots, the fifth's queue record comes first (as in the real
    run, before the others' item records) and it starts only after the four ended."""

    run = RealRun(project)
    run.at(2)
    turn(run, "started")
    run.at(5)
    items = []
    for _ in range(5):
        run.items += 1
        items.append(f"tool-{run.items:064x}")
    run.activity.client_event("job", {"state": "queued", "thread": CODER, "turn": run.turn, "item": items[4]})
    for index in range(4):
        run.note("item/started", {"threadId": CODER, "turnId": run.turn, "item": {
            "type": "commandExecution", "command": f"python3 tools/check.py part{index}", "cwd": "/w", "id": items[index],
            "status": "inProgress"}}, thread=CODER, turn=run.turn, item=items[index])
    return run, items


def finish_queued_run(run: RealRun, items: list[str]) -> None:
    run.at(8)
    run.activity.client_event("job", {"state": "slot", "thread": CODER, "turn": run.turn, "item": items[4], "waited_ms": 3000})
    for index in range(4):
        run.note("item/completed", {"threadId": CODER, "turnId": run.turn, "item": {
            "type": "commandExecution", "command": f"python3 tools/check.py part{index}", "cwd": "/w", "id": items[index],
            "exitCode": 0, "aggregatedOutput": "ok\n", "status": "completed", "durationMs": 3000}}, thread=CODER, turn=run.turn,
            item=items[index])
    run.at(9)
    run.note("item/started", {"threadId": CODER, "turnId": run.turn, "item": {
        "type": "commandExecution", "command": "python3 tools/check.py part4", "cwd": "/w", "id": items[4],
        "status": "inProgress"}}, thread=CODER, turn=run.turn, item=items[4])


def test_a_command_waiting_for_a_slot_shows_in_its_batch_from_its_queue_record(tmp_path: Path) -> None:
    run, items = queued_run(tmp_path / "proj")
    _engine, live = build(run.project)
    [batch] = [r for r in live.snapshot()["rows"] if r.get("k") == "batch"]
    assert batch["st"] == "run" and len(batch["bm"]) == 4
    assert [item for item, _queued in batch["bq"]] == [items[4]], "it waits from its queue record, before it has a row"
    assert round(batch["bq"][0][1] - T0) == 5
    finish_queued_run(run, items)
    run.at(10)
    _engine, mid = build(run.project)
    [batch] = [r for r in mid.snapshot()["rows"] if r.get("k") == "batch"]
    fifth = mid.nodes[mid.item_nodes[(CODER, items[4])].node]
    assert not batch.get("bq") and fifth["bt"] == batch["id"] and batch["bm"][-1] == fifth["id"]
    assert batch["st"] == "run", "the batch stayed open for the command that waited, though the four had ended"
    assert fifth["q"] == 3000
    run.at(12).note("item/completed", {"threadId": CODER, "turnId": run.turn, "item": {
        "type": "commandExecution", "command": "python3 tools/check.py part4", "cwd": "/w", "id": items[4], "exitCode": 0,
        "aggregatedOutput": "ok\n", "status": "completed", "durationMs": 3000}}, thread=CODER, turn=run.turn, item=items[4])
    _engine, done = build(run.project)
    [batch] = [r for r in done.snapshot()["rows"] if r.get("k") == "batch"]
    assert batch["st"] == "ok" and round(batch["t1"] - T0) == 12 and len(batch["bm"]) == 5


def test_a_queued_command_whose_turn_ends_does_not_keep_its_batch_open(tmp_path: Path) -> None:
    run, items = queued_run(tmp_path / "proj")
    run.at(8)
    for index in range(4):
        run.note("item/completed", {"threadId": CODER, "turnId": run.turn, "item": {
            "type": "commandExecution", "command": f"python3 tools/check.py part{index}", "cwd": "/w", "id": items[index],
            "exitCode": 0, "aggregatedOutput": "ok\n", "status": "completed", "durationMs": 3000}}, thread=CODER, turn=run.turn,
            item=items[index])
    run.at(9)
    turn(run, "completed")
    _engine, builder = build(run.project)
    [batch] = [r for r in builder.snapshot()["rows"] if r.get("k") == "batch"]
    assert batch["st"] == "ok" and not batch.get("bq")


def complete(run: RealRun, items: list[str], indexes: range | tuple[int, ...]) -> None:
    for index in indexes:
        run.note("item/completed", {"threadId": CODER, "turnId": run.turn, "item": {
            "type": "commandExecution", "command": f"python3 tools/check.py part{index}", "cwd": "/w", "id": items[index],
            "exitCode": 0, "aggregatedOutput": "ok\n", "status": "completed", "durationMs": 1000}}, thread=CODER, turn=run.turn,
            item=items[index])


def batch_record(run: RealRun, items: list[str], t0: float, t1: float, queued_item: int | None = 4) -> None:
    calls = [{"item": item, "tool": "exec_command", "t0": T0 + t0, "t1": T0 + t1, "status": "ok"} for item in items]
    if queued_item is not None:
        calls[queued_item]["queued_ms"] = 3000
    run.activity.write("batch", {"thread": CODER, "turn": run.turn, "count": len(items), "parallel": 4,
                                 "queued": 0 if queued_item is None else 1, "t0": T0 + t0, "t1": T0 + t1, "calls": calls})


def the_batches(builder) -> list[dict[str, Any]]:
    return [r for r in builder.snapshot()["rows"] if r.get("k") == "batch"]


def test_a_queued_command_that_never_starts_does_not_keep_its_batch_open(tmp_path: Path) -> None:
    """Bello can refuse the call before its item record (a path outside the workspace): only the batch record tells."""
    run, items = queued_run(tmp_path / "proj")
    run.at(8)
    complete(run, items, range(4))
    batch_record(run, items, 5, 8)
    _engine, builder = build(run.project)
    [batch] = the_batches(builder)
    assert batch["st"] == "ok" and not batch.get("bq") and len(batch["bm"]) == 4
    # The turn goes on: the next two commands at once are a batch of their own.
    run.at(10)
    more = []
    for index in (5, 6):
        run.items += 1
        more.append(f"tool-{run.items:064x}")
        run.note("item/started", {"threadId": CODER, "turnId": run.turn, "item": {
            "type": "commandExecution", "command": f"pytest part{index}", "cwd": "/w", "id": more[-1], "status": "inProgress"}},
            thread=CODER, turn=run.turn, item=more[-1])
    _engine, builder = build(run.project)
    first, second = the_batches(builder)
    assert len(first["bm"]) == 4 and len(second["bm"]) == 2


def test_a_queue_record_after_bellos_batch_record_waits_in_the_next_batch(tmp_path: Path) -> None:
    """The controller's queue lags: Bello's record of the first group and the next group's queue record come before
    the first group's item records end it."""
    run = RealRun(tmp_path / "proj")
    run.at(2)
    turn(run, "started")
    run.at(5)
    first, second = [], []
    for group in (first, second):
        for _ in range(5 if group is second else 2):
            run.items += 1
            group.append(f"tool-{run.items:064x}")
    for item in first:
        run.note("item/started", {"threadId": CODER, "turnId": run.turn, "item": {
            "type": "commandExecution", "command": "pytest a", "cwd": "/w", "id": item, "status": "inProgress"}},
            thread=CODER, turn=run.turn, item=item)
    run.at(7)
    calls = [{"item": item, "tool": "exec_command", "t0": T0 + 5, "t1": T0 + 7, "status": "ok"} for item in first]
    run.activity.write("batch", {"thread": CODER, "turn": run.turn, "count": 2, "parallel": 2, "queued": 0, "t0": T0 + 5,
                                 "t1": T0 + 7, "calls": calls})
    run.activity.client_event("job", {"state": "queued", "thread": CODER, "turn": run.turn, "item": second[4]})
    for item in first:
        run.note("item/completed", {"threadId": CODER, "turnId": run.turn, "item": {
            "type": "commandExecution", "command": "pytest a", "cwd": "/w", "id": item, "exitCode": 0, "aggregatedOutput": "ok\n",
            "status": "completed", "durationMs": 2000}}, thread=CODER, turn=run.turn, item=item)
    run.at(8)
    for item in second[:4]:
        run.note("item/started", {"threadId": CODER, "turnId": run.turn, "item": {
            "type": "commandExecution", "command": "pytest b", "cwd": "/w", "id": item, "status": "inProgress"}},
            thread=CODER, turn=run.turn, item=item)
    _engine, builder = build(run.project)
    one_, two = the_batches(builder)
    assert one_["st"] == "ok" and len(one_["bm"]) == 2 and not one_.get("bq")
    assert len(two["bm"]) == 4 and [item for item, _ts in two["bq"]] == [second[4]]


def test_a_queued_command_whose_record_comes_after_the_batch_record_joins_that_batch(tmp_path: Path) -> None:
    run, items = queued_run(tmp_path / "proj")
    run.at(8)
    complete(run, items, range(4))
    batch_record(run, items, 5, 8.5)
    run.at(8.2)
    run.note("item/started", {"threadId": CODER, "turnId": run.turn, "item": {
        "type": "commandExecution", "command": "python3 tools/check.py part4", "cwd": "/w", "id": items[4],
        "status": "inProgress"}}, thread=CODER, turn=run.turn, item=items[4])
    _engine, running = build(run.project)
    [batch] = the_batches(running)
    assert batch["st"] == "run" and batch.get("t1") is None, "its batch runs again while it runs"
    run.at(8.5)
    run.note("item/completed", {"threadId": CODER, "turnId": run.turn, "item": {
        "type": "commandExecution", "command": "python3 tools/check.py part4", "cwd": "/w", "id": items[4], "exitCode": 1,
        "aggregatedOutput": "size: too big\n", "status": "failed", "durationMs": 300}}, thread=CODER, turn=run.turn, item=items[4])
    _engine, builder = build(run.project)
    [batch] = the_batches(builder)
    fifth = builder.item_nodes[(CODER, items[4])].node
    assert batch["bm"][-1] == fifth and builder.nodes[fifth]["bt"] == batch["id"] and len(batch["bm"]) == 5
    assert batch["st"] == "ok" and round(batch["t1"] - T0, 1) == 8.5, "the batch lasts until its last command ended"
    assert ["1 failed", "fail"] in batch["p"], batch["p"]


def exec_note(run: RealRun, phase: str, item: str, command: str = "pytest x", exit_code: int = 0) -> None:
    body = {"type": "commandExecution", "command": command, "cwd": "/w", "id": item,
            "status": "inProgress" if phase == "started" else ("completed" if exit_code == 0 else "failed")}
    if phase == "completed":
        body.update({"exitCode": exit_code, "aggregatedOutput": "ok\n" if exit_code == 0 else "boom\n", "durationMs": 1000})
    run.note(f"item/{phase}", {"threadId": CODER, "turnId": run.turn, "item": body}, thread=CODER, turn=run.turn, item=item)


def new_items(run: RealRun, count: int) -> list[str]:
    out = []
    for _ in range(count):
        run.items += 1
        out.append(f"tool-{run.items:064x}")
    return out


def test_a_late_members_failure_adds_to_the_batchs_count(tmp_path: Path) -> None:
    run, items = queued_run(tmp_path / "proj")
    run.at(8)
    for index in range(4):
        exec_note(run, "completed", items[index], f"python3 tools/check.py part{index}", exit_code=1 if index == 1 else 0)
    batch_record(run, items, 5, 8.5)
    run.at(8.2)
    exec_note(run, "started", items[4], "python3 tools/check.py part4")
    run.at(8.5)
    exec_note(run, "completed", items[4], "python3 tools/check.py part4", exit_code=1)
    _engine, builder = build(run.project)
    [batch] = the_batches(builder)
    failed = [pill for pill in batch["p"] if pill[0].endswith(" failed")]
    assert failed == [["2 failed", "fail"]], batch["p"]


def test_bellos_record_adds_a_running_command_to_a_batch_shown_as_over(tmp_path: Path) -> None:
    """The command's own start comes right after the others ended; Bello's record (before its end) counts it in."""
    run = RealRun(tmp_path / "proj")
    run.at(2)
    turn(run, "started")
    run.at(5)
    a, b, c = new_items(run, 3)
    exec_note(run, "started", a)
    exec_note(run, "started", b)
    run.at(6)
    exec_note(run, "completed", a)
    exec_note(run, "completed", b)
    run.at(6.5)
    exec_note(run, "started", c)
    run.at(9)
    calls = [{"item": item, "tool": "exec_command", "t0": T0 + 5, "t1": T0 + 9, "status": "ok"} for item in (a, b, c)]
    run.activity.write("batch", {"thread": CODER, "turn": run.turn, "count": 3, "parallel": 2, "queued": 0, "t0": T0 + 5,
                                 "t1": T0 + 9, "calls": calls})
    _engine, mid = build(run.project)
    [batch] = the_batches(mid)
    assert len(batch["bm"]) == 3 and batch["st"] == "run" and batch.get("t1") is None, "it runs while its last member runs"
    run.at(9.1)
    exec_note(run, "completed", c, exit_code=1)
    _engine, builder = build(run.project)
    [batch] = the_batches(builder)
    assert batch["st"] == "ok" and round(batch["t1"] - T0, 1) == 9.1 and ["1 failed", "fail"] in batch["p"]


def test_a_command_that_ended_before_bellos_record_counted_it_in_adds_to_the_batch(tmp_path: Path) -> None:
    """It started after the others ended (no batch then); the record counts it in: the batch's end and failures follow."""
    run = RealRun(tmp_path / "proj")
    run.at(2)
    turn(run, "started")
    run.at(5)
    a, b, c = new_items(run, 3)
    exec_note(run, "started", a)
    exec_note(run, "started", b)
    run.at(6)
    exec_note(run, "completed", a)
    exec_note(run, "completed", b)
    run.at(6.1)
    exec_note(run, "started", c)
    run.at(6.5)
    exec_note(run, "completed", c, exit_code=1)
    calls = [{"item": item, "tool": "exec_command", "t0": T0 + 5, "t1": T0 + 6.5, "status": "ok"} for item in (a, b, c)]
    run.activity.write("batch", {"thread": CODER, "turn": run.turn, "count": 3, "parallel": 2, "queued": 0, "t0": T0 + 5,
                                 "t1": T0 + 6.5, "calls": calls})
    _engine, builder = build(run.project)
    [batch] = the_batches(builder)
    assert len(batch["bm"]) == 3 and batch["st"] == "ok"
    assert round(batch["t1"] - T0, 1) == 6.5 and ["1 failed", "fail"] in batch["p"], (batch["t1"] - T0, batch["p"])


def test_a_late_member_stays_in_its_recorded_batch_and_the_batch_ends_with_it(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "proj")
    run.at(2)
    turn(run, "started")
    run.at(5)
    a, b, late, n1 = new_items(run, 4)
    exec_note(run, "started", a)
    exec_note(run, "started", b)
    run.at(6)
    exec_note(run, "completed", a)
    exec_note(run, "completed", b)
    calls = [{"item": item, "tool": "exec_command", "t0": T0 + 5, "t1": T0 + 6, "status": "ok"} for item in (a, b, late)]
    run.activity.write("batch", {"thread": CODER, "turn": run.turn, "count": 3, "parallel": 2, "queued": 0, "t0": T0 + 5,
                                 "t1": T0 + 6, "calls": calls})
    run.at(6.2)
    exec_note(run, "started", late)
    run.at(6.3)
    exec_note(run, "started", n1)
    run.at(7)
    exec_note(run, "completed", late)
    exec_note(run, "completed", n1)
    _engine, builder = build(run.project)
    batches = the_batches(builder)
    assert len(batches) == 1 and len(batches[0]["bm"]) == 3 and builder.nodes[builder.item_nodes[(CODER, late)].node]["bt"] == batches[0]["id"]
    assert batches[0]["st"] == "ok" and round(batches[0]["t1"] - T0) == 7


def test_a_recorded_batch_whose_command_still_runs_takes_no_new_commands_and_ends_with_it(tmp_path: Path) -> None:
    """Smart Execution off: a command's call yields (Bello's batch record comes) while the command keeps running."""
    run = RealRun(tmp_path / "proj")
    run.at(2)
    turn(run, "started")
    run.at(3)
    a, b, c, d, e = new_items(run, 5)
    for item in (a, b, c):
        exec_note(run, "started", item)
    run.at(3.5)
    exec_note(run, "completed", b)
    exec_note(run, "completed", c)
    run.at(4.4)
    calls = [{"item": item, "tool": "exec_command", "t0": T0 + 3, "t1": T0 + 4.4, "status": "ok"} for item in (a, b, c)]
    run.activity.write("batch", {"thread": CODER, "turn": run.turn, "count": 3, "parallel": 3, "queued": 0, "t0": T0 + 3,
                                 "t1": T0 + 4.4, "calls": calls})
    run.at(6)
    exec_note(run, "started", d)
    exec_note(run, "started", e)
    run.at(9.3)
    exec_note(run, "completed", a)
    run.at(10.5)
    exec_note(run, "completed", d)
    exec_note(run, "completed", e)
    _engine, builder = build(run.project)
    first, second = the_batches(builder)
    row = lambda item: builder.item_nodes[(CODER, item)].node  # noqa: E731
    assert first["bm"] == [row(a), row(b), row(c)] and second["bm"] == [row(d), row(e)]
    assert first["st"] == "ok" and round(first["t1"] - T0, 1) == 9.3, "it ends with its command that kept running"
    assert second["st"] == "ok" and round(second["t1"] - T0, 1) == 10.5


def test_a_batch_record_before_its_calls_records_still_ends_its_batch_and_keeps_the_next_group_apart(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "proj")
    run.at(2)
    turn(run, "started")
    run.at(5)
    pair, group = [], []
    for target, count in ((pair, 2), (group, 5)):
        for _ in range(count):
            run.items += 1
            target.append(f"tool-{run.items:064x}")
    # Bello's record of the pair and the next group's queue record come before the pair's own records.
    calls = [{"item": item, "tool": "exec_command", "t0": T0 + 5, "t1": T0 + 7, "status": "ok"} for item in pair]
    run.activity.write("batch", {"thread": CODER, "turn": run.turn, "count": 2, "parallel": 2, "queued": 0, "t0": T0 + 5,
                                 "t1": T0 + 7, "calls": calls})
    run.activity.client_event("job", {"state": "queued", "thread": CODER, "turn": run.turn, "item": group[4]})
    for phase in ("started", "completed"):
        for item in pair:
            body = {"type": "commandExecution", "command": "pytest a", "cwd": "/w", "id": item,
                    "status": "inProgress" if phase == "started" else "completed"}
            if phase == "completed":
                body.update({"exitCode": 0, "aggregatedOutput": "ok\n", "durationMs": 2000})
            run.note(f"item/{phase}", {"threadId": CODER, "turnId": run.turn, "item": body}, thread=CODER, turn=run.turn, item=item)
    run.at(8)
    for item in group[:4]:
        run.note("item/started", {"threadId": CODER, "turnId": run.turn, "item": {
            "type": "commandExecution", "command": "pytest b", "cwd": "/w", "id": item, "status": "inProgress"}},
            thread=CODER, turn=run.turn, item=item)
    _engine, builder = build(run.project)
    first, second = the_batches(builder)
    assert first["st"] == "ok" and len(first["bm"]) == 2 and not first.get("bq")
    assert builder.details[first["id"]].get("recorded")
    assert len(second["bm"]) == 4 and [item for item, _ts in second["bq"]] == [group[4]]


def test_a_turns_end_keeps_the_next_turns_waiting_commands(tmp_path: Path) -> None:
    """A subagent's next turn can start inside the runtime before its last turn's end record comes."""
    run = RealRun(tmp_path / "proj")
    run.at(2)
    turn(run, "started")
    run.at(5)
    nxt = "turn-2"
    items = []
    for _ in range(5):
        run.items += 1
        items.append(f"tool-{run.items:064x}")
    run.activity.client_event("job", {"state": "queued", "thread": CODER, "turn": nxt, "item": items[4]})
    run.at(6)
    turn(run, "completed")
    turn(run, "started", turn_id=nxt)
    for item in items[:4]:
        run.note("item/started", {"threadId": CODER, "turnId": nxt, "item": {
            "type": "commandExecution", "command": "pytest c", "cwd": "/w", "id": item, "status": "inProgress"}},
            thread=CODER, turn=nxt, item=item)
    _engine, builder = build(run.project)
    [batch] = the_batches(builder)
    assert [item for item, _ts in batch["bq"]] == [items[4]]


def test_commands_that_run_side_by_side_are_one_batch_with_their_queue_wait(tmp_path: Path) -> None:
    _engine, builder = build(batch_run(tmp_path / "proj").project)
    rows = builder.snapshot()["rows"]
    (batch,) = [row for row in rows if row.get("k") == "batch"]
    commands = [row for row in rows if row.get("k") == "exec"]
    assert len(commands) == 5 and batch["key"] == 1 and batch["a"] == "coder"
    assert batch["t"] == "Run 5 commands at once" and batch["bm"] == [row["id"] for row in commands]
    assert all(row["bt"] == batch["id"] for row in commands)
    assert batch["t0"] == commands[0]["t0"] and batch["t1"] == max(row["t1"] for row in commands)
    assert [row.get("q") for row in commands] == [None, None, None, None, 4000]
    assert ["1 waited for a slot", "muted"] in batch["p"] and ["1 failed", "fail"] in batch["p"]
    waits = [s for s in segs(builder, "coder") if s[2] == "wait"]
    assert any(caption == "waiting for 5 commands" for *_x, caption in waits)


def test_a_batch_is_seen_while_it_runs_before_bellos_record(tmp_path: Path) -> None:
    _engine, builder = build(batch_run(tmp_path / "proj", record=False).project)
    (batch,) = [row for row in builder.snapshot()["rows"] if row.get("k") == "batch"]
    assert len(batch["bm"]) == 5 and not any(row.get("q") for row in builder.snapshot()["rows"])


def test_a_distilled_log_carries_its_sizes_for_the_taper(tmp_path: Path) -> None:
    _engine, builder = build(batch_run(tmp_path / "proj", distill=True).project)
    row = one(builder, "Run pytest tests/part0")
    raw, read, when = row["ds"]
    assert (raw, read) == (31_200, 4_100) and when >= row["t1"]
    assert ["log 31.2 KB → 4.1 KB", "distill"] in row["p"]


def test_the_coder_waits_for_a_slow_distiller_before_it_reads_the_result(tmp_path: Path) -> None:
    """The distiller's first call loads its model (11 s in the real run): the coder gets the log only then."""
    run = RealRun(tmp_path / "proj")
    run.at(2)
    turn(run, "started")
    run.at(5)
    run.items += 1
    item = f"tool-{run.items:064x}"
    run.note("item/started", {"threadId": CODER, "turnId": run.turn, "item": {
        "type": "commandExecution", "command": "pytest", "cwd": "/w", "id": item, "status": "inProgress"}},
        thread=CODER, turn=run.turn, item=item)
    run.at(6)
    output = "".join(f"tests/test_{n}.py::test_case PASSED\n" for n in range(900)) + "1 failed, 899 passed in 0.9s\n"
    run.note("item/completed", {"threadId": CODER, "turnId": run.turn, "item": {
        "type": "commandExecution", "command": "pytest", "cwd": "/w", "id": item, "exitCode": 1,
        "aggregatedOutput": output, "status": "failed", "durationMs": 1000}}, thread=CODER, turn=run.turn, item=item)
    run.at(17)
    run.activity.client_event("distill", {"engine": "host", "thread": CODER, "turn": run.turn, "item": item,
                                          "outcome": "changed", "in_bytes": 31_200, "out_bytes": 4_100})
    run.at(19).message("One test fails.")
    _engine, builder = build(run.project)
    row = one(builder, "Run pytest")
    assert round(row["ds"][2] - row["t1"]) == 11
    waits = [(round(a), round(b), caption) for a, b, kind, caption in segs(builder, "coder") if kind == "wait"]
    assert (6, 17, "waiting for the log distiller") in waits


def test_a_compaction_runs_from_its_start_mark_to_its_receipt(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "proj", nnfc=True)
    run.at(2)
    turn(run, "started")
    run.activity.client_event("context", {"engine": "claude-code", "thread": CODER, "turn": run.turn, "prompt": 9_000,
                                          "input": 10, "cache_read": 8_000, "cache_write": 990})
    run.at(5).command("cat big.log", took=0.2)
    run.activity.client_event("context", {"engine": "claude-code", "thread": CODER, "turn": run.turn, "prompt": 15_100})
    run.at(8)
    run.activity.client_event("compaction.start", {"engine": "claude-code", "thread": CODER, "turn": run.turn,
                                                   "before": 15_100, "projected": 15_400, "threshold": 14_000,
                                                   "trigger": "threshold", "summarized_rounds": 3, "retained_rounds": 1})
    _engine, live = build(run.project)
    row = one(live, "Compress context with NNFC")
    assert row["st"] == "run" and row["t1"] is None and row["key"] == 1 and row["nb"] == 15_100
    assert segs(live, "coder")[-1][2:] == ("nnfc", "compressing its context")
    run.at(14).note("thread/contextCompacted", {"threadId": CODER, "previousTokens": 15_100, "freshTokens": 4_200,
                                                "summarizedRounds": 3, "retainedRounds": 1, "effectiveThresholdTokens": 14_000,
                                                "trigger": "threshold"}, thread=CODER)
    _engine, builder = build(run.project)
    rows = [r for r in builder.snapshot()["rows"] if r.get("k") == "nnfc"]
    assert len(rows) == 1, "one row for the start and its receipt"
    row = rows[0]
    assert round(row["t0"] - T0) == 8 and round(row["t1"] - T0) == 14
    assert (row["nb"], row["na"], row["st"]) == (15_100, 4_200, "ok")
    assert ("nnfc", "compressing its context") in [s[2:] for s in segs(builder, "coder")]
    points = builder.snapshot()["ctx"]["coder"]
    # Flat until the compaction starts, then down to what it left: the band shrinks while it runs.
    assert [value for _t, value in points] == [9_000, 15_100, 15_100, 4_200]
    assert [round(t - T0) for t, _v in points][2:] == [8, 14]
    assert builder.savings["nnfc_tokens"] == 15_100 - 4_200


def test_a_reviewers_compaction_is_a_step_on_its_own_lane_and_counts_once(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "proj", nnfc=True)
    run.at(2).write("textkit/slug.py")
    run.at(4).ready()
    run.at(5)
    run.wakes += 10
    wake = run.seq + run.wakes
    thread = f"c0c0{wake:04d}-0000-4000-8000-000000000002"
    summary = "Coder provided exact readiness marker; running configured final reviews."
    run.activity.review("started", "completion", wake=wake, seq=run.seq, model=REVIEW_MODEL, attempt=1, summary=summary)
    run.activity.bind("completion_review", thread)
    run.thread(thread, model=REVIEW_MODEL, effort="low", role="completion_review")
    run.at(7)
    run.activity.client_event("compaction.start", {"engine": "claude-code", "thread": thread, "turn": "review-turn",
                                                   "before": 26_500, "projected": 26_500, "threshold": 14_000,
                                                   "trigger": "threshold", "summarized_rounds": 1, "retained_rounds": 1})
    _engine, live = build(run.project)
    [row] = [r for r in live.snapshot()["rows"] if r.get("k") == "nnfc"]
    assert (row["a"], row["st"], row.get("key")) == ("completion", "run", 1), "it glows on the reviewer's lane while it runs"
    assert segs(live, "completion")[-1][2:] == ("nnfc", "compressing its context")
    run.at(15).note("thread/contextCompacted", {"threadId": thread, "previousTokens": 26_500, "freshTokens": 13_400,
                                                "summarizedRounds": 1, "retainedRounds": 1, "effectiveThresholdTokens": 14_000,
                                                "trigger": "threshold"}, thread=thread)
    run.at(18).wake("completion_review", thread, {"decision": "accept", "reason": "The work matches the task."},
                    {"current_summary": summary, "completion_attempt_count": 0}, wake=wake)
    run.activity.review("finished", "completion", wake=wake, seq=run.seq, model=REVIEW_MODEL, attempt=1, summary=summary,
                        decision="accept", reason="The work matches the task.", status="decision", latency_ms=13000)
    _engine, builder = build(run.project)
    [row] = [r for r in builder.snapshot()["rows"] if r.get("k") == "nnfc"]
    assert (row["a"], row["st"], row["nb"], row["na"]) == ("completion", "ok", 26_500, 13_400)
    assert (round(row["t0"] - T0), round(row["t1"] - T0)) == (7, 15)
    [review] = [r for r in builder.snapshot()["rows"] if r.get("k") == "review" and r.get("a") == "completion"]
    assert any(pill[0].startswith("NNFC") for pill in review.get("p", [])), "the review still lists it"
    kinds = [segment[2] for segment in segs(builder, "completion")]
    assert kinds[kinds.index("work"):kinds.index("work") + 3] == ["work", "nnfc", "work"]
    assert builder.savings["nnfc_tokens"] == 26_500 - 13_400 and builder.savings["nnfc_events"] == 1


def test_claude_codes_own_compaction_is_not_nnfc(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "proj")
    run.at(2)
    turn(run, "started")
    run.at(3)
    run.activity.client_event("compaction.start", {"engine": "claude-code", "own": True, "thread": CODER, "turn": run.turn})
    run.at(9)
    run.activity.client_event("compaction.own", {"engine": "claude-code", "thread": CODER, "turn": run.turn,
                                                 "before": 167_000, "trigger": "auto"})
    _engine, builder = build(run.project)
    row = one(builder, "Claude Code compacts its context")
    assert row["t1"] is not None and round(row["t1"] - row["t0"]) == 6
    assert builder.savings["nnfc_tokens"] == 0


def test_the_review_that_did_not_happen_is_on_the_completion_lane(tmp_path: Path) -> None:
    _engine, builder = build(team_run(tmp_path / "proj").project)
    finish = one(builder, "^Bello ends the run: review budget used up")
    end = one(builder, "^Done: review budget used up")
    ready = one(builder, "Declare ready again")
    assert finish["ga"] == "completion" and finish["sk"] == 1
    graph_edges = {(edge["f"], edge["to"]): edge["g"] for edge in builder.edges}
    assert graph_edges[(ready["id"], finish["id"])] == "skipped"
    assert graph_edges[(finish["id"], end["id"])] == "skipped"
    kinds = sorted(set(graph_edges.values()))
    assert kinds == ["deliver", "finish", "ready", "report", "result", "skipped", "spawn"] or "accept" in kinds


def test_a_finish_after_a_review_that_sent_nothing_follows_from_its_verdict(tmp_path: Path) -> None:
    """No new "ready" from the coder: the last review's verdict is what leaves Bello nothing to review."""
    project, sample_layout = scripted_runs.write("legacy-pi", tmp_path)
    files = RunFiles.for_project(project)
    engine = Engine(files, replay=ReplayReader(files, speed=0), sample_layout=sample_layout)
    for _ in range(5):
        engine.step()
    builder = engine.builder
    check = one(builder, "^Findings checked: nothing for the coder")
    finish = one(builder, "^Bello ends the run: nothing left for the coder")
    assert finish["sk"] == 1
    graph_edges = {(edge["f"], edge["to"]): edge["g"] for edge in builder.edges}
    assert graph_edges[(check["id"], finish["id"])] == "skipped"


def test_stage_visits_and_the_roles_that_are_off(tmp_path: Path) -> None:
    _engine, builder = build(team_run(tmp_path / "proj").project)
    visits = [(stage, round(a - T0), round(b - T0) if b else None, result) for stage, a, b, result in builder.run["visits"]]
    assert [visit[0] for visit in visits] == ["Coding", "Review", "Adversary", "Follow-up", "Done"]
    assert visits[1][3] == "accepted" and visits[-1][2] is None
    assert builder.run["roles"] == {"runtime": True, "triage": False, "completion": True, "adversary": True, "checker": True}

    plain = RealRun(tmp_path / "plain", completion_review=False, adversary=False)
    plain.at(2).ready()
    plain.at(3).review_disabled_finalize()
    plain.finish("complete", "completed normally")
    _engine, off = build(plain.project)
    assert off.run["roles"]["completion"] is False and off.run["roles"]["adversary"] is False
    assert "completion" not in off.agents, "an off role is no agent; the page draws its lane as off"
    finish = one(off, "Review is off")
    assert "ga" not in finish and "sk" not in finish


def test_a_returned_review_sends_the_stage_back_to_coding(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "proj")
    run.at(2).write("textkit/slug.py")
    run.at(4).ready()
    run.at(5)
    run.completion_review("return", reason="ß is dropped", message="Keep ß as ss.")
    run.at(9).deliver("Keep ß as ss.")
    run.at(12).write("textkit/slug.py")
    run.at(14).ready("Fixed. BELLO_READY_FOR_REVIEW")
    run.at(15)
    run.completion_review("accept", attempt=2)
    run.at(19).finish("complete", "accepted by completion_review: done", accepted=True)
    _engine, builder = build(run.project)
    visits = [(stage, result) for stage, _a, _b, result in builder.run["visits"]]
    assert visits[:4] == [("Coding", None), ("Review", "returned"), ("Coding", None), ("Review", "accepted")]
    returned = [edge for edge in builder.edges if edge["g"] == "ret"]
    assert len(returned) == 1
    completion = segs(builder, "completion")
    assert ("sleep", "sleeping until the coder says ready again") in [s[2:] for s in completion]


def test_an_operation_keeps_a_row_as_it_was_when_it_was_made(tmp_path: Path) -> None:
    """The log of operations must not change after the fact: a row op made when a check starts says the
    check runs, even after the check's verdict arrived (the row itself changes in place)."""

    _engine, builder = build(team_run(tmp_path / "proj").project)
    review = one(builder, "^Completion review: accept")
    made = [op[1] for _cursor, ops in builder.ops for op in ops if op[0] == "row" and op[1]["id"] == review["id"]]
    assert len(made) == 1
    assert "accept" not in made[0]["t"] and made[0].get("t1") is None
    assert any(pill[0] == "reviewing" for pill in made[0]["p"]), made[0]["p"]
    # Applied in order, as the page applies them, the operations still give the final rows.
    rebuilt: dict[str, dict[str, Any]] = {}
    for _cursor, ops in builder.ops:
        for op in ops:
            if op[0] == "row":
                rebuilt[op[1]["id"]] = dict(op[1])
            elif op[0] == "upd" and op[1] in rebuilt:
                rebuilt[op[1]].update(op[2])
    assert rebuilt == {row["id"]: row for row in builder.snapshot()["rows"]}


def test_a_reviewers_own_actions_are_terminal_rows_and_stay_folded_in_its_check(tmp_path: Path) -> None:
    """The terminal lists the reviewers' reads and commands under their names (rows marked ``rv`` with the
    check they belong to, never key steps); the check's row keeps them folded in its details."""

    _engine, builder = build(team_run(tmp_path / "proj").project)
    review = one(builder, "^Completion review: accept")
    adversary = one(builder, "^Adversary: report ready")
    checker = one(builder, "^Findings checked")
    own = {kind: [row for row in builder.snapshot()["rows"] if row.get("rv") == check["id"]]
           for kind, check in (("completion", review), ("adversary", adversary), ("checker", checker))}
    assert [(row["a"], row["k"], row["t"]) for row in own["completion"]] == [("completion", "exec", "Run python3 -m unittest")]
    # Its title is made once per command: the second probe reads "Rerun", as in the check's folded steps.
    assert [row["t"] for row in own["adversary"]] == ["Run a python3 snippet", "Rerun a python3 snippet"]
    assert [(row["a"], row["k"]) for row in own["checker"]] == [("checker", "read"), ("checker", "read")]
    for row in sum(own.values(), []):
        assert not row.get("key") and row["st"] == "ok" and row["t1"] is not None and row["s"] == "dot"
    # The checks themselves are unchanged: their steps folded in their details, counted on their pills.
    assert [step["title"] for step in builder.details[adversary["id"]]["steps"]] == [row["t"] for row in own["adversary"]]
    assert ["2 steps", "muted"] in adversary["p"] and ["1 step", "muted"] in review["p"]


def _review_with_messages(run: RealRun, messages: tuple[str, ...], last: str) -> str:
    """A completion review whose reviewer writes messages around its command (runtime_review.py), as
    ``RealRun.completion_review`` writes one, with its thread's messages in between."""

    run.wakes += 10
    wake = run.seq + run.wakes
    thread = f"c0c0{wake:04d}-0000-4000-8000-000000000002"
    summary = "Coder provided exact readiness marker; running configured final reviews."
    run.activity.review("started", "completion", wake=wake, seq=run.seq, model=REVIEW_MODEL, attempt=1, summary=summary)
    run.activity.bind("completion_review", thread)
    run.thread(thread, model=REVIEW_MODEL, effort="low", role="completion_review")
    for text in messages:
        run.message(text, thread=thread)
    run.command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK", thread=thread, took=2)
    run.message(last, thread=thread)
    run.wake("completion_review", thread, {"decision": "accept", "reason": "Tests pass."}, {"current_summary": summary}, wake=wake)
    run.activity.review("finished", "completion", wake=wake, seq=run.seq, model=REVIEW_MODEL, attempt=1, summary=summary,
                        decision="accept", reason="Tests pass.", status="decision", latency_ms=4000)
    run.log({"type": "completion_review_anchor", "decision": "accept", "wake_sequence": wake, "reason": "Tests pass.",
             "packet_mode": "full", "changed_files": [], "validation_ids": []})
    return thread


def test_a_reviewers_messages_are_rows_but_its_answer_is_its_checks_row(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "proj")
    run.at(2)
    turn(run, "started")
    run.at(5).command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK", took=0.2)
    run.at(8).ready()
    turn(run, "completed")
    run.at(9)
    _review_with_messages(run, ("I'll run the suite first.", '{"decision": "accept", "reason": "draft"}'),
                          last="Accepting: the suite passes and the task is done.")
    run.at(20).finish("complete", "completed normally", accepted=True)
    _engine, builder = build(run.project)
    review = one(builder, "^Completion review: accept")
    own = [row for row in builder.snapshot()["rows"] if row.get("rv") == review["id"]]
    assert [(row["k"], row["t"], bool(row.get("ans"))) for row in own] == [
        ("think", "I'll run the suite first.", False),
        ("exec", "Run python3 -m unittest", False),
        ("think", "Accepting: the suite passes and the task is done.", True),
    ], "a structured answer is no row; the last message is the check's answer, folded into its row"
    assert builder.details[review["id"]]["last_message"].startswith("Accepting")


def test_a_reviewers_command_is_a_running_row_until_it_ends(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "proj")
    run.at(2)
    turn(run, "started")
    run.at(4).ready()
    turn(run, "completed")
    run.at(5)
    run.activity.review("started", "completion", wake=50, seq=run.seq, model=REVIEW_MODEL, attempt=1, summary="Ready.")
    thread = "c0c00050-0000-4000-8000-000000000002"
    run.activity.bind("completion_review", thread)
    run.thread(thread, model=REVIEW_MODEL, effort="low", role="completion_review")
    run.at(6)
    run.note("item/started", {"threadId": thread, "turnId": "turn-review", "item": {
        "type": "commandExecution", "command": "python3 -m unittest", "id": "tool-review-1", "status": "inProgress"}},
        thread=thread, turn="turn-review", item="tool-review-1")
    _engine, builder = build(run.project)
    rows = [row for row in builder.snapshot()["rows"] if row.get("rv")]
    assert [(row["t"], row["st"], row["t1"], [pill[0] for pill in row["p"]]) for row in rows] == [
        ("Run python3 -m unittest", "run", None, ["running"])]
