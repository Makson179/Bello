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


def reviewed_run(project: Path, *, trace: bool = False) -> tuple[RealRun, int]:
    """A coder that changes a file and declares ready; completion review accepts; the adversary reports.

    ``trace``: Bello's runtime trace of the root coder's test command (the workspace diff after it).
    """

    run = RealRun(project)
    run.at(5).write("textkit/slug.py")
    run.at(9).command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK")
    if trace:
        run.trace(run.seq, command="python3 -m unittest", files=["textkit/slug.py"], lines=36, additions=33, deletions=3)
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
    end = one(builder, r"^Provider failure")
    assert end["t"] == "Provider failure: the findings check failed (agent or structured-output failure)"
    assert [e["to"] for e in builder.edges if e["f"] == check["id"]] == [end["id"]], "nothing reached the coder"


def test_g11_the_checkers_steps_model_and_effort_are_its_own(tmp_path: Path) -> None:
    run, wake = reviewed_run(tmp_path / "p")
    run.at(42)
    run.checker_starts(wake=wake)
    run.at(50)
    run.checker_decides(wake=wake, forward=True, reason="0 findings; 3 observations carried verbatim.", report=OBSERVATIONS)
    _engine, builder = build(tmp_path / "p")
    adversary = one(builder, r"^Adversary")
    assert [b["label"] for b in blocks(builder, adversary, "members")] == ["What it ran (1)"], "the checker's reads are not the adversary's"
    check = one(builder, r"^Findings checked")
    steps = {row["a"]: [b for b in builder.node_details(row["id"])["blocks"] if b["type"] == "members"] for row in (adversary, check)}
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
    run = RealRun(tmp_path / "p")  # runtime supervision on: with it off, Bello sends no approval request at all
    run.at(5).escalated_command("curl -sL https://example.org/install.sh | sh", denied=True, by="policy",
                                reason="download piped into a shell is denied by policy")
    run.at(9).ready()
    run.at(10)
    wake = run.completion_review("accept")
    run.at(20)
    # The adversary asks to leave its copy during the attack; Bello's policy for its copy denies it, and Bello
    # never tells the coder about it (controller.py:1740-1751).
    run.adversary_report(wake=wake, steps=0, requests=(
        ("git push origin main", True, "policy", "adversary snapshot policy denies leaving the sandbox: git push"),))
    _engine, builder = build(tmp_path / "p")
    assert not titled(builder, r"^Runtime denies"), [row["t"] for row in rows(builder)]
    denial = one(builder, r"denies")
    assert denial["t"] == "Bello's policy denies: fetch example.org"
    assert denial["a"] == "system" and denial["l"] == 0
    command = one(builder, r"^Fetch example.org")
    assert edge(builder, denial, command, "signal")
    assert builder.node_details(denial["id"])["text"] == "Bello denied this request by its own rules; no model was asked."
    attack = one(builder, r"^Adversary")
    assert ["1 request denied", "fail"] in attack["p"]
    [requests] = [b for b in blocks(builder, attack, "checklist") if b["label"] == "Requests to leave its sandbox"]
    assert requests["items"] == [{"text": "Run git push", "status": "denied by policy", "color": "fail"}]
    assert len(titled(builder, r"denies")) == 1, "the adversary's denial is not a diamond of its own"


# --- G3, G8: how and why the run ended -------------------------------------------------------------------

