"""Run map: normalizer, map builder, labels, savings and determinism.

The map is built the way the replay engine builds it: ``ReplayReader(speed=0)``
releases every record of a run folder, :class:`Normalizer` turns them into UI
events (version 1, ``supervisor/ui/schema/ui-event-v1.json``) and
:class:`MapBuilder` turns those into rows, edges, agents and savings, plus the
operation log the page replays.

Run folders come from four places:

* the deterministic, invented story written by the real writers
  (``tests/support/activity_story.py``);
* three scripted runs in the format of Bello 0.8.1 and earlier, written by the
  real writers (``tests/support/scripted_runs.py``);
* hand-built folders in the format of Bello versions without an activity log;
* short scripts written through the real :class:`supervisor.activity.ActivityLog`
  with a fixed clock (only ``.supervisor/activity.jsonl``).

Several tests pin defects found while writing this file (all fixed since).
"""
from __future__ import annotations

import copy
import json
import ntpath
import posixpath
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from jsonschema import Draft202012Validator

import supervisor.ui
from supervisor.activity import ActivityLog
from supervisor.schemas import AppEvent, AppEventSource
from supervisor.ui import labels as L
from supervisor.ui import mapbuilder
from supervisor.ui.mapbuilder import MapBuilder
from supervisor.ui.normalize import Normalizer
from supervisor.ui.safe_files import RunFiles
from supervisor.ui.sources import ReplayReader
from tests.support.activity_story import (CODER, CODER_MODEL, REVIEW_MODEL, RUN_ID, RUNTIME_MESSAGE, START, SUB1, SUB1_TASK,
                                         SUB2, TASK, write_run)

SCHEMA_PATH = Path(supervisor.ui.__file__).parent / "schema" / "ui-event-v1.json"
STORY_TASK_TITLE = "Task: build a Markdown table formatter"
ENGINE_NAMES = {"Codex", "Claude Code", "Pi", None}


# --------------------------------------------------------------------------- helpers

def read_events(project: Path) -> list[dict[str, Any]]:
    """Every UI event of a recorded run, in the order the replay engine applies them."""

    reader = ReplayReader(RunFiles.for_project(project), speed=0)
    batch = reader.poll()
    assert not batch.more, "speed 0 releases every record in the first poll"
    normalizer = Normalizer()
    return normalizer.feed_all(batch.records) + normalizer.feed_all(reader.final_docs())


def new_builder(project: Path, *, epoch: str | None = "test") -> MapBuilder:
    task = project / "TASK.md"
    return MapBuilder(task_text=task.read_text(encoding="utf-8") if task.exists() else None,
                      project_name=project.name, epoch=epoch)


def build_map(project: Path, events: list[dict[str, Any]], *, epoch: str | None = "test") -> MapBuilder:
    builder = new_builder(project, epoch=epoch)
    builder.apply(events)
    builder.flush()
    return builder


def write_story(project: Path) -> Path:
    with warnings.catch_warnings():
        # The story's last config update makes pydantic warn about a serializer value; harmless.
        warnings.simplefilter("ignore")
        return write_run(project)


def find_rows(rows: list[dict[str, Any]], title: str) -> list[dict[str, Any]]:
    return [row for row in rows if row.get("t") == title]


def one_row(rows: list[dict[str, Any]], title: str) -> dict[str, Any]:
    found = find_rows(rows, title)
    assert len(found) == 1, (title, [row.get("t") for row in rows])
    return found[0]


def index_of(rows: list[dict[str, Any]], row: dict[str, Any]) -> int:
    return [r["id"] for r in rows].index(row["id"])


def pill_texts(row: dict[str, Any]) -> list[str]:
    return [pill[0] for pill in row.get("p") or []]


def has_edge(snapshot: dict[str, Any], source: dict[str, Any], target: dict[str, Any], kind: str) -> bool:
    return any(e["f"] == source["id"] and e["to"] == target["id"] and e["k"] == kind for e in snapshot["edges"])


def block(details: dict[str, Any], kind: str, label: str | None = None) -> dict[str, Any]:
    found = [b for b in details["blocks"] if b["type"] == kind and (label is None or b.get("label") == label)]
    assert found, (kind, label, [b["type"] for b in details["blocks"]])
    return found[0]


def savings_part(snapshot: dict[str, Any], key: str) -> dict[str, Any]:
    [part] = [part for part in snapshot["savings"]["parts"] if part["key"] == key]
    return part


def agent_rows(snapshot: dict[str, Any], agent_id: str) -> list[dict[str, Any]]:
    return [row for row in snapshot["rows"] if row.get("a") == agent_id]


@dataclass
class Built:
    project: Path
    events: list[dict[str, Any]]
    builder: MapBuilder

    @property
    def snapshot(self) -> dict[str, Any]:
        return self.builder.snapshot()

    @property
    def rows(self) -> list[dict[str, Any]]:
        return self.builder.snapshot()["rows"]


@pytest.fixture(scope="module")
def validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def schema_errors(validator: Draft202012Validator, events: list[dict[str, Any]]) -> list[str]:
    return [f"{event.get('cursor')} {event.get('kind')}: {error.message}"
            for event in events for error in validator.iter_errors(event)]


@pytest.fixture(scope="module")
def story(tmp_path_factory: pytest.TempPathFactory) -> Built:
    project = write_story(tmp_path_factory.mktemp("story") / "proj")
    events = read_events(project)
    return Built(project, events, build_map(project, events))


class ClientModel:
    """The data half of ``MapModel.apply`` in ``supervisor/ui/static/model.js``.

    The page also keeps view state (filters, expanded groups, layout); only what
    the operations change is mirrored. Unlike the page, an update for a row the
    client never received is recorded instead of silently skipped.
    """

    def __init__(self) -> None:
        self.run: dict[str, Any] = {}
        self.agents: dict[str, dict[str, Any]] = {}
        self.rows: list[dict[str, Any]] = []
        self.by_id: dict[str, dict[str, Any]] = {}
        self.edges: list[dict[str, Any]] = []
        self.now: dict[str, Any] = {}
        self.savings: dict[str, Any] = {}
        self.segs: dict[str, list[Any]] = {}
        self.ctx: dict[str, list[Any]] = {}
        self.ticks: list[dict[str, Any]] = []
        self.orphan_updates: list[str] = []

    def apply(self, ops: list[list[Any]]) -> None:
        for op in copy.deepcopy(ops):
            kind = op[0]
            if kind == "run":
                self.run.update(op[1])
            elif kind == "agent":
                if op[1]["id"] in self.agents:
                    self.agents[op[1]["id"]].update(op[1])
                else:
                    self.agents[op[1]["id"]] = op[1]
            elif kind == "row":
                self.rows.append(op[1])
                self.by_id[op[1]["id"]] = op[1]
            elif kind == "upd":
                node = self.by_id.get(op[1])
                if node is None:
                    self.orphan_updates.append(op[1])
                else:
                    node.update(op[2])
            elif kind == "edge":
                self.edges.append(op[1])
            elif kind == "now":
                self.now = op[1]
            elif kind == "savings":
                self.savings = op[1]
            elif kind == "segs":
                # An agent's track: its segments from an index on.
                self.segs[op[1]] = self.segs.get(op[1], [])[: op[2]] + op[3]
            elif kind == "ctx":
                # Context points: appended from an index (None: the whole list again).
                start = op[2]
                self.ctx[op[1]] = ([] if start is None else self.ctx.get(op[1], [])[:start]) + op[3]
            elif kind == "tick":
                self.ticks.append(op[1])
            elif kind == "narr":
                pass
            else:
                raise AssertionError(f"an operation the page does not know: {kind!r}")

    def apply_batches(self, batches: list[Any]) -> None:
        for _cursor, ops in batches:
            self.apply(ops)

    def assert_matches(self, snapshot: dict[str, Any]) -> None:
        snapshot = json.loads(json.dumps(snapshot))
        assert not self.orphan_updates
        assert self.rows == snapshot["rows"]
        assert self.edges == snapshot["edges"]
        assert self.now == snapshot["now"]
        assert self.savings == snapshot["savings"]
        assert self.segs == snapshot["segs"]
        assert self.ctx == snapshot["ctx"]
        assert self.ticks == snapshot["ticks"]
        assert sorted(self.agents) == sorted(agent["id"] for agent in snapshot["agents"])
        assert [self.agents[agent["id"]] for agent in snapshot["agents"]] == snapshot["agents"]
        # Every run field the operations set holds its final value.
        assert {key: snapshot["run"].get(key) for key in self.run} == self.run


@dataclass
class Incremental:
    builder: MapBuilder
    wire: list[tuple[int, list[Any]]]  # each flushed batch as JSON, copied when it was flushed


@pytest.fixture(scope="module")
def incremental(story: Built) -> Incremental:
    """The story applied one event per ``apply()`` + ``flush()``, like a live run."""

    builder = new_builder(story.project, epoch="incremental")
    wire: list[tuple[int, list[Any]]] = []
    for event in story.events:
        builder.apply([event])
        for cursor, ops in builder.flush():
            wire.append((cursor, json.loads(json.dumps(ops))))
    return Incremental(builder, wire)


# --- activity scripts ------------------------------------------------------------

T0 = 1_800_000_000.0
LEAD = "1ead0000-0000-4000-8000-000000000001"


class _Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> float:
        return self.now


