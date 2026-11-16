"""Describer texts for scripted runs: the stable keys of their rows and narration.jsonl records.

The keys come from the map builder itself (the same engine the page's server runs), so a
test can describe "the row titled X" without knowing the key scheme.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from supervisor.ui.engine import Engine
from supervisor.ui.safe_files import RunFiles
from supervisor.ui.sources import ReplayReader

MODEL = "claude-code/claude-haiku-5-5"


def build(project: Path, *, sample: bool = False) -> Engine:
    files = RunFiles.for_project(project)
    engine = Engine(files, replay=ReplayReader(files, speed=0), sample_layout=sample)
    for _ in range(6):
        engine.step()
    return engine


def keys(project: Path, *, sample: bool = False) -> dict[str, dict[str, Any]]:
    """Template title -> {node, key, kind, agent, isKey} for every row (the first row of each title)."""

    builder = build(project, sample=sample).builder
    out: dict[str, dict[str, Any]] = {}
    for node_id in builder.rows:
        node = builder.nodes[node_id]
        if node.get("h") in {"ph", "gap"}:
            continue
        out.setdefault(node.get("t") or "", {"node": node_id, "key": builder.row_key[node_id], "kind": node.get("k"),
                                              "agent": node.get("a"), "isKey": bool(node.get("key"))})
    return out


def agents(project: Path, *, sample: bool = False) -> dict[str, str]:
    """Bello's agent name -> agent id (subagents only): "Subagent 1" -> "sub:<thread>"."""

    builder = build(project, sample=sample).builder
    return {agent.name: agent.id for agent in builder.agents.values() if agent.role == "subagent"}


def record(*, steps: list[dict[str, Any]] = (), agents: list[dict[str, Any]] = (), task: str | None = None,
           run: str = "", model: str = MODEL, ts: float | None = None, **extra: Any) -> dict[str, Any]:
    out = {"v": 1, "kind": "describe", "ts": ts if ts is not None else time.time(), "run": run,
           "by": {"model": model, "effort": "low", "prompt": "describer-v1"},
           "usage": {"input": 1200, "output": 300}, "ms": 2100, "steps": list(steps), "agents": list(agents)}
    if task:
        out["task"] = {"title": task}
    out.update(extra)
    return out


def write(project: Path, *records: dict[str, Any]) -> Path:
    path = project / ".supervisor" / "narration.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        for entry in records:
            handle.write(json.dumps(entry) + "\n")
    return path