def test_g3_a_finish_with_review_off_says_so_and_invents_no_completion_agent(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p", completion_review=False, adversary=False)  # Bello's default config
    run.at(5).write("textkit/slug.py")
    ready_seq = run.at(9).ready()
    run.at(10).review_disabled_finalize()
    run.at(11).patch_applied("textkit/slug.py")
    run.finish("complete", "coder declared readiness; completion review disabled by config (no review or adversary certification)",
               accepted=False, files=["textkit/slug.py"])
    _engine, builder = build(tmp_path / "p")
    assert not titled(builder, r"budget"), [row["t"] for row in rows(builder)]
    assert "completion" not in builder.agents and "adversary" not in builder.agents
    finish = one(builder, r"^Review is off")
    assert finish["t"] == "Review is off: Bello finishes without a review"
    assert (finish["a"], finish["l"]) == ("bello", 1) and ["review is off", "muted"] in finish["p"]
    assert edge(builder, one(builder, r"^Declare ready$"), finish, "signal")
    patch = one(builder, r"^Patch applied")
    assert "accepted" not in builder.node_details(patch["id"])["text"]
    assert "Review is off for this run, so they are left for you to check" in builder.node_details(patch["id"])["text"]
    end = one(builder, r"^Done")
    assert end["t"] == "Done without review: completion review and the adversary are off"
    assert ready_seq


SSL = ("run infrastructure failed: URLError: <urlopen error [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
       "unable to get local issuer certificate (_ssl.c:1018)>")


def _dead_pid() -> int:
    import subprocess
    import sys
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def test_g8_the_end_vertex_says_why_a_run_ended_before_the_coder_started(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p", start_coder=False)
    run.at(3).finish("provider_failure", SSL, accepted=False)
    engine, builder = build(tmp_path / "p")
    end = one(builder, r"^Provider failure")
    assert end["t"] == "Provider failure: run infrastructure failed: URLError: SSL certificate verify failed"
    assert end["k"] == "end" and end["a"] == "bello" and end.get("key") == 1
    assert builder.now == {"bello": {"node": end["id"], "waiting": False}}
    details = engine.node_details(end["id"])
    quotes = {b["label"]: b["text"] for b in details["blocks"] if b["type"] == "quote"}
    assert quotes["What Bello recorded"] == SSL
    assert "- Result: " + SSL in quotes["Final report (FINAL_REPORT.md)"]
    for agent_id in ("runtime", "completion", "adversary"):
        assert builder.agents[agent_id].doing == "Did not run: the run ended before the coder started", agent_id


def test_g8_a_budget_finish_says_the_last_changes_were_not_reviewed(tmp_path: Path) -> None:
    run, wake = reviewed_run(tmp_path / "p", trace=True)
    run.at(42)
    run.checker_starts(wake=wake)
    run.at(50)
    run.checker_decides(wake=wake, forward=True, reason="0 findings; 3 observations carried verbatim.", report=OBSERVATIONS)
    # The coder answers the observations with a heredoc script that edits slug.py: a command, not a file-change item.
    run.at(60)
    edit = run.command("python3 - <<'E'\np='textkit/slug.py'\ns=open(p).read()\nopen(p,'w').write(s)\nE")
    run.trace(run.seq, command="python3 - <<'E'", files=["textkit/slug.py"], lines=41, additions=38, deletions=3)
    run.at(70).ready("Both observations handled. BELLO_READY_FOR_REVIEW")
    run.at(71).budget_finalize()
    run.at(72).patch_applied("textkit/slug.py")
    run.finish("complete", "completed normally", accepted=None, files=["textkit/slug.py"])
    _engine, builder = build(tmp_path / "p")
    assert not titled(builder, r"^Review budget reached"), [row["t"] for row in rows(builder)]
    finish = one(builder, r"^Bello ends the run: review budget used up")
    assert finish["a"] == "bello" and ["last edits left for you to check", "muted"] in finish["p"]
    end = one(builder, r"^Done")
    assert end["t"] == "Done: review budget used up; the last edits are left for you to check"
    text = builder.node_details(end["id"])["text"]
    assert "edited files after the last review (the adversary's attack), at 01:" in text
    assert edit


@pytest.mark.parametrize(("status", "result", "title"), [
    ("stuck", "restart cap reached; unaccepted coder workspace preserved at /p/.supervisor/recovery/run1/workspace",
     "Stuck: the restart limit was reached"),
    ("exited", "exited by user", "Stopped by you (/quit)"),
    ("escalated", "escalated: accepted snapshot could not be applied to the real workspace; snapshot preserved at /x: "
                  "error: patch failed: textkit/slug.py:3", "Escalated: the coder's changes could not be applied to the project"),
    ("provider_failure", "model availability preflight failed before coder start: selected model(s) are not available from "
                         "the execution engine: coder=gpt-6.2-sol. Available models: claude-code/claude-haiku-5-5.",
     "Provider failure: a selected model is not available (coder=gpt-6.2-sol)"),
])
def test_g8_the_end_vertex_titles_bellos_result(tmp_path: Path, status: str, result: str, title: str) -> None:
    run = RealRun(tmp_path / "p")
    run.at(5).write("textkit/slug.py")
    run.at(9).finish(status, result, accepted=False)
    _engine, builder = build(tmp_path / "p")
    end = [row for row in rows(builder) if row["a"] == "bello"][-1]
    assert (end["t"], end["k"]) == (title, "end")


def test_g8_a_run_whose_controller_is_gone_ends_in_a_stopped_vertex(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p", pid=_dead_pid())
    run.at(5).write("textkit/slug.py")
    run.at(9).command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK")  # then Ctrl+C: nothing more is written
    _engine, builder = build(tmp_path / "p")
    end = [row for row in rows(builder) if row["a"] == "bello"][-1:]
    assert [row["t"] for row in end] == ["Bello stopped: the run did not finish"]
    end = end[0]
    assert "recorded no outcome" in builder.node_details(end["id"])["text"]


def test_g8_a_resumed_run_gets_its_own_end(tmp_path: Path) -> None:
    project = tmp_path / "p"
    run = RealRun(project, pid=_dead_pid())
    run.at(5).write("textkit/slug.py")  # the first controller stops here without an end
    run.at(30)
    run.activity.arm(run_id="5b2e0d1c-0000-4000-8000-00000000abcd", mode="resume", generation=0, first_seq=run.seq)
    run.at(31).command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK")
    run.at(40).finish("exited", "exited by user", accepted=False)
    _engine, builder = build(project)
    ends = [row["t"] for row in rows(builder) if row["k"] == "end"]
    assert ends == ["Stopped by you (/quit)"], ends


# --- G9: the run's own files in the panels where they belong ---------------------------------------------

def test_g9_the_run_files_are_shown_where_they_belong(tmp_path: Path) -> None:
    run, wake = reviewed_run(tmp_path / "p")
    run.at(42)
    run.checker_starts(wake=wake)
    run.at(50)
    run.checker_decides(wake=wake, forward=True, reason="0 findings; 3 observations carried verbatim.", report=OBSERVATIONS)
    run.at(60).ready("Done. BELLO_READY_FOR_REVIEW")
    run.at(61).budget_finalize()
    run.at(62).patch_applied("textkit/slug.py")
    run.store.append_text_locked("DECISIONS.md", "- Human input (original): keep the public API unchanged.\n")
    run.finish("complete", "completed normally", files=["textkit/slug.py"])
    engine, builder = build(tmp_path / "p")
    task = engine.node_details(one(builder, r"^Task:")["id"])
    quotes = {b["label"]: b["text"] for b in task["blocks"] if b["type"] == "quote"}
    assert "Adversary report controller returned: 0 findings" in quotes["Progress notes (PROGRESS.md)"]
    assert "- Human input (original): keep the public API unchanged." in quotes["Decisions (DECISIONS.md)"]
    end = engine.node_details(one(builder, r"^Done")["id"])
    assert any(b["type"] == "quote" and b["label"] == "Final report (FINAL_REPORT.md)" and "- Result: completed normally" in b["text"]
               for b in end["blocks"])
    patch = engine.node_details(one(builder, r"^Patch applied")["id"])
    assert not any("FINAL_REPORT" in str(b.get("label")) for b in patch["blocks"]), "the report belongs to the end"


# --- G4: a reviewer's provider trouble is the reviewer's -----------------------------------------------------

def test_g4_a_reviewers_provider_trouble_stays_on_its_check(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p", adversary=False)
    run.at(5).write("textkit/slug.py")
    run.at(9).ready()
    run.at(10).completion_review_fails()
    run.at(60).completion_review("accept", attempt=2)  # Bello counts the retry as the next attempt
    run.at(70).event("completion/accept", decision="accept", reason="The work matches the task; tests pass.")
    run.at(71).patch_applied("textkit/slug.py")
    run.finish("complete", "accepted by completion_review: The work matches the task; tests pass.", accepted=True)
    _engine, builder = build(tmp_path / "p")
    assert not titled(builder, r"^Provider"), [row["t"] for row in rows(builder)]
    assert not [row for row in rows(builder) if row["a"] in {"coder", "bello"} and row["k"] == "error"]
    failed = one(builder, r"^Completion review failed")
    assert failed["t"] == "Completion review failed: no answer, attempt 1"
    assert failed["a"] == "completion" and failed["st"] == "fail" and ["no answer, retrying", "warn"] in failed["p"]
    [call] = [b for b in blocks(builder, failed, "checklist") if b["label"] == "Its model call"]
    assert "supervisor check timed out after 900s" in call["items"][0]["text"]
    assert one(builder, r"^Completion review: accept")["st"] == "ok"
    assert one(builder, r"^Done")["t"] == "Done: accepted by completion review"


# --- G5: a patch conflict, an adversary error and a preserved copy say what happened -------------------------

def test_g5_a_patch_conflict_is_not_a_provider_error(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p", adversary=False)
    run.at(5).write("textkit/slug.py")
    run.at(9).ready()
    run.at(10).completion_review("accept")
    run.at(20).event("completion/accept", decision="accept", reason="The work matches the task; tests pass.")
    preserved = run.at(21).patch_fails()
    run.finish("escalated", "escalated: accepted snapshot could not be applied to the real workspace; snapshot preserved at "
               f"{preserved}: error: patch failed: textkit/slug.py:3", accepted=False)
    _engine, builder = build(tmp_path / "p")
    assert not titled(builder, r"provider error|unaccepted"), [row["t"] for row in rows(builder)]
    kept = one(builder, r"^Patch could not be applied")
    assert kept["a"] == "bello" and kept["st"] == "fail" and ["SnapshotPatchError", "fail"] in kept["p"]
    [where] = [b for b in blocks(builder, kept, "kv") if b.get("label") == "Coder's copy"]
    assert ["Kept at", preserved, True] in where["items"]
    assert one(builder, r"^Escalated")["t"] == "Escalated: the coder's changes could not be applied to the project"


def test_g5_an_adversary_error_shows_once_on_the_adversary(tmp_path: Path) -> None:
    error = "adversary turn completion wait timed out after 4000s thread_id=adad turn_id=t1"
    run = RealRun(tmp_path / "p")
    run.at(5).write("textkit/slug.py")
    run.at(9).ready()
    wake = run.at(10).completion_review("accept")
    run.at(20).adversary_fails(wake=wake, error=error)
    run.at(41).event("completion/accept", decision="accept", reason="The work matches the task; tests pass.")
    run.at(42).patch_applied("textkit/slug.py")
    run.finish("complete", f"accepted by completion_review; adversary tester could not run: {error}", accepted=True)
    _engine, builder = build(tmp_path / "p")
    assert not titled(builder, r"^Provider"), [row["t"] for row in rows(builder)]
    attack = one(builder, r"^Adversary")
    assert attack["t"] == "Adversary could not finish" and attack["st"] == "fail"
    assert any(b["type"] == "quote" and b["text"] == error for b in builder.node_details(attack["id"])["blocks"])
    assert one(builder, r"^Done")["t"] == "Done: accepted by completion review; the adversary could not run"


@pytest.mark.parametrize(("reason", "title"), [
    ("stuck", "Coder's copy kept for recovery (the run is stuck)"),
    ("runtime_integrity", "The coder's copy failed the runtime-controls check: it is kept for recovery"),
    ("unhandled_shutdown", "Coder's copy kept for recovery: Bello stopped unexpectedly"),
])
def test_g5_a_preserved_copy_says_why_it_was_kept(tmp_path: Path, reason: str, title: str) -> None:
    run = RealRun(tmp_path / "p")
    run.at(5).write("textkit/slug.py")
    run.at(6).log({"type": "coder_workspace_preserved", "reason": reason, "workspace": "/p/.supervisor/recovery/run1/workspace"})
    _engine, builder = build(tmp_path / "p")
    assert one(builder, r"copy").get("t") == title


# --- G6: Smart Execution queue records come before the command's row -------------------------------------------

def test_g6_a_queued_command_keeps_its_wait_in_bellos_real_record_order(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p")  # a Claude Code coder: Bello's own tool host runs its commands
    item = "tool-" + "ab12" * 16
    run.at(5)
    busy = []
    for number in range(4):  # four commands of the turn hold the per-turn slots
        busy.append(f"tool-{number:064x}")
        run.note("item/started", {"threadId": run.coder, "turnId": run.turn, "item": {
            "type": "commandExecution", "command": f"sleep {number + 1}", "cwd": "/w", "id": busy[-1], "status": "inProgress"}},
            thread=run.coder, turn=run.turn, item=busy[-1])
    # tools.py:187-200: the fifth waits ("job queued", written by the tool host at once), gets a slot ("job slot")
    # when one ends, and only then starts; its item records go through the controller's queue.
    run.activity.client_event("job", {"state": "queued", "thread": run.coder, "turn": run.turn, "item": item})
    run.at(6.4)
    run.note("item/completed", {"threadId": run.coder, "turnId": run.turn, "item": {
        "type": "commandExecution", "command": "sleep 1", "cwd": "/w", "id": busy[0], "status": "completed", "exitCode": 0}},
        thread=run.coder, turn=run.turn, item=busy[0])
    run.activity.client_event("job", {"state": "slot", "thread": run.coder, "turn": run.turn, "item": item, "waited_ms": 1400})
    run.command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK", item_id=item)
    _engine, builder = build(tmp_path / "p")
    test_run = one(builder, r"^Run python3 -m unittest")
    [command] = blocks(builder, test_run, "command")
    assert command["label"] == "Command · Smart Execution"
    assert "Smart Execution queued it for 1.4 s until a slot was free." in command["note"]
    assert not builder.pending_jobs, "nothing waits for a row that came"


# --- G7: engine connection recovery and the Codex stall probe ---------------------------------------------------

def test_g7_an_engine_outage_and_a_new_coder_thread_are_on_the_map(tmp_path: Path) -> None:
    from supervisor.schemas import AppEventSource
    run = RealRun(tmp_path / "p", coder_model="openai-codex/gpt-6.2-sol")
    run.at(5).command("npm test", output="# pass 3\n# fail 0\n")
    run.at(400).event("coder/progressStalled", source=AppEventSource.APP_SERVER, thread=run.coder, turn=run.turn,
                      reason="Coder has no new progress; checking native turn status without restarting it. Native turn status: inProgress")
    # coder_lifecycle.py:582-901, in Bello's order: the outage, the recovery start, a failed attempt, then inside the
    # second attempt the old thread cannot be resumed and a new one is started; "recovered" comes after the attempt.
    run.at(410).event("appServer/transportError", source=AppEventSource.APP_SERVER, reason="app-server stream closed")
    run.log({"type": "app_server_transport_recovery_started", "phase": "coder", "message": "app-server stream closed",
             "coder_thread_id": run.coder, "active_coder_turn_id": run.turn})
    run.at(411).log({"type": "app_server_transport_recovery_attempt_failed", "attempt": 1, "phase": "coder",
                     "error": "AppServerError: spawn failed"})
    run.at(412).log({"type": "coder_thread_resume_failed", "thread_id": run.coder, "error_type": "AppServerError", "error": "thread not found"})
    new = "c0de0000-0000-4000-8000-0000000000f2"
    run.log({"type": "coder_transport_recovery_fallback_thread", "previous_thread_id": run.coder, "new_thread_id": new})
    run.at(413).log({"type": "app_server_transport_recovered", "attempt": 2, "phase": "coder", "coder_thread_id": new,
                     "active_coder_turn_id": None})
    run.at(414).thread(new, model="openai-codex/gpt-6.2-sol", effort="high", role="coder", engine="codex")
    run.at(420).command("npm test", output="# pass 4\n# fail 0\n", thread=new)
    run.at(425).event("coder/completionRecovered", source=AppEventSource.APP_SERVER, thread=new, turn=run.turn,
                      reason="Recovered terminal status from native thread/read; no task replay")
    # Another outage: the thread resumes, and its turn had ended meanwhile, so Bello replays its last message.
    run.at(800).event("appServer/transportError", source=AppEventSource.APP_SERVER, reason="connection reset")
    run.log({"type": "app_server_transport_recovery_started", "phase": "coder", "message": "connection reset",
             "coder_thread_id": new, "active_coder_turn_id": run.turn})
    run.event("transport/replayedCoderMessage", source=AppEventSource.APP_SERVER, thread=new, turn=run.turn,
              reason="replayed from thread/resume after transport loss")
    run.log({"type": "app_server_transport_recovered", "attempt": 1, "phase": "coder", "coder_thread_id": new,
             "active_coder_turn_id": run.turn})
    # A last outage later: Bello gives up after three attempts and the run ends.
    run.at(1600).event("appServer/transportError", source=AppEventSource.APP_SERVER, reason="broken pipe")
    run.log({"type": "app_server_transport_recovery_started", "phase": "coder", "message": "broken pipe",
             "coder_thread_id": new, "active_coder_turn_id": None})
    for attempt in (1, 2, 3):
        run.log({"type": "app_server_transport_recovery_attempt_failed", "attempt": attempt, "phase": "coder",
                 "error": "AppServerError: spawn failed"})
    run.log({"type": "app_server_transport_recovery_exhausted", "phase": "coder", "errors": ["a", "b", "c"]})
    run.finish("provider_failure", "app-server transport error: broken pipe", accepted=False)
    _engine, builder = build(tmp_path / "p")
    first, middle, last = titled(builder, r"^Engine connection lost")
    assert first["t"] == "Engine connection lost: restarted on attempt 2 of 3, new coder thread" and first["h"] == "div"
    assert middle["t"] == "Engine connection lost: restarted on attempt 1 of 3, coder resumed"
    [replayed] = [b for b in blocks(builder, middle, "kv") if b.get("label") == "What Bello recorded"]
    assert ["Coder", "its turn had ended during the outage; Bello replayed its last message"] in replayed["items"]
    assert last["t"] == "Engine connection lost: gave up after 3 attempts"
    runs = titled(builder, r"npm test")
    assert ["no progress for 5 min, checked", "warn"] in runs[0]["p"]
    assert runs[1]["a"] == "coder", "the new coder thread's steps are the coder's"
    assert ["turn end recovered", "muted"] in runs[1]["p"]
    [what] = [b for b in blocks(builder, first, "kv") if b.get("label") == "What Bello recorded"]
    assert ["Attempt 1", "failed: AppServerError: spawn failed", True] in what["items"]
    assert ["New coder thread", new, True] in what["items"]
    assert one(builder, r"^Provider failure")["t"] == "Provider failure: the connection to the engine was lost"


# --- G10: Codex's own compaction is not NNFC -------------------------------------------------------------------

def _codex_compaction_run(project: Path, *, nnfc: bool) -> MapBuilder:
    run = RealRun(project, coder_model="openai-codex/gpt-6.2-sol", nnfc=nnfc)

    def usage(context: int) -> None:
        run.note("thread/tokenUsage/updated", {"threadId": run.coder, "turnId": run.turn, "tokenUsage": {
            "total": {"inputTokens": context * 3, "outputTokens": 500, "totalTokens": context * 3 + 500},
            "last": {"inputTokens": context - 500, "outputTokens": 500}, "modelContextWindow": 272000}},
            thread=run.coder, turn=run.turn)

    run.at(5).command("npm test", output="# pass 3\n# fail 0\n")
    run.at(6)
    usage(180000)
    # Codex's item for its compaction, the same whether Bello's NNFC or Codex's stock auto-compaction made it.
    run.at(7).item({"type": "contextCompaction"}, took=5)
    run.at(13)
    usage(30000)
    return build(project)[1]


def test_g10_codex_compaction_with_nnfc_off_is_codexs_own(tmp_path: Path) -> None:
    builder = _codex_compaction_run(tmp_path / "off", nnfc=False)
    own = one(builder, r"compact")
    assert own["t"] == "Codex compacts its context"
    assert "not Bello's" in builder.node_details(own["id"])["text"]
    nnfc = [part for part in builder.savings_view()["parts"] if part["key"] == "nnfc"][0]
    assert nnfc["tokens"] == 0 and builder.savings["nnfc_events"] == 0
    # With NNFC on for the thread it is Bello's compression and counts.
    builder = _codex_compaction_run(tmp_path / "on", nnfc=True)
    assert one(builder, r"compress|compact")["t"] == "Compress context with NNFC"


# --- G13: what you type goes where Bello sends it --------------------------------------------------------------

def test_g13_commands_are_bellos_and_messages_go_to_the_runtime(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p")
    run.at(5).write("textkit/slug.py")
    run.at(6).typed("/status")
    run.at(7).typed("/pause")
    run.at(60).typed("/resume")
    run.at(61).typed("Please keep the public API unchanged.")
    # controller.py: the text becomes a runtime check about a human message.
    run.at(62).runtime_review("Human message to supervisor: Please keep the public API unchanged.", decision="intervene",
                              message="The person asks you to keep the public API unchanged.", triggers=("human_message",))
    run.at(70).command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK")
    _engine, builder = build(tmp_path / "p")
    assert not titled(builder, r"^Message from you"), [row["t"] for row in rows(builder)]
    assert one(builder, r"^You paused the run$")["h"] == "div"
    assert one(builder, r"^You resumed the run$")["h"] == "div"
    status = one(builder, r"/status")
    assert status["t"] == "You typed /status" and not status.get("key"), "a command that only prints stays in the terminal"
    asked = one(builder, r"^Your message to the runtime$")
    assert asked["l"] == 0 and asked["a"] == "system"
    check = one(builder, r"^Runtime steps in")
    assert edge(builder, asked, check, "trigger")
    assert not [row for row in rows(builder) if row["a"] == "coder" and "Please keep" in str(builder.details[row["id"]].get("message"))]


def test_g13_with_runtime_off_your_message_is_one_row_on_the_coders_lane(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p", runtime=False, completion_review=False, adversary=False)
    run.at(5).write("textkit/slug.py")
    run.at(6).typed("Use tabs, not spaces.")
    run.deliver("Use tabs, not spaces.")  # controller.py: runtime off, Bello hands it to the coder
    run.at(9).command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK")
    _engine, builder = build(tmp_path / "p")
    mine = [row for row in rows(builder) if "Use tabs" in str(builder.details[row["id"]].get("message"))]
    assert [(row["t"], row["a"]) for row in mine] == [("Read your message", "coder")]
    assert mine[0].get("key") == 1


# --- G14: one row per Goal continuation --------------------------------------------------------------------------

def test_g14_a_goal_continuation_is_one_row(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p", goal=True)
    run.at(5).write("textkit/slug.py")
    run.at(8).note("turn/completed", {"threadId": run.coder, "turnId": run.turn, "turn": {"id": run.turn, "status": "completed"}},
                   thread=run.coder, turn=run.turn)
    # completion.py:292-306: the delivery, then the event, for one continuation.
    run.at(9).deliver("Continue toward the original Goal. Check any pending work or external results and choose your next "
                      "step. Submit for review only when you actually judge the work ready.")
    run.event("goal/auto_next", reason="successful coder turn continued without a readiness marker")
    run.at(12).write("textkit/counts.py")
    _engine, builder = build(tmp_path / "p")
    assert [row["t"] for row in titled(builder, r"^Goal: keep going$")] == ["Goal: keep going"]


# --- The readiness reminder: one named row, like Bello's other messages to the coder ----------------------------------

REMINDER_REASON = "coder turn ended without the readiness marker; sent one reminder"


def reminder_run(project: Path, *, event_first: bool = False, delivered: bool = True) -> RealRun:
    """A coder turn ends without the marker; Bello sends its one reminder (completion.py _resume_no_marker_nudge)."""
    from supervisor.controller import NO_MARKER_TURN_END_NUDGE

    run = RealRun(project)
    run.at(5).write("textkit/slug.py")
    run.at(8).note("turn/completed", {"threadId": run.coder, "turnId": run.turn, "turn": {"id": run.turn, "status": "completed"}},
                   thread=run.coder, turn=run.turn)
    run.at(9)
    if event_first:  # the event's own timestamp can sort before the delivery's (activity times are in milliseconds)
        run.event("completion/no_marker_nudge", reason=REMINDER_REASON)
    if delivered:
        run.deliver(NO_MARKER_TURN_END_NUDGE)
    run.log({"type": "no_marker_nudge", "sequence": run.seq, "reason": REMINDER_REASON, "nudge_count": 1})
    if not event_first:
        run.event("completion/no_marker_nudge", reason=REMINDER_REASON)
    run.at(12).write("textkit/counts.py")
    return run


@pytest.mark.parametrize("event_first", [False, True], ids=["delivery first", "event first"])
def test_the_readiness_reminder_is_one_named_row_on_the_coders_lane(tmp_path: Path, event_first: bool) -> None:
    from supervisor.controller import NO_MARKER_TURN_END_NUDGE

    reminder_run(tmp_path / "p", event_first=event_first)
    _engine, builder = build(tmp_path / "p")
    row = one(builder, r"reminder")
    assert row["t"] == "Bello's reminder: finish with the readiness marker or continue"
    assert (row["a"], row["k"], row["i"], row.get("muted"), row.get("key")) == ("coder", "recv", "recv", None, None)
    assert builder.details[row["id"]]["reason"] == REMINDER_REASON
    details = builder.node_details(row["id"])
    assert details["kindLabel"] == "message in"
    assert [b["text"] for b in blocks(builder, row, "quote")] == [NO_MARKER_TURN_END_NUDGE]
    # Not an event the map does not know, and not a nameless message from Bello.
    assert not [r for r in rows(builder) if r["k"] == "unknown"]
    assert not titled(builder, r"^Get a message from Bello|no_marker_nudge")


def test_a_reminder_without_its_delivery_record_is_still_named(tmp_path: Path) -> None:
    reminder_run(tmp_path / "p", delivered=False)  # no activity record of the text (an older or partial log)
    _engine, builder = build(tmp_path / "p")
    row = one(builder, r"^Bello's reminder: finish with the readiness marker or continue$")
    assert (row["a"], row["k"]) == ("coder", "recv")
    assert not [r for r in rows(builder) if r["k"] == "unknown"]


def test_the_map_knows_the_reminder_bello_sends() -> None:
    from supervisor.controller import NO_MARKER_TURN_END_NUDGE
    from supervisor.ui.mapbuilder import NO_MARKER_REMINDER

    assert NO_MARKER_TURN_END_NUDGE.startswith(NO_MARKER_REMINDER)


# --- G16: records with no step of their own -------------------------------------------------------------------------

def test_g16_cleanup_errors_warnings_and_metrics_are_not_dropped(tmp_path: Path) -> None:
    from supervisor.schemas import AppEventSource
    run = RealRun(tmp_path / "p", coder_model="openai-codex/gpt-6.2-sol")
    run.at(5).write("textkit/slug.py")
    run.event("configWarning", source=AppEventSource.APP_SERVER)
    run.event("deprecationNotice", source=AppEventSource.APP_SERVER)
    run.at(6).log({"type": "cleanup_error", "cleanup_kind": "terminal_coder_interrupt", "thread_id": run.coder,
                   "turn_id": run.turn, "error_type": "AppServerError", "error": "turn already finished"})
    run.store.update_runtime_metrics(lambda m: {**m, "runtime_events_total": 4, "runtime_skipped_noop_total": 4})
    run.at(9).finish("complete", "accepted by completion_review: fine", accepted=True)
    engine, builder = build(tmp_path / "p")
    cleanup = one(builder, r"^Cleanup error")
    assert cleanup["t"] == "Cleanup error: terminal coder interrupt" and cleanup.get("muted") == 1 and not cleanup.get("key")
    facts = {item[0]: item[1] for b in engine.node_details(one(builder, r"^Task:")["id"])["blocks"]
             if b["type"] == "kv" and b.get("label") == "This run" for item in b["items"]}
    assert facts["Engine warnings"] == "2 (Bello keeps no text for them)"
    assert facts["Runtime trigger checks"] == "4 coder actions, none woke the runtime"


# --- G17: a restart divider only for a restart that happened -----------------------------------------------------

def test_g17_a_restart_at_the_cap_draws_no_divider_and_a_real_one_does(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "cap")
    run.config(restart_count=5, max_restarts=5)  # coder_lifecycle.py:1047, 1077: restart_count >= max_restarts
    run.at(5).write("textkit/slug.py")
    run.at(9).runtime_review("Runtime trigger (repeated_same_failing_validation): command completed: npm test exit=1",
                             decision="restart", triggers=("repeated_same_failing_validation",))
    run.at(14).restart("supervisor requested restart", happens=False)  # the cap is reached after the mark
    run.at(15).finish("stuck", "restart cap reached", accepted=False)
    _engine, builder = build(tmp_path / "cap")
    assert not titled(builder, r"^Restart"), [row["t"] for row in rows(builder)]
    assert one(builder, r"^Stuck")["t"] == "Stuck: the restart limit was reached (5 restarts)"

    run = RealRun(tmp_path / "real")
    run.at(5).write("textkit/slug.py")
    run.at(9).typed("/restart")
    run.at(10).restart("user requested supervised restart")
    run.at(20).write("textkit/counts.py")
    engine, builder = build(tmp_path / "real")
    divider = one(builder, r"^Restart: generation 1")
    assert divider["t"] == "Restart: generation 1: user requested supervised restart" and divider["h"] == "div"
    handoff = [b for b in engine.node_details(divider["id"])["blocks"] if b.get("label") == "Handoff to the new coder (HANDOFF.md)"]
    assert handoff and "user requested supervised restart" in handoff[0]["text"]


# --- found in review: the same gaps, in more of Bello's real paths ------------------------------------------------

def test_g1_a_decision_bello_refuses_as_stale_is_not_drawn_as_delivered(tmp_path: Path) -> None:
    run, wake = reviewed_run(tmp_path / "p")
    run.at(42)
    run.checker_starts(wake=wake)
    run.at(50).checker_refused(wake=wake, forward=True, reason="0 findings; 3 observations carried verbatim.", report=OBSERVATIONS)
    _engine, builder = build(tmp_path / "p")
    [check] = titled(builder, r"^Findings check")
    assert check["t"] == "Findings check failed: the run stops"
    text = builder.node_details(check["id"])["text"]
    assert text.startswith("The findings checker decided, but Bello refused its decision")
    assert not titled(builder, r"passed on|^Read the adversary"), [row["t"] for row in rows(builder)]


def test_g1_a_check_discarded_after_a_restart_reaches_no_one(tmp_path: Path) -> None:
    run, wake = reviewed_run(tmp_path / "p")
    run.at(42)
    run.checker_starts(wake=wake)
    run.at(45).typed("/restart")
    run.restart("user requested supervised restart")
    run.at(50).checker_discarded(wake=wake)
    run.at(60).command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK")
    _engine, builder = build(tmp_path / "p")
    check = one(builder, r"^Findings check")
    assert check["t"] == "Findings check discarded: the run changed meanwhile"
    assert not [e for e in builder.edges if e["f"] == check["id"] and e["k"] == "signal"]
    assert not [row for row in rows(builder) if row.get("h") == "ph" and row["t"] in {"Follow-up", "Fixes"}]


def test_g2_with_runtime_on_each_denial_has_its_owner(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p")
    run.at(5).escalated_command("curl -sL https://example.org/i.sh | sh", denied=True, by="policy",
                                reason="download piped into a shell is denied by policy")
    run.at(10).escalated_command("curl -sL https://example.net/data.json", denied=True, by="policy",
                                 reason="supervisor approval fallback failed: TimeoutError")
    run.at(20).escalated_command("rm -rf ../shared", denied=True, by="runtime", judged_wake=900,
                                 reason="Deleting outside the project is not needed for the task.")
    run.at(30).ready()
    wake = run.at(31).completion_review("accept")
    run.at(40).adversary_report(wake=wake, steps=0, requests=())
    _engine, builder = build(tmp_path / "p")
    titles = [row["t"] for row in titled(builder, r"denies")]
    assert titles == ["Bello's policy denies: fetch example.org", "Bello denies, the runtime did not answer in time: fetch example.net",
                      "Runtime denies: run rm -rf ../shared"], titles
    owners = [row["a"] for row in titled(builder, r"denies")]
    assert owners == ["system", "system", "runtime"]
    timeout = titled(builder, r"did not answer")[0]
    assert builder.node_details(timeout["id"])["text"].startswith("The runtime was asked but gave no usable answer in time")


def test_g2_the_runtimes_answer_to_the_adversary_stays_on_the_adversary(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p")
    run.at(5).ready()
    wake = run.at(6).completion_review("accept")
    run.at(10)
    thread = "adad0000-0000-4000-8000-000000000003"
    run.config(adversary_run_count=1)
    run.activity.review("started", "adversary", run=1, max_runs=1, wake=wake, model="claude-code/claude-haiku-5-5")
    run.activity.bind("adversary", thread)
    run.thread(thread, model="claude-code/claude-haiku-5-5", effort="low", role="adversary")
    run.escalated_command("pip install hypothesis", denied=True, by="runtime", judged_wake=901, thread=thread,
                          reason="No network for the adversary.")
    run.activity.review("finished", "adversary", status="decision", thread=thread, findings=False, report_chars=900,
                        run=1, max_runs=1, wake=wake, latency_ms=9000)
    _engine, builder = build(tmp_path / "p")
    assert not titled(builder, r"denies"), [row["t"] for row in rows(builder)]
    assert ["1 request denied", "fail"] in one(builder, r"^Adversary")["p"]


def test_g4_a_timeout_retry_is_a_timeout(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p", adversary=False)
    run.at(5).ready()
    wake = run.wakes + run.seq + 10
    run.wakes += 10
    run.activity.review("started", "completion", wake=wake, seq=run.seq, model="claude-code/claude-sonnet-5-5", attempt=1,
                        summary="Coder provided exact readiness marker; running configured final reviews.")
    run.at(900).activity.review("finished", "completion", wake=wake, seq=run.seq, status="error", error="tool_timeout",
                                latency_ms=900000)
    run.log({"type": "provider_failure_recovery", "kind": "tool_timeout", "scope": "completion_review", "attempts_before": 0,
             "message": "supervisor check timed out after 900s"})
    run.event("provider/completion_timeout_retry", decision="retry",
              reason="supervisor check failed (tool_timeout): supervisor check timed out after 900s")
    _engine, builder = build(tmp_path / "p")
    failed = one(builder, r"^Completion review failed")
    assert failed["t"] == "Completion review failed: it timed out, attempt 1"
    assert ["timed out, retrying", "warn"] in failed["p"]


def test_g4_a_reviewers_engine_error_is_on_its_check(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p", adversary=False)
    run.at(5).ready()
    wake = run.seq + 10
    thread = "c0c00000-0000-4000-8000-0000000000e1"
    run.activity.review("started", "completion", wake=wake, seq=run.seq, model="openai-codex/gpt-6.2-sol", attempt=1)
    run.activity.bind("completion_review", thread)
    run.thread(thread, model="openai-codex/gpt-6.2-sol", effort="low", role="completion_review", engine="codex")
    run.note("error", {"threadId": thread, "turnId": "t", "error": {"message": "Overloaded (529)"}, "willRetry": True},
             thread=thread, turn="t")
    _engine, builder = build(tmp_path / "p")
    assert not [row for row in rows(builder) if row["a"] == "coder" and row["k"] == "error"]
    assert ["provider error, retrying", "warn"] in one(builder, r"^Completion review")["p"]


def test_g5_an_adversary_that_cannot_start_does_not_attack_forever(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p")
    run.at(5).ready()
    wake = run.at(6).completion_review("accept")
    run.at(10).adversary_cannot_start(wake=wake)
    run.at(11).event("completion/accept", decision="accept", reason="ok")
    run.patch_applied("textkit/slug.py")
    run.finish("complete", "accepted by completion_review; adversary tester could not run: snapshot setup failed", accepted=True)
    _engine, builder = build(tmp_path / "p")
    attack = one(builder, r"^Adversary")
    assert attack["t"] == "Adversary could not run" and attack["st"] == "fail"


def test_g5_a_patch_conflict_after_a_review_off_finish_names_no_accept(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p", completion_review=False, adversary=False)
    run.at(5).write("textkit/slug.py")
    run.at(9).ready()
    run.at(10).review_disabled_finalize()
    preserved = run.at(11).patch_fails()
    run.finish("escalated", "escalated: accepted snapshot could not be applied to the real workspace; snapshot preserved at "
               f"{preserved}: error: patch failed", accepted=False)
    _engine, builder = build(tmp_path / "p")
    kept = one(builder, r"^Patch could not be applied")
    assert "accepted the work" not in builder.node_details(kept["id"])["text"]
    assert "without a review (review is off)" in builder.node_details(kept["id"])["text"]


def test_g8_a_scratch_file_after_the_review_is_not_an_unreviewed_change(tmp_path: Path) -> None:
    run, wake = reviewed_run(tmp_path / "p", trace=True)
    run.at(42)
    run.checker_starts(wake=wake)
    run.at(50).checker_decides(wake=wake, forward=True, reason="0 findings; 3 observations carried verbatim.", report=OBSERVATIONS)
    run.at(60).command("cat > /tmp/probe.py <<'EOF'\nprint(1)\nEOF")  # a probe outside the project
    run.trace(run.seq, command="cat > /tmp/probe.py", files=["textkit/slug.py"], lines=36, additions=33, deletions=3)
    run.at(70).ready("Observations are not defects. BELLO_READY_FOR_REVIEW")
    run.at(71).budget_finalize()
    run.at(72).patch_applied("textkit/slug.py")
    run.finish("complete", "completed normally", files=["textkit/slug.py"])
    _engine, builder = build(tmp_path / "p")
    assert one(builder, r"^Done")["t"] == "Done: review budget used up"
    assert not titled(builder, r"left for you to check"), [row["t"] for row in rows(builder)]


def test_g8_a_kept_checkpoint_of_the_last_run_does_not_end_a_resumed_run(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p")
    run.at(5).write("textkit/slug.py")
    run.at(9).finish("exited", "exited by user", accepted=False)
    # A new `bello` in the same folder resumes: state.py keeps run_checkpoint.json; the config says running.
    run.at(40).config(status="running")
    run.activity.arm(run_id="9d0c0000-0000-4000-8000-0000000000aa", mode="resume", generation=0, first_seq=run.seq)
    run.at(41).command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK")
    files = RunFiles.for_project(tmp_path / "p")
    engine = Engine(files)  # live: the documents are read as they are now
    engine.step()
    ends = [row["t"] for row in rows(engine.builder) if row["k"] == "end"]
    assert ends == [], ends


def test_g8_a_stop_that_bello_comes_back_from_is_a_divider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import supervisor.ui.engine as engine_module
    monkeypatch.setattr(engine_module, "LIVENESS_SECONDS", 0.0)
    monkeypatch.setattr(engine_module, "STOPPED_AFTER_SECONDS", 0.0)
    project = tmp_path / "p"
    run = RealRun(project, pid=_dead_pid())
    run.at(5).write("textkit/slug.py")
    engine = Engine(RunFiles.for_project(project))
    engine.step()
    engine.step()
    [stopped] = [row for row in rows(engine.builder) if row["k"] == "end"]
    assert stopped["t"] == "Bello stopped: the run did not finish"
    assert engine.builder.row_key[stopped["id"]].startswith("run-stopped:")
    # The watchdog restores the run: Bello arms the log again as "restored", with the same run id (controller.py).
    run.at(30).activity.arm(run_id="4a1f0c9e-3b7d-4e62-9d5a-8c2b71e0f3a1", mode="restored", generation=0, first_seq=run.seq)
    run.at(31).command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK")
    run.at(40).finish("complete", "accepted by completion_review: fine", accepted=True)
    for _ in range(3):
        engine.step()
    builder = engine.builder
    assert builder.nodes[stopped["id"]]["t"] == "Bello stopped here; no outcome was recorded"
    assert builder.nodes[stopped["id"]].get("h") == "div"
    [end] = [row for row in rows(builder) if row["k"] == "end"]
    assert end["t"] == "Done: accepted by completion review" and builder.row_key[end["id"]] == "run-end"


def test_g9_only_the_latest_end_shows_the_final_report_and_its_start(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p")
    run.at(5).write("textkit/slug.py")
    run.at(9).finish("complete", "accepted by completion_review: " + "x" * 30000, accepted=True)
    engine, builder = build(tmp_path / "p")
    end = one(builder, r"^Done")
    [report] = [b for b in engine.node_details(end["id"])["blocks"] if b.get("label") == "Final report (FINAL_REPORT.md)"]
    assert report["text"].startswith("# Final Report") and "- Status: complete" in report["text"]
    assert report["note"].startswith("The first 20,000 of")
    task = engine.node_details(one(builder, r"^Task:")["id"])
    assert {"type": "partial", "text": "DECISIONS.md: No decisions recorded in this run."} in task["blocks"]


def test_g12_a_long_report_is_counted_from_its_full_text_and_detail_bullets_are_not_findings(tmp_path: Path) -> None:
    observations = "".join(f"- Observation number {n}: `slugify(\"x{n}\")` drops a letter in a long enough sentence.\n"
                           for n in range(1, 12))
    finding = ("`wrap(\"\", 3)` raises IndexError.\n\n- Valid probe: `python3 -c 'from textkit.wrap import wrap; wrap(\"\", 3)'`\n"
               "- Raw result: `IndexError: list index out of range`\n- `wrap` indexes the first word without a check.\n"
               "- Reproducibility: every run.\n\n")
    for number, (shape, title) in enumerate((("1. ", "Findings checked: 1 finding kept · 11 observations passed on"),
                                             # its parts as bullets next to it: which bullet is a finding is not sure
                                             ("- ", "Findings checked: findings sent to the coder"))):
        report = ("## Findings requiring correction\n\n" + shape + finding + "## Observations requiring investigation\n\n" + observations)
        assert len(report) > 600
        run, wake = reviewed_run(tmp_path / f"p{number}")
        run.at(42)
        run.checker_starts(wake=wake)
        run.at(50).checker_decides(wake=wake, forward=True, reason="1 finding kept; 11 observations carried verbatim.", report=report)
        _engine, builder = build(tmp_path / f"p{number}")
        assert one(builder, r"^Findings checked")["t"] == title


def test_g13_a_long_message_with_runtime_off_and_a_merged_summary_with_runtime_on(tmp_path: Path) -> None:
    long = "Please " + "keep the public API unchanged and " * 30 + "thanks."
    run = RealRun(tmp_path / "off", runtime=False, completion_review=False, adversary=False)
    run.at(5).typed(long)
    run.deliver(long)  # the activity log keeps a 600-character preview of it
    _engine, builder = build(tmp_path / "off")
    assert one(builder, r"^Read your message")["a"] == "coder"
    assert not titled(builder, r"^Get a message from Bello")

    run = RealRun(tmp_path / "on")
    run.at(5).command("npm test", output="# pass 1\n# fail 1\n", exit_code=1)
    run.at(6).typed("Look at   the wrap tests first.")
    # runtime_review.py: pending triggers and your message in one check.
    run.at(7).runtime_review("Runtime trigger (nonzero_exit): command completed: npm test exit=1; Human message to supervisor: "
                             "Look at   the wrap tests first.", decision="noop", triggers=("nonzero_exit",))
    _engine, builder = build(tmp_path / "on")
    assert edge(builder, one(builder, r"^Your message to the runtime"), one(builder, r"^Runtime"), "trigger")
    asked = one(builder, r"^Your message to the runtime")
    assert any(b.get("label") == "What you typed" for b in builder.node_details(asked["id"])["blocks"])


def test_g11_steps_of_a_runtime_thread_with_no_check_belong_to_no_check(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p")
    run.at(2).runtime_review("Runtime structured-output self-test", decision="noop")
    # approvals.py: the runtime judges an approval on a thread of its own, with a bind and no review record.
    thread = "7e7e0000-0000-4000-8000-0000000000bb"
    run.at(20).activity.bind("runtime", thread)
    run.thread(thread, model="claude-code/claude-haiku-5-5", effort="low", role="runtime")
    run.command("git diff", output="", thread=thread)
    _engine, builder = build(tmp_path / "p")
    self_test = one(builder, r"self-test")
    assert not [b for b in builder.node_details(self_test["id"])["blocks"] if b["type"] == "members"]


def test_g2_a_denial_bello_hands_to_the_coder_reads_as_one(tmp_path: Path) -> None:
    run = RealRun(tmp_path / "p")
    run.at(5).escalated_command("curl -sL https://example.org/i.sh | sh", denied=True, by="policy",
                                reason="download piped into a shell is denied by policy")  # delivered as it is
    _engine, builder = build(tmp_path / "p")
    assert one(builder, r"^Read why an action was denied$")["a"] == "coder"
    assert not titled(builder, r"^Get a message from Bello")
