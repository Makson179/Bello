"""Golden run maps: the scripted runs.

Each run is written by a script with Bello's own writers and invented content:
the activity-log story (``tests/support/activity_story.py``) and three runs in
the format of Bello 0.8.1 and earlier, without an activity log
(``tests/support/legacy_codex.py``, ``legacy_goal.py``, ``legacy_pi.py``, see
``legacy_run.py``). Each is replayed to the end through the real reader,
normalizer and map builder, rendered as text and compared with
tests/fixtures/ui_maps/*.map.txt. Set BELLO_UPDATE_GOLDEN=1 to rewrite the
snapshots after an intended change.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from supervisor.ui.engine import RUN_FILES, Engine
from supervisor.ui.mapbuilder import MapBuilder
from supervisor.ui.safe_files import RunFiles
from supervisor.ui.sources import ReplayReader
from tests.support.scripted_runs import LEGACY, RUNS, write

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ui_maps"


def _clock(ts, start) -> str:
    if ts is None or start is None:
        return "--:--"
    seconds = max(0, int(round(ts - start)))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def render(builder: MapBuilder) -> str:
    run = builder.run
    start = run.get("started")
    lines = [f"run status={run.get('status')} generation={run.get('generation')} restarts={run.get('restarts')} "
             f"activity={bool(run.get('activity'))} notes={len(run.get('notes') or [])}"]
    for agent in sorted(builder.agents.values(), key=lambda a: (a.order, a.id)):
        lines.append(f"agent {agent.id[:16]} role={agent.role} name={agent.name!r} short={agent.short!r} lane={agent.lane} "
                     f"state={agent.state} model={agent.model} effort={agent.effort} ctxLimit={agent.ctx_limit} "
                     f"nodes={agent.nodes} doing={agent.doing!r}" + (f" subtitle={agent.subtitle!r}" if agent.subtitle else ""))
    index = {node_id: number for number, node_id in enumerate(builder.rows)}
    for number, node_id in enumerate(builder.rows):
        node = builder.nodes[node_id]
        if node.get("h") in {"ph", "gap"}:
            lines.append(f"{number:4d} ---- {node['h']}: {node['t']}")
            continue
        # K: a key step, drawn on the map (every row is a line in the terminal).
        flags = "".join(flag for flag, key in (("K", "key"), ("P", "pr"), ("D", "dn"), ("M", "muted"), ("W", "w")) if node.get(key))
        sub = f" · {node['sub']}" if node.get("sub") else ""
        pills = " ".join(f"[{pill[0]}|{pill[1]}]" for pill in node.get("p") or [])
        lines.append(f"{number:4d} {_clock(node.get('t0'), start)} L{node.get('l')} {str(node.get('a'))[:12]:12} "
                     f"{node.get('k'):7} {node.get('i'):7} {node.get('st')} {flags:4} {node.get('t')}{sub} <{node.get('ts')}> {pills}".rstrip())
    for edge in builder.edges:
        lines.append(f"edge {index.get(edge['f'], '?')} -> {index.get(edge['to'], '?')} {edge['k']} {edge['c']}")
    for agent_id, now in sorted(builder.now.items()):
        lines.append(f"now {agent_id[:16]} -> {index.get(now['node'], '?')} waiting={now['waiting']}")
    savings = builder.savings_view()
    lines.append(f"savings total={savings['total']}")
    for part in savings["parts"]:
        lines.append(f"savings {part['key']} tokens={part['tokens']} recorded={part['recorded']} estimate={part['estimate']} "
                     f"formula={part.get('formula')!r}")
    return "\n".join(lines) + "\n"


def _build(project: Path, *, sample_layout: bool) -> MapBuilder:
    files = RunFiles.for_project(project)
    engine = Engine(files, replay=ReplayReader(files, speed=0), sample_layout=sample_layout)
    for _ in range(5):
        engine.step()
    return engine.builder


def _compare(name: str, text: str) -> None:
    golden = FIXTURES / f"{name}.map.txt"
    if os.environ.get("BELLO_UPDATE_GOLDEN") == "1" or not golden.exists():
        golden.parent.mkdir(parents=True, exist_ok=True)
        golden.write_text(text, encoding="utf-8")
        if os.environ.get("BELLO_UPDATE_GOLDEN") != "1":
            pytest.fail(f"golden {golden.name} was missing and has been written; review and rerun")
        return
    assert text == golden.read_text(encoding="utf-8"), f"map for {name} changed; rerun with BELLO_UPDATE_GOLDEN=1 if intended"


@pytest.mark.parametrize("name", list(RUNS))
def test_scripted_run_maps_match_their_golden_snapshot(tmp_path: Path, name: str) -> None:
    project, sample_layout = write(name, tmp_path)
    _compare(name, render(_build(project, sample_layout=sample_layout)))


@pytest.mark.parametrize("name", list(RUNS))
def test_replaying_twice_builds_the_same_map(tmp_path: Path, name: str) -> None:
    project, sample_layout = write(name, tmp_path)
    assert render(_build(project, sample_layout=sample_layout)) == render(_build(project, sample_layout=sample_layout))


@pytest.mark.parametrize("name", list(RUNS))
def test_writing_a_run_twice_gives_the_same_files(tmp_path: Path, name: str) -> None:
    first, _ = write(name, tmp_path / "a")
    second, _ = write(name, tmp_path / "b")
    names = sorted(str(path.relative_to(first)) for path in first.rglob("*") if path.is_file() and path.suffix != ".lock")
    assert names == sorted(str(path.relative_to(second)) for path in second.rglob("*") if path.is_file() and path.suffix != ".lock")
    assert render(_build(first, sample_layout=RUNS[name][1])) == render(_build(second, sample_layout=RUNS[name][1]))


@pytest.mark.parametrize("name", LEGACY)
def test_live_load_and_replay_agree_on_a_finished_old_run(tmp_path: Path, name: str) -> None:
    """Attaching to a finished run (first load) and replaying it give the same tree."""

    project, sample_layout = write(name, tmp_path)
    files = RunFiles.for_project(project)
    live = Engine(files, sample_layout=sample_layout)
    live.step()
    replayed = _build(project, sample_layout=sample_layout)
    live_titles = [live.builder.nodes[node_id].get("t") for node_id in live.builder.rows]
    replay_titles = [replayed.nodes[node_id].get("t") for node_id in replayed.rows]
    assert live_titles == replay_titles


@pytest.mark.parametrize("name", LEGACY)
def test_every_step_agent_review_packet_and_file_of_an_old_run_opens(tmp_path: Path, name: str) -> None:
    """What the page asks for when a row, a chip or a review packet is clicked, for every row and agent of the run."""

    project, sample_layout = write(name, tmp_path)
    files = RunFiles.for_project(project)
    for engine in (Engine(files, replay=ReplayReader(files, speed=0), sample_layout=sample_layout),
                   Engine(files, sample_layout=sample_layout)):
        for _ in range(5):
            engine.step()
        snapshot = engine.snapshot()
        packets = 0
        for row in snapshot["rows"]:
            details = engine.node_details(row["id"])
            assert details is not None and details["id"] == row["id"], row
            assert isinstance(details.get("blocks"), list), row
            for block in details.get("blocks") or []:
                if block.get("type") == "packet":
                    wake = engine.wake_record(block["offset"])
                    assert wake is not None and wake["offset"] == block["offset"], block
                    packets += 1
        assert packets, "an old run has reviews built from wake records"
        for agent in snapshot["agents"]:
            details = engine.agent_details(agent["id"])
            assert details is not None and details["id"] == agent["id"], agent
        for file_name in RUN_FILES:
            opened = engine.run_file(file_name)
            assert opened is not None and opened["name"] == file_name
        # The Pi run was archived as JSONL plus config only: it has no TASK.md to show.
        assert bool(engine.run_file("task")["text"]) is (name != "legacy-pi")