class ActivityScript:
    """A short run written through the real ActivityLog with a fixed clock.

    Only ``.supervisor/activity.jsonl`` is written; the map takes the coder from
    its ``thread`` and ``bind`` records. Times passed to :meth:`at` are seconds
    after ``T0`` and must not go backwards.
    """

    def __init__(self, project: Path, task: str = "# Tidy the parser\n\nMake the parser errors readable.\n"):
        self.project = project
        state = project / ".supervisor"
        state.mkdir(parents=True)
        (project / "TASK.md").write_text(task, encoding="utf-8")
        self.clock = _Clock()
        self.log = ActivityLog(state / "activity.jsonl", enabled=True, clock=self.clock)
        self.log.arm(run_id="run-script", mode="fresh", generation=0, first_seq=0)
        self.seq = 0
        self.items = 0
        self.thread(LEAD, role="coder")
        self.log.bind("coder", LEAD, generation=0)

    def at(self, seconds: float) -> "ActivityScript":
        assert T0 + seconds >= self.clock.now, "scripts run forward in time"
        self.clock.now = T0 + seconds
        return self

    def note(self, method: str, params: dict[str, Any], *, thread: str | None = None, turn: str | None = None,
             item: str | None = None, identity: dict[str, Any] | None = None) -> int:
        self.seq += 1
        self.log.notification(method, params, seq=self.seq, thread_id=thread, turn_id=turn, item_id=item, identity=identity)
        return self.seq

    def thread(self, thread: str, *, role: str = "coder", parent: str | None = None,
               model: str = "openai-codex/gpt-6.2-sol", engine: str = "codex") -> None:
        self.note("thread/started", {"threadId": thread, "thread": {"id": thread, "model": model, "parentThreadId": parent}},
                  thread=thread, identity={"engine": engine, "model": model, "role": role, "parent": parent})

    def spawn(self, child: str, task: str, *, parent: str = LEAD) -> "ActivityScript":
        self.thread(child, parent=parent, model="claude-code/claude-sonnet-5", engine="claude-code")
        self.log.client_event("spawn", {"parent": parent, "child": child, "message": task,
                                        "model": "claude-code/claude-sonnet-5", "effort": "medium"})
        return self

    def close(self, child: str, *, parent: str = LEAD) -> "ActivityScript":
        self.log.client_event("child.close", {"parent": parent, "child": child})
        self.note("thread/closed", {"threadId": child}, thread=child)
        return self

    def result(self, child: str, text: str, *, parent: str = LEAD) -> "ActivityScript":
        """The subagent's last message and its result reaching the parent (the thread stays open)."""

        self.say(text, thread=child)
        self.log.client_event("child.result", {"parent": parent, "child": child, "findings": [text]})
        return self

    def plan(self, *steps: tuple[str, str], thread: str = LEAD) -> "ActivityScript":
        self.note("turn/plan/updated", {"threadId": thread, "turnId": "turn-1",
                                       "plan": [{"step": step, "status": status} for step, status in steps]},
                  thread=thread, turn="turn-1")
        return self

    def begin(self, item: dict[str, Any], *, thread: str = LEAD) -> str:
        self.items += 1
        item_id = f"item-{self.items}"
        self.note("item/started", {"threadId": thread, "turnId": "turn-1", "item": {**item, "id": item_id, "status": "inProgress"}},
                  thread=thread, turn="turn-1", item=item_id)
        return item_id

    def end(self, item_id: str, item: dict[str, Any], *, thread: str = LEAD) -> None:
        done = {**item, "id": item_id}
        done.setdefault("status", "completed")
        self.note("item/completed", {"threadId": thread, "turnId": "turn-1", "item": done}, thread=thread, turn="turn-1", item=item_id)

    def command(self, command: str, *, thread: str = LEAD, exit_code: int = 0, output: str = "", took: float = 1.0) -> str:
        item = {"type": "commandExecution", "command": command, "cwd": "/work"}
        item_id = self.begin(item, thread=thread)
        self.clock.now += took
        self.end(item_id, {**item, "exitCode": exit_code, "aggregatedOutput": output}, thread=thread)
        return item_id

    def write(self, *paths: str, thread: str = LEAD) -> str:
        item = {"type": "fileChange", "changes": [{"path": path, "kind": {"type": "update"}} for path in paths]}
        item_id = self.begin(item, thread=thread)
        self.clock.now += 1.0
        self.end(item_id, item, thread=thread)
        return item_id

    def web(self, query: str, *, thread: str = LEAD) -> str:
        item = {"type": "webSearch", "query": query}
        item_id = self.begin(item, thread=thread)
        self.clock.now += 1.0
        self.end(item_id, item, thread=thread)
        return item_id

    def say(self, text: str, *, thread: str = LEAD) -> str:
        self.items += 1
        item_id = f"item-{self.items}"
        self.note("item/completed", {"threadId": thread, "turnId": "turn-1", "item": {"id": item_id, "type": "agentMessage", "text": text}},
                  thread=thread, turn="turn-1", item=item_id)
        return item_id

    def events(self) -> list[dict[str, Any]]:
        return read_events(self.project)

    def build(self) -> MapBuilder:
        return build_map(self.project, self.events())


def ws(path: str) -> str:
    """A path inside Bello's snapshot workspace (titles show the project-relative part)."""

    return f"/private/tmp/bello-demo/workspace/{path}"


# =========================================================================== 1. schema

def test_story_events_match_the_v1_schema(story: Built, validator: Draft202012Validator) -> None:
    events = story.events
    assert len(events) > 100
    assert schema_errors(validator, events) == []
    assert json.loads(json.dumps(events)) == events, "UI events are plain JSON"
    kinds = {event["kind"] for event in events}
    # The schema check covers every source the story writes.
    assert {"run.meta", "run.config", "thread.started", "thread.bound", "turn.started", "item.started", "item.finished",
            "usage.thread", "subagent.spawned", "subagent.result", "subagent.closed", "coder.distill", "coder.job",
            "triage.started", "triage.decision", "runtime.review.started", "runtime.review.finished", "mark.deliver",
            "mark.ready", "completion.review.started", "completion.review.finished", "completion.anchor",
            "adversary.started", "adversary.report", "adversary.normalized", "controller.adversary.report_ready",
            "controller.completion.accept", "run.patch_applied"} <= kinds


def test_story_event_envelopes(story: Built) -> None:
    events = story.events
    cursors = [event["cursor"] for event in events]
    assert len(set(cursors)) == len(cursors), "cursors are unique within a run"
    for event in events:
        assert 0 < len(event["summary"]) <= 200, event
        assert "\n" not in event["summary"], event
    # Documents come before the first record and at the end; everything else at its recorded time
    # (the activity log header at START, the applied patch 2102 s later).
    meta = next(event for event in events if event["kind"] == "run.meta")
    assert meta["ts"] == START
    assert START - 60 < min(event["ts"] for event in events) < START
    assert max(event["ts"] for event in events) == START + 2102
    first_records = events[: events.index(meta)]
    assert first_records and all(event["kind"].startswith("run.") for event in first_records)
    # The run id is known from the activity log header on.
    assert {event["run"] for event in events} == {"", RUN_ID}
    assert meta["run"] == RUN_ID
    assert all(event["run"] == RUN_ID for event in events[events.index(meta):])


def test_story_event_roles_and_actors(story: Built) -> None:
    by_prefix = {"triage.": "triage", "runtime.review.": "runtime", "completion.review.": "completion",
                 "adversary.": "adversary", "controller.adversary.": "adversary", "controller.completion.": "completion"}
    for event in story.events:
        for prefix, role in by_prefix.items():
            if event["kind"].startswith(prefix):
                assert event["role"] == role, event
    sub_items = [e for e in story.events if e["kind"].startswith("item.") and (e["actor"] or {}).get("thread") in {SUB1, SUB2}]
    assert sub_items
    for event in sub_items:
        assert event["role"] == "subagent"
        assert event["actor"]["subagent"] is True
        assert event["actor"]["parent"] == CODER
        assert event["actor"]["model"] == REVIEW_MODEL
    coder_items = [e for e in story.events if e["kind"].startswith("item.") and (e["actor"] or {}).get("thread") == CODER]
    assert coder_items and {e["role"] for e in coder_items} == {"coder"}
    assert {e["actor"]["engine"] for e in coder_items} == {"codex"}


# --- hand-built folders ------------------------------------------------------------

OLD_T0 = 1_780_000_000.0
OLD_CODER = "0c0de000-0000-4000-8000-0000000000c1"


def iso(at: float, t0: float = OLD_T0) -> str:
    return datetime.fromtimestamp(t0 + at, timezone.utc).isoformat()


def app_event(seq: int, at: float, event_type: str, *, source: AppEventSource = AppEventSource.APP_SERVER,
              thread: str | None = None, turn: str | None = None, item: str | None = None, reason: str | None = None,
              decision: Any = None, payload: dict[str, Any] | None = None) -> AppEvent:
    return AppEvent(sequence=seq, timestamp=datetime.fromtimestamp(OLD_T0 + at, timezone.utc), generation=0,
                    source=source, event_type=event_type, thread_id=thread, turn_id=turn, item_id=item,
                    decision=decision, reason=reason, payload=payload or {})


def old_config(**overrides: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "status": "running", "task": "TASK.md", "task_path": "TASK.md", "project_root": "/projects/login",
        "generation": 0, "restart_count": 0, "coder_thread_id": OLD_CODER,
        "coder_model": "openai-codex/gpt-6.2-sol", "coder_intelligence": "high",
        "runtime_model": "openai-codex/gpt-5.6-luna", "runtime_intelligence": "high", "runtime_enabled": True,
        "cheap_runtime": True, "completion_review_enabled": True, "completion_model": "claude-code/claude-sonnet-5",
        "adversary": False, "max_adversary_runs": 0,
        "no_need_for_context": {"enabled": True, "threshold_tokens": 32000}, "log_distiller": {"enabled": True},
    }
    config.update(overrides)
    return config


def write_folder(project: Path, *, task: str, config: dict[str, Any], events: list[AppEvent],
                 trace: Sequence[dict[str, Any]] = (), log: Sequence[dict[str, Any]] = ()) -> Path:
    """A ``.supervisor`` folder as a Bello without the activity log leaves it."""

    state = project / ".supervisor"
    state.mkdir(parents=True)
    (project / "TASK.md").write_text(task, encoding="utf-8")
    (state / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    (state / "events.jsonl").write_text("".join(event.model_dump_json() + "\n" for event in events), encoding="utf-8")
    for name, rows in (("runtime_trace.jsonl", trace), ("log.jsonl", log)):
        if rows:
            (state / name).write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows), encoding="utf-8")
    return project


def test_unknown_controller_event_renders_from_its_summary(tmp_path: Path, validator: Draft202012Validator) -> None:
    long_reason = "Very long explanation. " * 200
    project = write_folder(tmp_path / "proj", task="# Fix the login bug\n", config=old_config(), events=[
        app_event(1, 0, "thread/started", thread=OLD_CODER),
        app_event(2, 5, "brand/new_thing", source=AppEventSource.SUPERVISOR, reason="A newer Bello noted something."),
        app_event(3, 9, "brand/long_story", source=AppEventSource.SUPERVISOR, reason=long_reason),
    ])
    events = read_events(project)
    assert schema_errors(validator, events) == []
    unknown = [event for event in events if event["kind"].startswith("controller.")]
    assert [event["kind"] for event in unknown] == ["controller.brand.new_thing", "controller.brand.long_story"]
    first, long_one = unknown
    assert first["summary"] == "brand/new_thing: A newer Bello noted something."
    assert first["seq"] == 2 and first["role"] == "system"
    assert first["data"]["event_type"] == "brand/new_thing"
    assert len(long_one["summary"]) == 200 and long_one["summary"].endswith("…")
    assert long_one["summary"].startswith("brand/long_story: Very long explanation.")

    builder = build_map(project, events)
    rows = builder.snapshot()["rows"]
    node = one_row(rows, first["summary"])
    assert node["k"] == "unknown"
    details = builder.node_details(node["id"])
    assert details["title"] == first["summary"]
    assert details["kindLabel"] == "event"
    long_node = next(row for row in rows if row.get("t", "").startswith("brand/long_story:"))
    assert len(long_node["t"]) <= L.TITLE_LIMIT and long_node["t"].endswith("…")


@pytest.mark.parametrize("event_type", ["provider/http_429_retry", "brand/new-thing"])
def test_unknown_controller_event_kinds_stay_schema_valid(tmp_path: Path, validator: Draft202012Validator,
                                                          event_type: str) -> None:
    project = write_folder(tmp_path / "proj", task="# Fix the login bug\n", config=old_config(), events=[
        app_event(1, 0, "thread/started", thread=OLD_CODER),
        app_event(2, 5, event_type, source=AppEventSource.SUPERVISOR, reason="Something new."),
    ])
    events = read_events(project)
    assert any(event["kind"].startswith("controller.") for event in events)
    assert schema_errors(validator, events) == []


# =========================================================================== 2. determinism

