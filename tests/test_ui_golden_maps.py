"""Golden run maps: the three recorded design samples and the activity-log story.

Each run is replayed to the end through the real reader, normalizer and map
builder, rendered as text and compared with tests/fixtures/ui_samples/*.map.txt.
Set BELLO_UPDATE_GOLDEN=1 to rewrite the snapshots after an intended change.
"""
from __future__ import annotations

import os
import warnings
from pathlib import Path

import pytest

from supervisor.ui.engine import Engine
from supervisor.ui.mapbuilder import MapBuilder
from supervisor.ui.safe_files import RunFiles
from supervisor.ui.sources import ReplayReader
from tests.support.ui_sample_fixtures import FIXTURES, SAMPLES, extract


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
        lines.append(f"agent {agent.id[:16]} role={agent.role} lane={agent.lane} state={agent.state} model={agent.model} "
                     f"effort={agent.effort} ctxLimit={agent.ctx_limit} nodes={agent.nodes} doing={agent.doing!r}")
    index = {node_id: number for number, node_id in enumerate(builder.rows)}
    for number, node_id in enumerate(builder.rows):
        node = builder.nodes[node_id]
        if node.get("h") in {"ph", "gap"}:
            lines.append(f"{number:4d} ---- {node['h']}: {node['t']}")
            continue
        flags = "".join(flag for flag, key in (("P", "pr"), ("D", "dn"), ("M", "muted"), ("W", "w")) if node.get(key))
        group = f" group={node['g']['n']}" if node.get("g") else ""
        pills = " ".join(f"[{pill[0]}|{pill[1]}]" for pill in node.get("p") or [])
        lines.append(f"{number:4d} {_clock(node.get('t0'), start)} L{node.get('l')} {str(node.get('a'))[:12]:12} "
                     f"{node.get('k'):7} {node.get('st')} {flags:3} {node.get('t')} <{node.get('ts')}>{group} {pills}".rstrip())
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
        golden.write_text(text, encoding="utf-8")
        if os.environ.get("BELLO_UPDATE_GOLDEN") != "1":
            pytest.fail(f"golden {golden.name} was missing and has been written; review and rerun")
        return
    assert text == golden.read_text(encoding="utf-8"), f"map for {name} changed; rerun with BELLO_UPDATE_GOLDEN=1 if intended"


@pytest.mark.parametrize("name", SAMPLES)
def test_recorded_sample_maps_match_their_golden_snapshot(tmp_path: Path, name: str) -> None:
    project = extract(name, tmp_path)
    builder = _build(project, sample_layout=True)
    _compare(name, render(builder))


def test_activity_log_story_map_matches_its_golden_snapshot(tmp_path: Path) -> None:
    from tests.support.activity_run import write_run

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        project = write_run(tmp_path / "activity-run")
    builder = _build(project, sample_layout=False)
    _compare("activity-run", render(builder))


@pytest.mark.parametrize("name", SAMPLES)
def test_replaying_twice_builds_the_same_map(tmp_path: Path, name: str) -> None:
    project = extract(name, tmp_path)
    assert render(_build(project, sample_layout=True)) == render(_build(project, sample_layout=True))


def test_live_load_and_replay_agree_on_the_finished_sample(tmp_path: Path) -> None:
    """Attaching to a finished run (first load) and replaying it give the same tree."""

    project = extract("legacy-codex", tmp_path)
    files = RunFiles.for_project(project)
    live = Engine(files, sample_layout=True)
    live.step()
    replayed = _build(project, sample_layout=True)
    live_titles = [live.builder.nodes[node_id].get("t") for node_id in live.builder.rows]
    replay_titles = [replayed.nodes[node_id].get("t") for node_id in replayed.rows]
    assert live_titles == replay_titles
