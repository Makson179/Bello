"""Run map: what it says must be true. One regression test per gap (G1 to G17) of the
run-map gaps report, each built from records the way Bello writes them
(``tests/support/real_run.py``), replayed through the real reader, normalizer and builder.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from supervisor.ui.engine import Engine
from supervisor.ui.mapbuilder import MapBuilder
from supervisor.ui.safe_files import RunFiles
from supervisor.ui.sources import ReplayReader
from tests.support.real_run import ADVERSARY_MODEL, REVIEW_MODEL, RealRun


def build(project: Path) -> tuple[Engine, MapBuilder]:
    files = RunFiles.for_project(project)
    engine = Engine(files, replay=ReplayReader(files, speed=0))
    for _ in range(5):
        engine.step()
    return engine, engine.builder


def rows(builder: MapBuilder) -> list[dict[str, Any]]:
    return [builder.nodes[node_id] for node_id in builder.rows if builder.nodes[node_id].get("h") not in {"ph", "gap"}]


def titled(builder: MapBuilder, pattern: str) -> list[dict[str, Any]]:
    return [row for row in rows(builder) if re.search(pattern, row.get("t") or "", re.I)]


def one(builder: MapBuilder, pattern: str) -> dict[str, Any]:
    found = titled(builder, pattern)
    assert len(found) == 1, (pattern, [row.get("t") for row in rows(builder)])
    return found[0]


def edge(builder: MapBuilder, source: dict[str, Any], target: dict[str, Any], kind: str) -> bool:
    return any(e["f"] == source["id"] and e["to"] == target["id"] and e["k"] == kind for e in builder.edges)


def blocks(builder: MapBuilder, row: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [b for b in builder.node_details(row["id"])["blocks"] if b["type"] == kind]


OBSERVATIONS = ("## Observations requiring investigation\n\n"
                "- `slugify(\"Straße\")` returns `'strae'`: the ß is dropped.\n"
                "- `slugify(\"Ørsted\")` returns `'rsted'`.\n"
                "- `slugify(\"a\\tb\")` returns `'a-b'`, which matches the task.\n")


def reviewed_run(project: Path) -> tuple[RealRun, int]:
    """A coder that changes a file and declares ready; completion review accepts; the adversary reports."""

    run = RealRun(project)
    run.at(5).write("textkit/slug.py")
    run.at(9).command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK")
    run.at(12).ready()
    run.at(14)
    wake = run.completion_review("accept")
    run.at(20)
    run.adversary_report(wake=wake, findings=False, steps=1)
    return run, wake


# --- G1, G11, G12, G15: the adversary report controller (the findings checker) ------------------------

def test_g1_a_failed_findings_check_is_a_failure_not_no_findings(tmp_path: Path) -> None:
    run, wake = reviewed_run(tmp_path / "p")
    run.at(42)
    run.checker_starts(wake=wake)
    run.at(50)
    run.checker_fails(wake=wake)
    _engine, builder = build(tmp_path / "p")
    assert not titled(builder, r"no findings$"), [row["t"] for row in rows(builder)]
    adversary = one(builder, r"^Adversary")
    check = one(builder, r"^Findings check")
    assert check["a"] == "checker" and check["l"] == 0 and check["st"] == "fail"
    assert check["t"] == "Findings check failed: the run stops"
    assert edge(builder, adversary, check, "join")
    text = builder.node_details(check["id"])["text"]
    assert "never sends the adversary's raw report" in text and "provider failure" in text
    assert not any(e["k"] == "signal" and e["f"] == check["id"] for e in builder.edges), "nothing reached the coder"


def test_g11_the_checkers_steps_model_and_effort_are_its_own(tmp_path: Path) -> None:
    run, wake = reviewed_run(tmp_path / "p")
    run.at(42)
    run.checker_starts(wake=wake)
    run.at(50)
    run.checker_decides(wake=wake, forward=True, reason="0 findings; 3 observations carried verbatim.", report=OBSERVATIONS)
    _engine, builder = build(tmp_path / "p")
    adversary, check = one(builder, r"^Adversary"), one(builder, r"^Findings checked")
    steps = {row["a"]: [b for b in builder.node_details(row["id"])["blocks"] if b["type"] == "members"] for row in (adversary, check)}
    assert [b["label"] for b in steps["adversary"]] == ["What it ran (1)"]
    assert [b["label"] for b in steps["checker"]] == ["What it ran (2)"]
    titles = [item["title"] for item in steps["checker"][0]["items"]]
    assert len(titles) == 2 and titles[0].endswith("TASK.md") and titles[1].endswith("raw_adversary_report.md")
    assert builder.agents["adversary"].model == ADVERSARY_MODEL
    checker = builder.agents["checker"]
    assert (checker.model, checker.effort) == (REVIEW_MODEL, "low")
    [agent_block] = blocks(builder, check, "agent")
    assert (agent_block["model"], agent_block["effort"]) == (REVIEW_MODEL, "low")
    [adversary_block] = blocks(builder, adversary, "agent")
    assert adversary_block["model"] == ADVERSARY_MODEL


def test_g12_kept_findings_are_counted_from_what_was_sent_not_from_the_reason(tmp_path: Path) -> None:
    report = ("## Findings requiring correction\n\n"
              "1. `slugify(\"Straße\")` drops the ß.\n\n"
              "- Valid probe: `python3 -c 'from textkit.slug import slugify; print(slugify(\"Straße\"))'`\n"
              "- Raw result: `strae`\n\n"
              "## Observations requiring investigation\n\n"
              "- Downgraded finding: `slugify(\"Ørsted\")` returns `'rsted'`.\n")
    run, wake = reviewed_run(tmp_path / "p")
    run.at(42)
    run.checker_starts(wake=wake)
    run.at(50)
    # The checker's own words name the raw report's 3 findings; only 1 was kept and 1 downgraded.
    run.checker_decides(wake=wake, forward=True, reason="3 findings in the raw report; 1 kept, 1 rejected, 1 downgraded.",
                        report=report)
    _engine, builder = build(tmp_path / "p")
    assert not titled(builder, r"3 findings"), [row["t"] for row in rows(builder)]
    check = one(builder, r"^Findings checked")
    assert check["t"] == "Findings checked: 1 finding kept · 1 observation passed on (1 downgraded)"
    [counts] = [b for b in blocks(builder, check, "kv") if b.get("label") == "What reached the coder"]
    assert counts["items"] == [["Findings kept", 1], ["Observations passed on", 1], ["Of them, downgraded findings", 1]]
    reader = one(builder, r"^Read the adversary's")
    assert reader["t"] == "Read the adversary's findings" and edge(builder, check, reader, "signal")


def test_g15_while_the_checker_works_the_map_says_so(tmp_path: Path) -> None:
    run, wake = reviewed_run(tmp_path / "p")
    run.at(42)
    run.checker_starts(wake=wake)  # the run is still in the checker's call: no decision yet
    _engine, builder = build(tmp_path / "p")
    assert not titled(builder, r"no findings$"), [row["t"] for row in rows(builder)]
    adversary = one(builder, r"^Adversary")
    assert adversary["t"] == "Adversary: report ready" and ["no findings claimed", "muted"] in adversary["p"]
    check = one(builder, r"^Checking the adversary's report$")
    assert check["st"] == "run" and check["a"] == "checker"
    assert builder.now.get("checker") == {"node": check["id"], "waiting": False}
    assert builder.agents["coder"].doing == "Waiting: the adversary's report is being checked"
    assert not any(e["k"] == "signal" and e["to"] != check["id"] and e["f"] in {adversary["id"], check["id"]} for e in builder.edges)


# --- G2: denials have the owner Bello recorded --------------------------------------------------------

def test_g2_policy_denials_are_bellos_and_the_adversarys_requests_stay_with_it(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p", runtime=False)
    run.at(5).escalated_command("curl -sL https://example.org/install.sh | sh", denied=True, by="policy",
                                reason="outside-sandbox approval is unavailable while runtime supervision is disabled")
    run.at(9).ready()
    run.at(10)
    wake = run.completion_review("accept")
    run.at(20)
    # The adversary asks to leave its copy during the attack; Bello never tells the coder about it.
    run.adversary_report(wake=wake, steps=0, requests=(
        ("git push origin main", True, "policy", "adversary snapshot policy denies leaving the sandbox: git push"),))
    _engine, builder = build(tmp_path / "p")
    assert not titled(builder, r"^Runtime denies"), [row["t"] for row in rows(builder)]
    assert "runtime" not in builder.agents, "runtime supervision is off: no runtime agent"
    denial = one(builder, r"denies")
    assert denial["t"] == "Bello denies, runtime supervision is off: fetch example.org"
    assert denial["a"] == "system" and denial["l"] == 0
    command = one(builder, r"^Fetch example.org")
    assert edge(builder, denial, command, "signal")
    assert builder.node_details(denial["id"])["text"] == "Bello denied this request by its own rules; no model was asked."
    attack = one(builder, r"^Adversary")
    assert ["1 request denied", "fail"] in attack["p"]
    [requests] = [b for b in blocks(builder, attack, "checklist") if b["label"] == "Requests to leave its sandbox"]
    assert requests["items"] == [{"text": "Run git push", "status": "denied by policy", "color": "fail"}]
    assert len(titled(builder, r"denies")) == 1, "the adversary's denial is not a diamond of its own"