def outline(rows: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [(row["id"], row.get("t"), row.get("k"), row.get("l"), row.get("p"), row.get("t0")) for row in rows]


def test_incremental_build_matches_the_batch_build(story: Built, incremental: Incremental) -> None:
    batch, live = story.builder.snapshot(), incremental.builder.snapshot()
    assert outline(live["rows"]) == outline(batch["rows"])
    assert live["rows"] == batch["rows"]
    assert live["edges"] == batch["edges"]
    assert live["agents"] == batch["agents"]
    assert live["savings"] == batch["savings"]
    assert live["now"] == batch["now"]
    assert live["run"] == batch["run"]
    # At most one batch per event in the live build (events that change nothing send nothing),
    # a single batch in the other.
    assert story.builder.cursor == 0
    assert 0 < incremental.builder.cursor <= len(story.events) - 1
    assert all(ops for _cursor, ops in incremental.wire)
    # The panel shows the same details either way.
    for row in batch["rows"]:
        assert incremental.builder.node_details(row["id"]) == story.builder.node_details(row["id"]), row["id"]
    for agent in batch["agents"]:
        assert incremental.builder.agent_details(agent["id"]) == story.builder.agent_details(agent["id"])


def test_apply_leaves_its_events_untouched(story: Built) -> None:
    # The fixtures share one event list between builders; apply() must only read it.
    events = read_events(story.project)
    before = json.dumps(events, sort_keys=True)
    one_by_one = new_builder(story.project)
    for event in events:
        one_by_one.apply([event])
    new_builder(story.project).apply(events)
    assert json.dumps(events, sort_keys=True) == before


def test_two_fresh_builds_differ_only_in_epoch(story: Built) -> None:
    first = build_map(story.project, read_events(story.project), epoch=None).snapshot()
    second = build_map(story.project, read_events(story.project), epoch=None).snapshot()
    assert first["epoch"] and second["epoch"] and first["epoch"] != second["epoch"]
    first.pop("epoch")
    second.pop("epoch")
    assert first == second
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


# =========================================================================== 3. operation log

def test_operation_log_replays_to_the_snapshot(incremental: Incremental) -> None:
    builder = incremental.builder
    snapshot = builder.snapshot()
    # Batches exactly as a client received them at flush time.
    wire_model = ClientModel()
    wire_model.apply_batches(incremental.wire)
    wire_model.assert_matches(snapshot)
    # And the retained log itself. Its row operations hold the builder's live rows, so
    # the copies taken at flush time above are the stricter check.
    log_model = ClientModel()
    log_model.apply_batches(json.loads(json.dumps(builder.ops)))
    log_model.assert_matches(snapshot)
    assert [cursor for cursor, _ in builder.ops] == list(range(builder.cursor + 1))
    assert [cursor for cursor, _ in incremental.wire] == list(range(builder.cursor + 1))


def test_operation_log_of_a_batch_build_replays_to_the_snapshot(story: Built) -> None:
    model = ClientModel()
    model.apply_batches(json.loads(json.dumps(story.builder.ops)))
    model.assert_matches(story.builder.snapshot())


def test_ops_since_returns_only_later_batches(incremental: Incremental) -> None:
    builder = incremental.builder
    last = builder.cursor
    snapshot = builder.snapshot()
    assert builder.ops_since(last) == []
    assert builder.ops_since(last + 5) == []
    for cursor in (-1, 0, 1, last // 3, last // 2, last - 1):
        later = builder.ops_since(cursor)
        assert later is not None
        assert [c for c, _ in later] == list(range(cursor + 1, last + 1))
        # A page that applied the batches up to the cursor resumes with the later ones.
        model = ClientModel()
        model.apply_batches(incremental.wire[: cursor + 1])
        model.apply_batches(json.loads(json.dumps(later)))
        model.assert_matches(snapshot)


def bare_event(kind: str, ts: float, n: int) -> dict[str, Any]:
    return {"v": 1, "cursor": f"test:{n}", "run": "", "ts": ts, "gen": 0, "seq": None, "kind": kind, "role": "system",
            "actor": None, "summary": kind, "severity": "debug", "refs": {}, "data": {}}


def test_ops_since_a_cursor_older_than_the_retained_log_is_none(validator: Draft202012Validator) -> None:
    validator.validate(bare_event("thread.status", T0, 0))
    builder = MapBuilder(epoch="trim")
    for n in range(100_000):
        builder.apply([bare_event("thread.status", T0 + n, n)])
        builder.flush()
        if builder.ops[0][0] > 0:
            break
    oldest = builder.ops[0][0]
    assert oldest > 0, "the log keeps a bounded number of batches"
    assert builder.ops[-1][0] == builder.cursor
    assert builder.ops_since(oldest - 1) == builder.ops  # the page has everything before the oldest kept batch
    assert builder.ops_since(oldest - 2) is None
    assert builder.ops_since(0) is None
    assert builder.ops_since(-1) is None
    assert [c for c, _ in builder.ops_since(builder.cursor - 3)] == [builder.cursor - 2, builder.cursor - 1, builder.cursor]
    assert builder.ops_since(builder.cursor) == []


# =========================================================================== 4. the story

def test_story_root_is_the_task(story: Built) -> None:
    rows = story.rows
    root = rows[0]
    assert root["k"] == "task" and root["a"] == "task" and root["l"] == 1
    assert root["t"].startswith(STORY_TASK_TITLE)
    assert root["ts"] == "task"
    assert story.snapshot["run"]["task"] == "Build a Markdown table formatter"
    assert story.snapshot["run"]["id"] == RUN_ID
    assert story.snapshot["run"]["status"] == "complete" and story.snapshot["run"]["live"] is False


def test_story_spawns_two_subagents_on_their_own_lanes(story: Built) -> None:
    snapshot, rows = story.snapshot, story.rows
    spawn = one_row(rows, "Spawn 2 subagents")
    assert spawn["a"] == "coder" and spawn["l"] == 1 and spawn["k"] == "spawn"
    spawn_edges = [e for e in snapshot["edges"] if e["f"] == spawn["id"] and e["k"] == "spawn"]
    assert len(spawn_edges) == 2
    by_id = {row["id"]: row for row in rows}
    starts = [by_id[e["to"]] for e in spawn_edges]
    assert {start["a"] for start in starts} == {f"sub:{SUB1}", f"sub:{SUB2}"}
    assert all(start["k"] == "spawned" and start["l"] >= 2 and start["key"] == 1 for start in starts)
    assert len({start["l"] for start in starts}) == 2, "each subagent has its own lane"
    start1 = next(start for start in starts if start["a"] == f"sub:{SUB1}")
    # Named by start order; the first words of its task are the subtitle.
    assert start1["t"] == "Subagent 1 starts"
    assert start1["sub"] == "Survey how common Markdown renderers treat tables: alignment…"
    names = {agent["id"]: (agent["name"], agent["short"], agent["tag"], agent["subtitle"]) for agent in snapshot["agents"]}
    assert names[f"sub:{SUB1}"] == ("Subagent 1", "Sub 1", "SUB 1", start1["sub"])
    assert names[f"sub:{SUB2}"][:3] == ("Subagent 2", "Sub 2", "SUB 2")
    lanes = {agent["id"]: agent["lane"] for agent in snapshot["agents"]}
    for sub in (SUB1, SUB2):
        assert {row["l"] for row in agent_rows(snapshot, f"sub:{sub}")} == {lanes[f"sub:{sub}"]}
    # Each result comes back to the trunk as a result edge into a "Get the result" node.
    results = [e for e in snapshot["edges"] if e["k"] == "result"]
    assert len(results) == 2
    for edge in results:
        assert by_id[edge["f"]]["a"].startswith("sub:")
        assert by_id[edge["to"]]["a"] == "coder" and by_id[edge["to"]]["t"] in {"Result from Subagent 1",
                                                                                  "Result from Subagent 2"}
        assert by_id[edge["to"]]["key"] == 1
    details = story.builder.node_details(spawn["id"])
    spawned = block(details, "spawns")["items"]
    assert [item["agent"] for item in spawned] == [f"sub:{SUB1}", f"sub:{SUB2}"]
    assert all(item["task"] for item in spawned)


def test_story_first_look_steps_are_rows_of_their_own_and_not_key_steps(story: Built) -> None:
    read, listing = one_row(story.rows, "Read TASK.md"), one_row(story.rows, "List files")
    assert (read["a"], read["k"], listing["k"]) == ("coder", "read", "list")
    assert index_of(story.rows, listing) == index_of(story.rows, read) + 1
    assert not read.get("key") and not listing.get("key")
    assert not any("g" in row for row in story.rows), "nothing is folded into group rows"
    assert block(story.builder.node_details(read["id"]), "command")["cmd"] == "sed -n '1,200p' TASK.md"


def test_story_key_steps(story: Built) -> None:
    """The map draws the key steps; every row (key or not) is a line in the terminal."""

    keys = [(row["a"], row["t"]) for row in story.rows if row.get("key")]
    assert keys == [
        ("task", "Task: build a Markdown table formatter"),
        ("coder", "Spawn 2 subagents"),
        (f"sub:{SUB1}", "Subagent 1 starts"),
        (f"sub:{SUB2}", "Subagent 2 starts"),
        ("triage", "Triage: file change, no wake"),
        ("coder", "Run npm test"),
        ("coder", "Result from Subagent 2"),
        ("triage", "Triage: tests failed, no wake"),
        ("coder", "Rerun npm test"),
        ("triage", "Triage: repeated failure, wake the runtime"),
        ("runtime", "Runtime steps in (wake #236)"),
        ("coder", "Read the runtime intervention"),
        ("coder", "Compress context with NNFC"),  # a compression is a key step: the graph shows it glow
        ("coder", "Result from Subagent 1"),
        ("coder", "Run node test/format.test.js"),
        ("coder", "Declare ready"),
        ("completion", "Completion review: accept, attempt 1"),
        ("adversary", "Adversary: report ready"),
        ("checker", "Findings checked: 2 findings kept · 1 observation passed on"),
        ("coder", "Read the adversary's findings"),
        ("triage", "Triage: large diff, no wake"),
        ("coder", "Run node test/run-tests.js"),
        ("coder", "Declare ready again"),
        ("completion", "Completion review: accept, attempt 2"),
        ("bello", "Patch applied to the workspace"),
        ("bello", "Done: accepted by completion review"),
    ]
    small = {row["k"] for row in story.rows if not row.get("key") and not row.get("h")}
    assert small == {"read", "list", "web", "think", "write", "send", "exec"}  # a compression that ran is a key step
    # A supervisor's signal goes to the coder's next key step, never to a small step.
    by_id = {row["id"]: row for row in story.rows}
    for edge in story.snapshot["edges"]:
        if edge["k"] == "signal":
            assert by_id[edge["to"]].get("key") == 1, edge


def test_story_npm_test_node(story: Built) -> None:
    rows = story.rows
    npm = one_row(rows, "Run npm test")
    rerun = one_row(rows, "Rerun npm test")
    assert index_of(rows, npm) < index_of(rows, rerun)
    assert npm["a"] == "coder" and npm["l"] == 1 and npm["st"] == "fail"
    assert ["exit 1 · 7 of 9 pass", "fail"] == npm["p"][0][:2]
    assert "log 31.2 KB → 4.1 KB" in pill_texts(npm)
    assert {"exit 1 · 7 of 9 pass", "log 30.9 KB → 4.0 KB"} <= set(pill_texts(rerun))

    details = story.builder.node_details(npm["id"])
    command = block(details, "command")
    assert command["cmd"] == "npm test", "the /bin/zsh -lc wrapper is removed"
    assert command["result"] == "exit 1 · 7 of 9 pass" and command["resultColor"] == "fail"
    assert "Smart Execution" not in command["label"], "native Codex runs its own tools: no queue records"
    check = one_row(rows, "Run node scripts/edge-matrix.js")
    queued = block(story.builder.node_details(check["id"]), "command")
    assert queued["label"] == "Command · Smart Execution"
    assert "Smart Execution queued it for 1.1 s until a slot was free." in queued["note"]
    bars = block(details, "bars", "Log distiller")
    assert (bars["a"], bars["b"], bars["unit"]) == (31240, 4120, "bytes")
    agent = block(details, "agent")
    assert agent["role"] == "coder" and agent["model"] == CODER_MODEL and agent["ctxLimit"] == 36000
    assert details["statusText"] == "failed"
    assert "7 of 9 tests passed" in details["text"]


def test_story_triage_on_the_watch_lane(story: Built) -> None:
    snapshot, rows = story.snapshot, story.rows
    quiet = one_row(rows, "Triage: tests failed, no wake")
    loud = one_row(rows, "Triage: repeated failure, wake the runtime")
    for node in (quiet, loud):
        assert node["a"] == "triage" and node["l"] == 0
    assert pill_texts(quiet) == ["no wake"] and pill_texts(loud) == ["escalate"]
    assert has_edge(snapshot, one_row(rows, "Run npm test"), quiet, "trigger")
    assert has_edge(snapshot, one_row(rows, "Rerun npm test"), loud, "trigger")
    quiet_details = story.builder.node_details(quiet["id"])
    assert block(quiet_details, "kv", "Skipped runtime wake")["items"][0][1] == "42,000 characters"


def test_story_runtime_intervention_reaches_the_coder(story: Built) -> None:
    snapshot, rows = story.snapshot, story.rows
    runtime = one_row(rows, "Runtime steps in (wake #236)")
    assert runtime["a"] == "runtime" and runtime["l"] == 0
    reader = one_row(rows, "Read the runtime intervention")
    after = rows[index_of(rows, runtime) + 1:]
    assert next(row for row in after if row.get("a") == "coder") is reader
    assert has_edge(snapshot, runtime, reader, "signal")
    assert has_edge(snapshot, one_row(rows, "Triage: repeated failure, wake the runtime"), runtime, "signal")

    details = story.builder.node_details(runtime["id"])
    decision = block(details, "decision")
    assert decision["decision"] == "intervene"
    assert decision["message"] == RUNTIME_MESSAGE
    recorded = [e["data"].get("message") for e in story.events if e["kind"] == "runtime.review.finished"]
    assert RUNTIME_MESSAGE in recorded
    assert details["kindLabel"] == "intervention"
    reader_details = story.builder.node_details(reader["id"])
    assert block(reader_details, "quote", "Message")["text"] == RUNTIME_MESSAGE


def test_story_native_compaction(story: Built) -> None:
    [node] = [row for row in story.rows if "41.9k → 11.4k tok" in pill_texts(row)]
    assert node["a"] == "coder" and node["l"] == 1 and node["k"] == "nnfc"
    assert node["t"] == "Compress context with NNFC"
    bars = block(story.builder.node_details(node["id"]), "bars", "No Need For Context")
    assert (bars["a"], bars["b"]) == (41850, 11420)


def test_story_milestones_in_order(story: Built) -> None:
    snapshot, rows = story.snapshot, story.rows
    titles = ["Declare ready", "Completion review: accept, attempt 1", "Adversary: report ready",
              "Findings checked: 2 findings kept · 1 observation passed on", "Declare ready again",
              "Completion review: accept, attempt 2", "Patch applied to the workspace"]
    positions = [index_of(rows, one_row(rows, title)) for title in titles]
    assert positions == sorted(positions)
    ready, review1, adversary, checker, ready2, review2, patch = (one_row(rows, title) for title in titles)
    assert ready["a"] == ready2["a"] == "coder"
    assert review1["a"] == review2["a"] == "completion" and review1["l"] == 0
    assert adversary["a"] == "adversary" and adversary["l"] == 0
    assert checker["a"] == "checker" and checker["l"] == 0
    # Between the adversary's row and the checker's: only the adversary's own actions (terminal rows).
    between = rows[positions[2] + 1:positions[3]]
    assert all(row.get("rv") == adversary["id"] for row in between), [(row["t"], row.get("rv")) for row in between]
    end = one_row(rows, "Done: accepted by completion review")
    assert rows[-2]["id"] == patch["id"] and rows[-1]["id"] == end["id"] and end["k"] == "end"
    assert has_edge(snapshot, ready, review1, "signal")
    assert has_edge(snapshot, review1, adversary, "signal")
    assert has_edge(snapshot, ready2, review2, "signal")
    assert has_edge(snapshot, review2, patch, "signal")
    findings = one_row(rows, "Read the adversary's findings")
    assert has_edge(snapshot, adversary, checker, "join")
    assert has_edge(snapshot, checker, findings, "signal") and not has_edge(snapshot, adversary, findings, "signal")
    assert snapshot["now"] == {"bello": {"node": end["id"], "waiting": False}}
    # The agent chips end in plain words.
    doing = {agent["id"]: (agent["state"], agent["doing"]) for agent in snapshot["agents"]}
    assert doing["coder"] == ("done", "Done: 15 of 15 tests pass")
    assert doing[f"sub:{SUB1}"] == doing[f"sub:{SUB2}"] == ("closed", "Closed after delivering the result")
    assert doing["completion"] == ("done", "Accepted attempt 2")
    assert doing["adversary"] == ("done", "Wrote its report (run 1 of 1)")
    assert doing["checker"] == ("done", "2 findings kept · 1 observation passed on")


def test_story_phase_rows(story: Built) -> None:
    rows = story.rows
    phases = [row for row in rows if row.get("h") == "ph"]
    names = [row["t"] for row in phases]
    expected = iter(["Coding", "Completion review", "Adversary", "Fixes"])
    wanted = next(expected)
    for name in names:
        if name == wanted:
            wanted = next(expected, None)
    assert wanted is None, names
    assert all(a != b for a, b in zip(names, names[1:])), "no repeated phase header"
    position = {row["t"]: index_of(rows, row) for row in reversed(phases)}  # first occurrence wins
    assert position["Coding"] == 1
    assert position["Completion review"] < index_of(rows, one_row(rows, "Completion review: accept, attempt 1"))
    assert index_of(rows, one_row(rows, "Findings checked: 2 findings kept · 1 observation passed on")) < position["Fixes"] \
        < index_of(rows, one_row(rows, "Read the adversary's findings"))


def test_story_savings(story: Built) -> None:
    savings = story.snapshot["savings"]
    # The story records: distiller in/out bytes per command, native compaction 41,850 -> 11,420 tokens,
    # three triage no-ops with 42,000-character packets.
    removed = sum(e["data"]["in_bytes"] - e["data"]["out_bytes"] for e in story.events if e["kind"] == "coder.distill")
    assert removed == 83400
    distiller, nnfc, triage = (savings_part(story.snapshot, key) for key in ("distiller", "nnfc", "triage"))
    assert distiller["tokens"] == removed // 4 == 20850
    assert distiller["estimate"] is True and distiller["recorded"] is True
    assert nnfc["tokens"] == 41850 - 11420 == 30430
    assert nnfc["estimate"] is False and nnfc["recorded"] is True
    assert triage["tokens"] == 3 * 42000 // 4 == 31500
    assert triage["estimate"] is True and triage["recorded"] is True
    for part in (distiller, triage):
        assert part["formula"], part
    assert savings["total"] == 82780 == sum(part["tokens"] for part in savings["parts"] if part["recorded"])


def test_story_savings_text_uses_the_singular(story: Built) -> None:
    assert savings_part(story.snapshot, "nnfc")["text"].startswith("1 compression removed")


def test_story_subagent_agent_details(story: Built) -> None:
    spawned = {e["data"]["child"]: e["data"]["message"] for e in story.events if e["kind"] == "subagent.spawned"}
    assert set(spawned) == {SUB1, SUB2}
    for sub in (SUB1, SUB2):
        details = story.builder.agent_details(f"sub:{sub}")
        assert details["task"] == spawned[sub]
        assert details["taskLabel"] == "Task from the coder"
    assert story.builder.agent_details(f"sub:{SUB1}")["task"] == SUB1_TASK
    coder = story.builder.agent_details("coder")
    assert coder["task"] == TASK and coder["taskLabel"] == "Task, from TASK.md"
    assert story.builder.agent_details("nobody") is None
    assert story.builder.node_details("n999999") is None


def test_story_agents_name_engines_the_same_way(story: Built) -> None:
    # Subagents used to keep the activity log's raw engine id ("claude-code") while the
    # other agents showed display names; the agent card prints this value verbatim.
    engines = {agent["id"]: agent["engine"] for agent in story.snapshot["agents"]}
    assert engines == {"coder": "Codex", f"sub:{SUB1}": "Claude Code", f"sub:{SUB2}": "Claude Code", "runtime": "Codex",
                       "triage": "Codex", "completion": "Claude Code", "adversary": "Codex", "checker": "Claude Code"}
    for _cursor, ops in story.builder.ops:
        for op in ops:
            if op[0] == "agent":
                assert op[1]["engine"] in ENGINE_NAMES, op


def test_story_read_kind_label_is_plain_words(story: Built) -> None:
    assert story.builder.node_details(one_row(story.rows, "Read TASK.md")["id"])["kindLabel"] == "read"


def test_story_task_details_hold_the_run_facts(story: Built) -> None:
    facts = dict((item[0], item[1]) for item in block(story.builder.node_details(story.rows[0]["id"]), "kv", "This run")["items"])
    assert facts["Status"] == "complete" and facts["Goal mode"] == "off"
    assert facts["No Need For Context"] == "at 36,000 tokens" and facts["Activity log"] == "yes"


# =========================================================================== 5. runs without an activity log

def write_old_run(project: Path) -> Path:
    def item(seq: int, at: float, item_id: str, event_type: str = "item/completed") -> AppEvent:
        return app_event(seq, at, event_type, thread=OLD_CODER, turn="turn-1", item=item_id)

    def trace_row(at: float, seq: int, command: str, exit_code: int, *, wake: bool) -> dict[str, Any]:
        return {"timestamp": iso(at), "event_sequence": seq, "generation": 0, "event_type": "item/completed",
                "action_kind": "commandExecution", "tool_name": "commandExecution", "command": command, "cwd": "/projects/login",
                "exit_code": exit_code, "status": "completed" if exit_code == 0 else "failed", "timed_out": False,
                "changed_files_count": 0, "changed_files": [], "changed_lines": 0, "diff_additions": 0, "diff_deletions": 0,
                "suspicious_paths": [], "validation_id": None, "validation_type": None, "trusted_validation_outcome": None,
                "masking_reason": None, "should_wake_runtime_supervisor": wake, "trigger_reasons": ["nonzero_exit"] if wake else [],
                "restart_reason": None, "deterministic_action": None, "skipped_noop": not wake}

    events = [
        app_event(1, 0, "thread/started", thread=OLD_CODER),
        app_event(2, 1, "turn/started", thread=OLD_CODER, turn="turn-1"),
        item(3, 5, "msg-1"),                      # an agent message: no content in this version
        item(4, 9, "reasoning-1"),                # reasoning: no content
        item(5, 10, "cmd-1", "item/started"),
        item(6, 20, "cmd-1"),                     # explained by the trace row below
        item(7, 40, "msg-2"),
        item(8, 50, "cmd-2"),                     # explained by the second trace row
        item(9, 60, "msg-3"),                     # never explained
    ]
    trace = [trace_row(20, 6, "/bin/zsh -lc 'npm test'", 1, wake=True),
             trace_row(50, 8, "/bin/zsh -lc \"sed -n '1,120p' src/login.py\"", 0, wake=False)]
    log = [{"timestamp": iso(25), "type": "cheap_runtime_review", "wake_sequence": 7, "generation": 0, "decision": "noop",
            "reason_code": "expected_test_iteration", "trigger_reasons": ["nonzero_exit"], "model": "openai-codex/gpt-5.6-luna",
            "latency_seconds": 4.0, "full_supervisor_fallback": False,
            "current_summary": "Runtime trigger (nonzero_exit): command completed: npm test exit=1"}]
    return write_folder(project, task="# Fix the login bug\n\nThe login form rejects valid passwords.\n",
                        config=old_config(), events=events, trace=trace, log=log)


@pytest.fixture
def old_run(tmp_path: Path) -> Built:
    project = write_old_run(tmp_path / "login")
    events = read_events(project)
    return Built(project, events, build_map(project, events))


def test_old_run_events_match_the_schema(old_run: Built, validator: Draft202012Validator) -> None:
    assert schema_errors(validator, old_run.events) == []
    kinds = [event["kind"] for event in old_run.events]
    assert kinds.count("item.unrecorded") == 6  # every completed item has only a skeleton
    assert "run.meta" not in kinds
    finished = [event for event in old_run.events if event["kind"] == "item.finished"]
    assert [(e["seq"], e["data"]["src"], e["data"]["command"]) for e in finished] == [
        (6, "trace", "/bin/zsh -lc 'npm test'"), (8, "trace", "/bin/zsh -lc \"sed -n '1,120p' src/login.py\"")]
    assert finished[0]["refs"] == {"item": "cmd-1", "upgrade": True}
    assert finished[0]["actor"]["thread"] == OLD_CODER and finished[0]["role"] == "coder"


def test_old_run_trace_rows_become_command_nodes(old_run: Built) -> None:
    snapshot, rows = old_run.snapshot, old_run.rows
    nodes = [row for row in rows if not row.get("h")]
    assert [row["t"] for row in nodes] == ["Task: fix the login bug", "Run npm test", "Triage: tests failed, no wake",
                                           "Read src/login.py"]
    npm = one_row(rows, "Run npm test")
    assert npm["a"] == "coder" and npm["k"] == "exec" and npm["st"] == "fail"
    assert pill_texts(npm) == ["exit 1", "woke the runtime"]
    command = block(old_run.builder.node_details(npm["id"]), "command")
    assert command["cmd"] == "npm test" and command["result"] == "exit 1"
    triage = one_row(rows, "Triage: tests failed, no wake")
    assert triage["l"] == 0 and has_edge(snapshot, npm, triage, "trigger")
    assert snapshot["run"]["activity"] is False


def test_old_run_items_without_content_are_counted_not_drawn(old_run: Built) -> None:
    rows, builder = old_run.rows, old_run.builder
    assert not [row for row in rows if row.get("k") in {"think", "unknown", "partial"}]
    npm, read = one_row(rows, "Run npm test"), one_row(rows, "Read src/login.py")
    # msg-1 and reasoning-1 left no content before the test run; msg-2 before the read.
    assert builder.details[npm["id"]]["unrecorded_before"] == 2
    assert builder.details[read["id"]]["unrecorded_before"] == 1
    partial = [b for b in builder.node_details(npm["id"])["blocks"] if b["type"] == "partial"]
    assert any(b["text"].startswith("2 earlier steps of this agent") for b in partial), partial
    notes = old_run.snapshot["run"]["notes"]
    assert len(notes) == 1 and notes[0].startswith("Recorded by an older Bello version")


def test_old_run_savings_say_not_recorded(old_run: Built) -> None:
    snapshot = old_run.snapshot
    distiller, triage = savings_part(snapshot, "distiller"), savings_part(snapshot, "triage")
    assert distiller["recorded"] is False and distiller["tokens"] == 0
    assert "not recorded" in distiller["text"].lower()
    # The triage no-op is known from log.jsonl, the size of the skipped packet is not.
    assert triage["recorded"] is False and triage["estimate"] is False and triage["formula"] is None
    assert "not recorded by this bello version" in triage["text"].lower()
    assert snapshot["savings"]["total"] == sum(p["tokens"] for p in snapshot["savings"]["parts"] if p["recorded"]) == 0


def test_savings_parts_switched_off_in_the_config(tmp_path: Path) -> None:
    config = old_config(log_distiller={"enabled": False}, cheap_runtime=False, no_need_for_context={"enabled": False})
    project = write_folder(tmp_path / "proj", task="# Fix the login bug\n", config=config, events=[
        app_event(1, 0, "thread/started", thread=OLD_CODER),
        app_event(2, 1, "turn/started", thread=OLD_CODER, turn="turn-1"),
    ])
    snapshot = build_map(project, read_events(project)).snapshot()
    for key, text in (("distiller", "The log distiller is off for this run."), ("nnfc", "No Need For Context is off for this run."),
                      ("triage", "Cheap triage is off for this run.")):
        part = savings_part(snapshot, key)
        assert (part.get("off"), part["recorded"], part["estimate"], part["tokens"], part["text"]) == (True, True, False, 0, text)
    assert snapshot["savings"]["total"] == 0


# =========================================================================== 6. lanes, grouping, gaps

SUB_A, SUB_B, SUB_C, SUB_D, SUB_E = (f"5ab00000-0000-4000-8000-00000000000{n}" for n in range(1, 6))


def test_subagent_lanes_are_reused_once_a_subagent_finished(tmp_path: Path, validator: Draft202012Validator) -> None:
    """The map is as wide as the number of subagents working at the same time."""

    script = ActivityScript(tmp_path / "proj")
    script.at(10).spawn(SUB_A, "Research the parser's error messages.")
    script.at(11).spawn(SUB_B, "Write a fuzz corpus for the parser.")
    script.at(20).command("rg -n 'raise ParseError' src", thread=SUB_A)
    script.at(30).close(SUB_A)                                   # finished: closed
    script.at(35).say("The research is in; two more pieces next.")
    script.at(40).spawn(SUB_C, "Check the error codes against the docs.")
    script.at(45).result(SUB_B, "The corpus has 40 files.")      # finished: its result came back
    script.at(50).spawn(SUB_D, "Benchmark the tokenizer.")
    script.at(55).spawn(SUB_E, "Minimize the failing corpus files.", parent=SUB_D)
    events = script.events()
    assert schema_errors(validator, events) == []
    builder = build_map(script.project, events)
    snapshot = builder.snapshot()
    lanes = {agent["id"]: agent["lane"] for agent in snapshot["agents"]}
    assert lanes[f"sub:{SUB_A}"] == 2
    assert lanes[f"sub:{SUB_B}"] == 3, "lane 2 is still taken by the working subagent A"
    assert lanes[f"sub:{SUB_C}"] == 2, "A closed, so its lane is free again"
    assert lanes[f"sub:{SUB_D}"] == 3, "B delivered its result, so its lane is free again"
    assert lanes[f"sub:{SUB_E}"] == 4, "a subagent's subagent goes right of its parent"
    assert max(lanes.values()) == 4
    for row in snapshot["rows"]:
        if row.get("a", "").startswith("sub:"):
            assert row["l"] == lanes[row["a"]], row
    spawns = [row["t"] for row in agent_rows(snapshot, "coder") if row["k"] == "spawn"]
    assert spawns == ["Spawn 2 subagents", "Spawn 1 subagent", "Spawn 1 subagent"]
    [nested] = [row for row in agent_rows(snapshot, f"sub:{SUB_D}") if row["k"] == "spawn"]
    assert nested["t"] == "Spawn 1 subagent" and nested["l"] == lanes[f"sub:{SUB_D}"] and nested["key"] == 1
    [start_e] = [row for row in agent_rows(snapshot, f"sub:{SUB_E}") if row["k"] == "spawned"]
    assert has_edge(snapshot, nested, start_e, "spawn")
    assert (start_e["t"], start_e["sub"]) == ("Subagent 5 starts", "Minimize the failing corpus files.")
    names = [agent["name"] for agent in snapshot["agents"] if agent["role"] == "subagent"]
    assert names == ["Subagent 1", "Subagent 2", "Subagent 3", "Subagent 4", "Subagent 5"]


def test_a_finished_subagent_that_works_again_moves_to_a_free_lane(tmp_path: Path) -> None:
    script = ActivityScript(tmp_path / "proj")
    script.at(10).spawn(SUB_A, "Research the parser's error messages.")
    script.at(20).result(SUB_A, "Three message styles.")
    script.at(25).spawn(SUB_B, "Write a fuzz corpus for the parser.")       # takes lane 2 from the finished A
    script.at(30).command("cat src/errors.py", thread=SUB_A)              # A works again
    script.at(40).command("ls corpus", thread=SUB_B)
    snapshot = script.build().snapshot()
    rows_a = agent_rows(snapshot, f"sub:{SUB_A}")
    rows_b = agent_rows(snapshot, f"sub:{SUB_B}")
    assert [row["l"] for row in rows_a] == [2, 2, 3], "A's new step goes to a lane of its own"
    assert {row["l"] for row in rows_b} == {2}
    lanes = {agent["id"]: agent["lane"] for agent in snapshot["agents"]}
    assert (lanes[f"sub:{SUB_A}"], lanes[f"sub:{SUB_B}"]) == (3, 2)


def test_every_action_is_a_row_and_only_key_steps_carry_the_flag(tmp_path: Path) -> None:
    script = ActivityScript(tmp_path / "proj")
    script.at(5).plan(("Read the parser", "inProgress"), ("Fix the errors", "pending"))
    script.at(10).command("cat src/a.py")
    script.at(12).command("sed -n '1,40p' src/b.py")
    script.at(14).command("rg -n TODO src")
    script.at(16).web("parser error message style")
    script.at(18).write(ws("src/a.py"))
    script.at(20).say("The parser needs one more test.")
    script.at(22).command("npm run build")
    script.at(24).command("/bin/zsh -lc 'npm test'", output="# pass 3\n# fail 0\n")
    script.at(30).command("node scripts/check.js", output="Ran 4 tests in 0.010s\n\nOK\n")   # a test by its output
    script.at(36).command("node scripts/check.js", output="all good\n")
    script.at(40).plan(("Read the parser", "completed"), ("Fix the errors", "inProgress"))
    script.at(42).spawn(SUB_A, "Collect parser error samples.")
    script.at(50).result(SUB_A, "Found three samples.")
    builder = script.build()
    rows = [row for row in builder.snapshot()["rows"] if not row.get("h")]
    assert [(row["t"], row.get("key", 0)) for row in rows] == [
        ("Task: tidy the parser", 1),
        ("Update the plan: 0 of 2 steps done", 1),        # the coder's plan
        ("Read src/a.py", 0),
        ("Read src/b.py", 0),
        ("Search for TODO", 0),
        ("Search the web for parser error message style", 0),
        ("Write src/a.py", 0),
        ("The parser needs one more test.", 0),
        ("Run npm run build", 0),
        ("Run npm test", 1),
        ("Run node scripts/check.js", 1),
        ("Rerun node scripts/check.js", 0),
        ("Update the plan: 1 of 2 steps done", 0),        # later updates of the plan: the terminal only
        ("Spawn 1 subagent", 1),
        ("Subagent 1 starts", 1),
        ("Send to the coder: Found three samples.", 0),
        ("Result from Subagent 1", 1),
    ]
    assert not any("g" in row for row in rows)


def test_a_command_becomes_a_key_step_when_its_output_shows_a_test_run(tmp_path: Path) -> None:
    script = ActivityScript(tmp_path / "proj")
    item = {"type": "commandExecution", "command": "node scripts/check.js", "cwd": "/work"}
    script.at(10)
    item_id = script.begin(item)
    script.at(20).end(item_id, {**item, "exitCode": 1, "aggregatedOutput": "# pass 2\n# fail 1\n"})
    builder = new_builder(script.project)
    flags = []
    for event in script.events():
        builder.apply([event])
        builder.flush()
        rows = [row for row in builder.snapshot()["rows"] if row.get("t") == "Run node scripts/check.js"]
        if rows:
            flags.append(rows[0].get("key", 0))
    assert flags[0] == 0 and flags[-1] == 1
    upds = [op for _cursor, ops in builder.ops for op in ops if op[0] == "upd" and op[2].get("key") == 1]
    assert upds, "the page learns about the new key step through an update"


def test_a_supervisor_signal_lands_on_the_coders_next_row_which_becomes_a_key_step(tmp_path: Path) -> None:
    """Runs without a recorded delivery: the coder's next row after the verdict is where it landed."""

    script = ActivityScript(tmp_path / "proj")
    script.at(10).command("rg -n parse src")
    script.at(12)
    script.log.review("started", "runtime", wake=5, seq=script.seq, summary="Runtime trigger (nonzero_exit)")
    script.at(15)
    script.log.review("finished", "runtime", wake=5, decision="intervene", status="decision", message="Stop rereading; fix the parser.")
    script.at(20).say("Fixing the parser now.")
    script.at(25).command("cat src/parser.py")
    snapshot = script.build().snapshot()
    runtime = one_row(snapshot["rows"], "Runtime steps in (wake #5)")
    said = one_row(snapshot["rows"], "Fixing the parser now.")
    assert has_edge(snapshot, runtime, said, "signal")
    assert said.get("key") == 1, "the row the verdict landed on is drawn on the map"
    assert not one_row(snapshot["rows"], "Read src/parser.py").get("key")


def test_a_generic_heading_is_not_used_as_a_title() -> None:
    assert L.message_title("## Result\n\n`escape_html` is done: **6 of 6 tests pass**.").title == "escape_html is done: 6 of 6 tests pass."
    assert L.message_title("## Repository inspection result\n\nNo implementation yet.").title == "Repository inspection result"
    assert L.message_title("## Summary").title == "Summary"
    assert L.plain("*no other module* changed in snake_case_name") == "no other module changed in snake_case_name"


def test_runtime_self_test_is_not_a_key_step_and_runtime_icons_tell_watch_from_act(tmp_path: Path) -> None:
    script = ActivityScript(tmp_path / "proj")
    script.at(5)
    script.log.review("started", "runtime", wake=1, seq=script.seq, summary="Startup structured-output self-test")
    script.at(6)
    script.log.review("finished", "runtime", wake=1, decision="noop", status="decision", summary="Startup structured-output self-test")
    script.at(10)
    script.log.review("started", "runtime", wake=7, seq=script.seq, summary="Runtime trigger (nonzero_exit)")
    script.at(12)
    script.log.review("finished", "runtime", wake=7, decision="noop", status="decision")
    script.at(20)
    script.log.review("started", "runtime", wake=9, seq=script.seq, summary="Runtime trigger (nonzero_exit)")
    script.at(22)
    script.log.review("finished", "runtime", wake=9, decision="intervene", status="decision", message="Rerun only the parser tests.")
    rows = [row for row in script.build().snapshot()["rows"] if row.get("a") == "runtime"]
    assert [(row["t"], row.get("key", 0), row["i"]) for row in rows] == [
        ("Runtime self-test: ready", 0, "watch"),
        ("Runtime: no action needed (wake #7)", 1, "watch"),
        ("Runtime steps in (wake #9)", 1, "alert"),
    ]


def test_time_gaps_get_plain_words_rows(tmp_path: Path) -> None:
    script = ActivityScript(tmp_path / "proj")
    script.at(10).say("Reading the parser.")
    script.at(10 + 179.5).say("Still reading.")                   # just under the threshold
    script.at(10 + 179.5 + mapbuilder.GAP_SECONDS).say("Done reading.")  # exactly at the threshold
    script.at(10 + 179.5 + mapbuilder.GAP_SECONDS + 600).say("Back after a long pause.")
    snapshot = script.build().snapshot()
    rows = [row for row in snapshot["rows"] if row.get("a") == "coder" or row.get("h") == "gap"]
    assert [(row.get("h"), row["t"]) for row in rows] == [
        (None, "Reading the parser."), (None, "Still reading."), ("gap", "3 min with no new steps"), (None, "Done reading."),
        ("gap", "10 min with no new steps"), (None, "Back after a long pause.")]
    gap = rows[2]
    assert gap["t0"] == T0 + 189.5 and gap["l"] == 0 and gap["k"] == "gap"


def test_gap_while_a_command_runs_names_the_command(tmp_path: Path) -> None:
    script = ActivityScript(tmp_path / "proj")
    script.at(5).spawn(SUB_A, "Collect parser error samples.")
    item = {"type": "commandExecution", "command": "/bin/zsh -lc 'npm test'", "cwd": "/work"}
    script.at(10)
    item_id = script.begin(item)
    script.at(10 + 240).say("Found three samples.", thread=SUB_A)
    script.at(260).end(item_id, {**item, "exitCode": 0, "aggregatedOutput": "# pass 3\n# fail 0\n"})
    rows = script.build().snapshot()["rows"]
    sample = one_row(rows, "Found three samples.")
    gap = rows[index_of(rows, sample) - 1]
    assert gap.get("h") == "gap" and gap["t"] == "4 min while npm test ran"
    npm = one_row(rows, "Run npm test")
    assert npm["st"] == "ok" and pill_texts(npm) == ["3 of 3 pass"]


def test_gap_while_completion_review_runs(tmp_path: Path) -> None:
    script = ActivityScript(tmp_path / "proj")
    script.at(10)
    ready_item = script.say("All parser tests pass. BELLO_READY_FOR_REVIEW")
    script.log.mark("ready", seq=script.seq, item=ready_item)
    script.at(11).log.review("started", "completion", wake=21, seq=script.seq, attempt=1, model="claude-code/claude-sonnet-5")
    script.at(11 + 300).log.review("finished", "completion", wake=21, decision="accept", attempt=1, status="decision",
                                   latency_ms=300000, reason="The errors read well.")
    rows = script.build().snapshot()["rows"]
    # The review ends without new rows in between, so its gap marker follows the review node.
    assert [(row.get("h"), row["t"]) for row in rows[-4:]] == [
        (None, "Declare ready"), ("ph", "Completion review"), (None, "Completion review: accept, attempt 1"),
        ("gap", "5 min waiting for completion review")]
    assert rows[-1]["t0"] == T0 + 11


def test_rerun_only_for_the_same_command(tmp_path: Path) -> None:
    script = ActivityScript(tmp_path / "proj")
    script.at(10).command("/bin/zsh -lc 'npm test'", exit_code=1, output="# pass 2\n# fail 1\n")
    script.at(20).say("Fixing the failing case.")
    script.at(30).command("/bin/zsh -lc 'npm test'", output="# pass 3\n# fail 0\n")
    coder = agent_rows(script.build().snapshot(), "coder")
    assert [row["t"] for row in coder] == ["Run npm test", "Fixing the failing case.", "Rerun npm test"]
    assert pill_texts(coder[0]) == ["exit 1 · 2 of 3 pass"] and pill_texts(coder[2]) == ["3 of 3 pass"]


def test_a_different_npm_script_is_not_a_rerun(tmp_path: Path) -> None:
    script = ActivityScript(tmp_path / "proj")
    script.at(10).command("npm run lint")
    script.at(20).command("npm run build")
    script.at(30).command("npm run build")
    titles = [row["t"] for row in agent_rows(script.build().snapshot(), "coder")]
    assert titles == ["Run npm run lint", "Run npm run build", "Rerun npm run build"], titles


@pytest.mark.parametrize(("command", "title"), [
    ("uv run pytest -q", "Run uv run pytest"),
    ("docker compose up -d", "Run docker compose up"),
    ("npx --yes prettier --check .", "Run npx --yes prettier"),
])
def test_runner_subcommands_keep_the_word_they_run(command: str, title: str) -> None:
    assert L.command_title(command).title == title


def compaction_script(project: Path) -> ActivityScript:
    script = ActivityScript(project)
    item = {"type": "commandExecution", "command": "/bin/zsh -lc 'npm test'", "cwd": "/work"}
    script.at(10)
    item_id = script.begin(item)
    script.at(30).log.client_event("distill", {"engine": "host", "thread": LEAD, "turn": "turn-1", "item": item_id,
                                               "outcome": "changed", "in_bytes": 20000, "out_bytes": 4000})
    script.end(item_id, {**item, "exitCode": 0, "aggregatedOutput": "# pass 4\n# fail 0\n"})
    script.at(40).note("thread/contextCompacted", {"threadId": LEAD, "previousTokens": 40000, "freshTokens": 9000,
                                                   "effectiveThresholdTokens": 32000, "summarizedRounds": 6, "retainedRounds": 2},
                       thread=LEAD)
    return script


def test_recorded_distiller_and_compaction_savings(tmp_path: Path, validator: Draft202012Validator) -> None:
    script = compaction_script(tmp_path / "proj")
    events = script.events()
    assert schema_errors(validator, events) == []
    builder = build_map(script.project, events)
    snapshot = builder.snapshot()
    npm = one_row(snapshot["rows"], "Run npm test")
    assert pill_texts(npm) == ["4 of 4 pass", "log 20.0 KB → 4.0 KB"]
    compaction = one_row(snapshot["rows"], "Compress context with NNFC")
    assert compaction["a"] == "coder" and pill_texts(compaction) == ["40.0k → 9.0k tok"]
    details = builder.node_details(compaction["id"])
    assert (block(details, "bars")["a"], block(details, "bars")["b"]) == (40000, 9000)
    assert block(details, "kv")["items"] == [["Rounds summarized", 6], ["Rounds kept", 2]]
    distiller, nnfc = savings_part(snapshot, "distiller"), savings_part(snapshot, "nnfc")
    assert (distiller["tokens"], distiller["estimate"], distiller["recorded"]) == (4000, True, True)
    assert (nnfc["tokens"], nnfc["estimate"], nnfc["recorded"]) == (31000, False, True)
    assert snapshot["savings"]["total"] == 35000


def test_savings_texts_for_a_single_event(tmp_path: Path) -> None:
    snapshot = compaction_script(tmp_path / "proj").build().snapshot()
    assert "1 command outputs" not in savings_part(snapshot, "distiller")["text"]
    assert "1 compressions" not in savings_part(snapshot, "nnfc")["text"]


# =========================================================================== 7. labels

@pytest.mark.parametrize(("command", "title"), [
    # shell wrappers
    ("/bin/zsh -lc 'npm test'", "Run npm test"),
    ("bash -lc \"cd /repo && pytest -q\"", "Run pytest -q"),
    ("sh -c 'npm test'", "Run npm test"),
    ("bash -lc \"zsh -c 'npm test'\"", "Run npm test"),
    ("powershell -Command \"npm test\"", "Run npm test"),
    # environment assignments and trivial steps
    ("FOO=1 BAR=2 npm test", "Run npm test"),
    ("env NODE_ENV=test npm test", "Run npm test"),
    ("cd x && npm test", "Run npm test"),
    ("npm test 2>&1 | tail -n 50", "Run npm test"),
    ("python -m pytest -q tests", "Run python -m pytest"),
    # reads: up to two names, then "and N more"
    ("sed -n '1,80p' src/app.py", "Read src/app.py"),
    ("sed -n '1,80p' src/app.py && sed -n '1,40p' src/util.py", "Read src/app.py and src/util.py"),
    ("head -n 50 README.md", "Read README.md"),
    ("tail -n 100 logs/server.log", "Read logs/server.log"),
    ("cat a.md b.md", "Read a.md and b.md"),
    ("cat a.md b.md c.md d.md", "Read a.md, b.md and 2 more"),
    ("cat a.md b.md c.md d.md e.md f.md", "Read a.md, b.md and 4 more"),
    # searches; a quoted | inside a pattern does not split the pipeline
    ("rg -n \"def main\" src", "Search for def main"),
    ("grep -rn TODO .", "Search for TODO"),
    ("rg \"foo|bar\" src | head -5", "Search for foo|bar"),
    ("grep -E 'error|warn' app.log | wc -l", "Search for error|warn"),
    ("git grep -n parse", "Search for parse"),
    # lists
    ("ls -la", "List files"),
    ("rg --files", "List files"),
    ("find . -name '*.py'", "List files"),
    # fetches
    ("curl -sL https://registry.npmjs.org/react", "Fetch registry.npmjs.org"),
    ("wget -q -O - \"https://example.org/a\"", "Fetch example.org"),
    ("curl https://a.example.com/x https://b.example.org/y", "Fetch a.example.com and b.example.org"),
    ('curl -sL -o /tmp/spec.html "https://spec.example.org" && curl -sL -o /tmp/guide.html "https://guide.example.net"',
     "Fetch spec.example.org"),
    # writes through the shell
    ("cat > notes/plan.md <<'EOF'\n# Plan\nEOF", "Write notes/plan.md"),
    ("cat <<'EOF' > out.txt\nhello\nEOF", "Write out.txt"),
    ("echo done > status.txt", "Write status.txt"),
    ("echo hi >> log.txt", "Write log.txt"),
    # snippets and loops
    ("python -c \"print(1)\"", "Run a python snippet"),
    ("python3 -c \"import json; print(json.dumps({}))\"", "Run a python3 snippet"),
    ("node -e \"console.log(1)\"", "Run a node snippet"),
    ("for f in src/*.py; do python -m py_compile \"$f\"; done", "Run a shell loop"),
    ("while true; do sleep 1; done", "Run a shell loop"),
    ("rm -rf build", "Run rm -rf build"),
    # shell redirections are not file names (they were, before f15199e)
    ("cat package.json 2>/dev/null", "Read package.json"),
    ("cat package.json 2>/dev/null || echo missing", "Read package.json"),
    ("sed -n '1,20p' src/a.py 2>/dev/null", "Read src/a.py"),
    ("head -n 5 app.log 2>&1", "Read app.log"),
    ("tail -n 20 build.log 2>&1 | grep -i error", "Read build.log"),
    ("cat a.txt > /dev/null", "Read a.txt"),
    ("npm test 2>/dev/null", "Run npm test"),
])
def test_command_title(command: str, title: str) -> None:
    assert L.command_title(command).title == title


# A file outside the working folder is named by its file name, in either platform's spelling of its path.
READS_OUTSIDE = [
    ("cat /tmp/tally-ref/rfc4180.txt", "Read rfc4180.txt"),
    ("/bin/zsh -lc \"sed -n '1,40p' /tmp/tally-ref/stopwords.txt\"", "Read stopwords.txt"),
    ("cat ~/notes/todo.md", "Read todo.md"),
    ("cat src/app.py /etc/hosts", "Read src/app.py and hosts"),
    ("powershell -Command \"Get-Content 'C:\\Users\\me\\notes.txt'\"", "Read notes.txt"),
    ("type D:/ref/spec.md", "Read spec.md"),
    ("cat '\\\\server\\share\\doc.txt'", "Read doc.txt"),
    ("cat '\\tmp\\x.txt'", "Read x.txt"),
]


@pytest.mark.parametrize(("command", "title"), READS_OUTSIDE)
@pytest.mark.parametrize("platform_path", [posixpath, ntpath], ids=["posix", "windows"])
def test_a_read_outside_the_project_has_the_same_title_on_every_platform(monkeypatch: pytest.MonkeyPatch, platform_path: Any,
                                                                         command: str, title: str) -> None:
    # (the map on Windows: there Python takes /tmp/x for a relative path since 3.13, and C:\x is one for POSIX's Python)
    monkeypatch.setattr(L, "os", SimpleNamespace(path=platform_path))
    assert L.command_title(command).title == title


def test_command_title_sources_and_rerun() -> None:
    assert L.command_title("npm test") == L.Label("Run npm test", "command")
    assert L.command_title("npm test", rerun=True) == L.Label("Rerun npm test", "command")
    assert L.command_title(None) == L.Label("Run a command", "template:command-unknown")
    assert L.command_title("cat a.md").source == "template:read-command"
    assert L.command_title("rg x").source == "template:search-command"
    assert L.command_title("echo x > f").source == "template:write-command"
    assert L.unwrap_shell("/bin/zsh -lc 'npm test'") == "npm test"
    assert L.unwrap_shell("npm test") == "npm test"


@pytest.mark.parametrize(("paths", "options", "title"), [
    (["/repo/src/a.js"], {}, "Write src/a.js"),
    (["/repo/src/a.js", "/repo/src/b.js"], {}, "Write src/a.js and src/b.js"),
    (["/repo/a.js", "/repo/b.js", "/repo/c.js"], {}, "Write a.js, b.js and 1 more"),
    ([f"/repo/{name}.js" for name in "abcde"], {}, "Write a.js, b.js and 3 more"),
    (["/repo/a.js"], {"total": 4}, "Write a.js and 3 more"),
    (["/repo/a.js"], {"kinds": ["delete"]}, "Delete a.js"),
    (["/repo/a.js", "/repo/b.js"], {"kinds": ["delete", "update"]}, "Write a.js and b.js"),
    ([], {"total": 3}, "Write 3 files"),
    ([], {}, "Edit files"),
])
def test_write_title(paths: list[str], options: dict[str, Any], title: str) -> None:
    assert L.write_title(paths, project_root="/repo", **options).title == title


def test_write_title_shows_the_project_part_of_snapshot_paths() -> None:
    assert L.write_title([ws("format.js"), ws("test/format.test.js")]).title == "Write format.js and test/format.test.js"


@pytest.mark.parametrize(("text", "title", "source"), [
    ("Fixing the padding bug now.", "Fixing the padding bug now.", "message"),
    ("I read the code and found the bug in the padding loop of format.js where wide cells pad twice. "
     "Next I will rewrite the loop and add a regression test.",
     "I read the code and found the bug in the padding loop of format.js where wide cells pad…", "message"),
    ("A short first sentence that ends here. " + "Then a much longer second sentence follows " * 3,
     "A short first sentence that ends here.", "message"),
    ("## Edge-case matrix\n\nRagged rows, empty cells and escaped pipes.", "Edge-case matrix", "message"),
    ("- first item\n- second item", "first item", "message"),
    ("**Done:** the `padding` loop is fixed.", "Done: the padding loop is fixed.", "message"),
    ('{"decision": "accept", "reason": "ok"}', "Structured answer", "template:message-structured"),
    ("", "Message", "template:message-empty"),
    ("   \n  ", "Message", "template:message-empty"),
])
def test_message_title(text: str, title: str, source: str) -> None:
    assert L.message_title(text) == L.Label(title, source)


@pytest.mark.parametrize("text", [
    '```json\n{"decision": "accept"}\n```',
    '{\n  "decision": "accept",\n  "reason": "ok"\n}',
    '[{"file": "a.py"}]',
    '```\n{\n  "decision": "accept"',
])
def test_message_title_for_json_bodies(text: str) -> None:
    assert L.message_title(text).source == "template:message-structured"


def test_message_title_skips_a_leading_code_fence() -> None:
    assert L.message_title("```\nnpm test\n```\nAll green.").title == "npm test"


@pytest.mark.parametrize(("reasons", "decision", "options", "title"), [
    (["nonzero_exit"], "noop", {}, "Triage: command failed, no wake"),
    (["nonzero_exit"], "noop", {"tests": True}, "Triage: tests failed, no wake"),
    (["nonzero_exit"], "noop", {"reason_code": "failed_validation"}, "Triage: tests failed, no wake"),
    (["repeated_same_failing_validation", "nonzero_exit"], "escalate", {}, "Triage: repeated failure, wake the runtime"),
    (["nonzero_exit", "repeated_same_failing_validation"], "escalate", {}, "Triage: repeated failure, wake the runtime"),
    (["large_diff", "suspicious_file_touched"], "noop", {}, "Triage: large diff, no wake"),
    (["suspicious_file_touched"], "noop", {}, "Triage: file change, no wake"),
    (["nonzero_exit"], None, {}, "Triage: command failed, checking"),
    (["some_new_reason"], "noop", {}, "Triage: some new reason, no wake"),
])
def test_triage_title(reasons: list[str], decision: str | None, options: dict[str, Any], title: str) -> None:
    assert L.triage_title(reasons, decision, **options).title == title


@pytest.mark.parametrize(("decision", "options", "title"), [
    (None, {"wake": 236}, "Runtime checks the coder (wake #236)"),
    ("intervene", {"wake": 236}, "Runtime steps in (wake #236)"),
    ("restart", {"wake": 7}, "Runtime asks to restart the coder (wake #7)"),
    ("pause", {}, "Runtime pauses the run"),
    ("noop", {"wake": 3}, "Runtime: no action needed (wake #3)"),
    ("approve", {"command": "/bin/zsh -lc 'npm test'"}, "Runtime approves: run npm test"),
    ("deny", {"command": "rm -rf build"}, "Runtime denies: run rm -rf build"),
    ("deny", {}, "Runtime denies: a request"),
    ("noop", {"self_test": True}, "Runtime self-test: ready"),
])
def test_runtime_title(decision: str | None, options: dict[str, Any], title: str) -> None:
    assert L.runtime_title(decision, **options).title == title


@pytest.mark.parametrize(("decision", "attempt", "title"), [
    (None, 1, "Completion review, attempt 1"),
    ("accept", 1, "Completion review: accept, attempt 1"),
    ("accept", 2, "Completion review: accept, attempt 2"),
    ("return", 1, "Completion review: send back, attempt 1"),
    ("restart", None, "Completion review: restart"),
])
def test_completion_title(decision: str | None, attempt: int | None, title: str) -> None:
    assert L.completion_title(decision, attempt).title == title


@pytest.mark.parametrize(("task", "label"), [
    ("# Build a Markdown table formatter\n\nWrite a small tool.\n", L.Label(STORY_TASK_TITLE, "task")),
    ("# Task\n\nFix the login bug\n", L.Label("Task: fix the login bug", "task")),
    ("# API v2 migration\n", L.Label("Task: API v2 migration", "task")),
    ("## Goal\n### **Ship** the `cli`\n", L.Label("Task: ship the cli", "task")),
    ("", L.Label("Task", "template:task")),
    (None, L.Label("Task", "template:task")),
])
def test_task_title(task: str | None, label: L.Label) -> None:
    assert L.task_title(task) == label


def test_task_title_fallback_and_heading() -> None:
    assert L.task_title(None, fallback="TASK.md") == L.Label("Task: TASK.md", "template:task-file")
    assert L.task_heading("# Task\n\n# Build a Markdown table formatter\n") == "Build a Markdown table formatter"


def test_small_templates() -> None:
    assert L.spawn_title(1).title == "Spawn 1 subagent" and L.spawn_title(2).title == "Spawn 2 subagents"
    assert L.subagent_start_title("Subagent 3") == L.Label("Subagent 3 starts", "template:subagent-start")
    assert (L.subagent_name(3), L.subagent_short(3), L.subagent_tag(3)) == ("Subagent 3", "Sub 3", "SUB 3")
    assert L.ready_title().title == "Declare ready" and L.ready_title(again=True).title == "Declare ready again"
    assert L.adversary_title(2).title == "Adversary: 2 findings" and L.adversary_title(0).title == "Adversary: no findings"
    assert L.compaction_title(41850, 11420).title == "Compress context with NNFC"
    assert L.done_title(True, 9).title == "Patch applied to the workspace"


@pytest.mark.parametrize(("task", "excerpt"), [
    pytest.param(SUB1_TASK, "Survey how common Markdown renderers treat tables: alignment…", id="long"),
    pytest.param("Derive the table rules.", "Derive the table rules.", id="short"),
    pytest.param("In workspace /private/var/folders/c3/T/bello-coder-1gx/workspace: read only tests/test_slug.py, implement "
                 "slugify in textkit/slug.py only, run only: python3 -m unittest tests.test_slug. Report briefly.",
                 "Read only tests/test_slug.py, implement slugify in…", id="workspace-prefix"),
    pytest.param("## Task\n\nYou are in /tmp/work. Fix **the parser** in /tmp/work/src/parser.py so `make test` passes.",
                 "Fix the parser in parser.py so make test passes.", id="heading-markdown-paths"),
    pytest.param("In the repo at ./app, list every TODO.", "List every TODO.", id="relative-repo"),
    pytest.param("Fetch https://spec.example.org/0.31/tables and compare /tmp/a/b/notes.md", "Fetch https://spec.example.org/0.31/tables and compare notes.md",
                 id="urls-stay-whole"),
    pytest.param("", "", id="empty"),
    pytest.param(None, "", id="none"),
])
def test_task_excerpt_is_a_short_cleaned_subtitle(task: str | None, excerpt: str) -> None:
    assert L.task_excerpt(task) == excerpt


@pytest.mark.parametrize(("command", "runs_tests"), [
    ("python3 -m unittest tests.test_slug", True),
    ("python3 -I -m unittest discover -s tests -t . 2>&1 | tail -5", True),
    ("/bin/zsh -lc 'npm test'", True),
    ("npm run test:unit", True),
    ("yarn test", True),
    ("npx vitest run", True),
    ("pytest -q", True),
    ("go test ./...", True),
    ("cargo test", True),
    ("make test", True),
    ("node --test test/format.test.js", True),
    ("node test/run-tests.js", True),
    ("python3 tests/test_parser.py", True),
    ("cd app && npm test", True),
    ("python3 manage.py test", True),
    ("cat <<EOF > notes.txt\npytest -q\nEOF\npytest -q", True),
    ("pytest --collect-only", False),
    ("python -m pytest --co", False),
    ("python3 - <<'EOF'\ntox = 1\nprint(tox)\nEOF", False),
    ("make", False),
    ("node --check game.js", False),
    ("cat tests/test_slug.py", False),
    ("grep -n 'def test' tests/test_slug.py", False),
    ("echo pytest", False),
    ("npm install --save-dev jest", False),
    ("python3 -c 'import unittest'", False),
    ("mkdir test", False),
    ("git status", False),
    ("", False),
])
def test_test_runs_are_recognized_by_bellos_rules(command: str, runs_tests: bool) -> None:
    assert L.is_test_command(command) is runs_tests


# =========================================================================== 8. test summaries

@pytest.mark.parametrize(("output", "summary"), [
    pytest.param("3 passed, 1 failed", (3, 4), id="pytest"),
    pytest.param("============ 3 passed in 0.12s ============", (3, 3), id="pytest-all-pass"),
    pytest.param("Tests:       5 passed, 5 total", (5, 5), id="jest-all-pass"),
    pytest.param("Tests: 1 failed, 5 passed, 6 total", (5, 6), id="jest"),
    pytest.param("Tests:       1 failed, 1 skipped, 5 passed, 7 total", (5, 7), id="jest-skipped"),
    pytest.param("# tests 8\n# pass 6\n# fail 2\n", (6, 8), id="node-test-tap"),
    pytest.param("ℹ tests 10\nℹ pass 10\nℹ fail 0", (10, 10), id="node-test-spec"),
    pytest.param("  5 passing (20ms)\n  2 failing\n", (5, 7), id="mocha"),
    pytest.param("  5 passing (20ms)\n", (5, 5), id="mocha-all-pass"),
    pytest.param("test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out", (5, 5), id="cargo"),
    pytest.param("test result: FAILED. 3 passed; 2 failed; 0 ignored; 0 measured; 0 filtered out", (3, 5),
                 id="cargo-failing"),
    pytest.param("Ran 4 tests in 0.1s\n\nOK", (4, 4), id="unittest"),
    pytest.param("Ran 4 tests in 0.1s\n\nFAILED (failures=1)", (3, 4), id="unittest-failing"),
    pytest.param("Ran 4 tests in 0.1s\n\nFAILED (errors=2)", (2, 4), id="unittest-errors"),
    pytest.param("========= 1 failed, 3 passed in 0.12s =========", (3, 4), id="pytest-real-order"),
    pytest.param("2 failed, 5 passed, 1 error, 3 warnings in 1.20s (0:00:01)", (5, 8), id="pytest-errors"),
    pytest.param("Ran 5 tests in 0.1s\n\nFAILED (failures=1, errors=1)", (3, 5), id="unittest-both"),
])
def test_test_summary(output: str, summary: tuple[int, int]) -> None:
    assert mapbuilder.test_summary(output) == summary


@pytest.mark.parametrize("output", [None, "", "HTTP 200\nHTTP 200", "Compiled successfully in 3.2s", "status:200",
                                    "All checks passed!", "TASK.md\n"])
def test_test_summary_ignores_unrelated_output(output: str | None) -> None:
    assert mapbuilder.test_summary(output) is None


# --------------------------------------------------------------------------- review fixes (interaction pass)

def _scripted(name: str, tmp_path: Path) -> MapBuilder:
    from supervisor.ui.engine import Engine
    from tests.support.scripted_runs import write

    project, sample_layout = write(name, tmp_path)
    files = RunFiles.for_project(project)
    engine = Engine(files, replay=ReplayReader(files, speed=0), sample_layout=sample_layout)
    engine.step()
    engine.step()
    return engine.builder


def test_a_shell_write_lists_the_files_its_title_names(tmp_path: Path) -> None:
    builder = _scripted("legacy-goal", tmp_path)
    rows = builder.snapshot()["rows"]
    write = one_row(rows, "Write GOAL_MAP.md")
    details = builder.node_details(write["id"])
    assert block(details, "files")["items"] == ["GOAL_MAP.md"]
    assert "not recorded" not in details["text"]


def test_a_skipped_compression_keeps_its_context_instead_of_waiting_for_a_measure(tmp_path: Path) -> None:
    builder = _scripted("legacy-goal", tmp_path)
    skipped = find_rows(builder.snapshot()["rows"], "Context compression skipped")
    assert skipped
    items = block(builder.node_details(skipped[0]["id"]), "kv", "No Need For Context")["items"]
    assert ["Context after", "unchanged (skipped)", False] in items


def test_the_end_of_a_budget_finished_run_follows_from_the_finishing_review(tmp_path: Path) -> None:
    builder = _scripted("legacy-pi", tmp_path)
    snapshot = builder.snapshot()
    rows = snapshot["rows"]
    # The adversary's checked report had nothing for the coder and no review is left.
    finalize = one_row(rows, "Bello ends the run: nothing left for the coder, review budget used up")
    done = one_row(rows, "Patch applied to the workspace")
    ready = one_row(rows, "Declare ready")
    adversary = [row for row in rows if row.get("a") == "adversary"][0]
    # Bello's own decision, on the coder's lane right above the patch: the lane line joins them.
    assert (finalize["a"], finalize["l"]) == ("bello", 1) and index_of(rows, done) == index_of(rows, finalize) + 1
    assert "completion" not in {row.get("a") for row in rows[index_of(rows, finalize):]}
    # The ready that completion already sent back does not lead to the adversary.
    assert not has_edge(snapshot, ready, adversary, "signal")


def test_a_config_change_updates_which_savings_are_off(tmp_path: Path) -> None:
    builder = MapBuilder(task_text=None, project_name="p", epoch="t")
    builder.flush()
    before = len(builder.ops)
    builder.apply([{"v": 1, "kind": "run.config", "ts": START, "role": "system", "summary": "config",
                    "data": {"status": "running", "nnfc": {"enabled": False}, "cheap_runtime": False, "log_distiller": False}}])
    builder.flush()
    sent = [op for _, batch in builder.ops[before:] for op in batch if op[0] == "savings"]
    assert sent, "the page gets the new savings view"
    assert {part["key"]: part.get("off") for part in sent[-1][1]["parts"]} == {"distiller": True, "nnfc": True, "triage": True}
