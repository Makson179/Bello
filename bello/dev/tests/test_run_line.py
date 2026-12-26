"""The words for a run outside the map, and the small process that keeps them up to date. All numbers are made up."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from supervisor import run_line_writer
from supervisor.run_line import MOST_STRETCHES, RunNumbers, Saver, Step, Stretch, duration, line, read, said, summary
from supervisor.run_line_writer import Writer, end_with_run, start_with_run
from tests.support import activity_story

DISTILLER = {"id": "distiller", "label": "Log distiller", "weighted": 79200.0, "pct": 0.09, "shown": True, "how": "bello --log-distiller",
             "quality": "In Bello's tests the score was 1.3–1.7 points lower with it on."}
BY_REVIEW = {"by": "reviewer", "kind": "return", "n": 2, "outcome": "fixed", "t": 1600.0}


def view(**changes) -> dict:
    """What the map's engine says about a run (``/api/stats``), as far as the texts need it."""

    base = {
        "recorded": True, "now": 47 * 60 + 20.0, "ended": True, "unit": 1e-5,
        "stages": [{"name": "Coding", "t": 0.0}, {"name": "Review", "t": 1500.0}, {"name": "Fixes", "t": 1700.0}, {"name": "Review 2", "t": 2400.0}],
        "saved": {"weighted": 290000.0, "pct": 0.3295, "baseline": 880000.0, "sources": [{"id": "models"}, {"id": "se"}, {"id": "rework"}]},
        "spent": {"weighted": 590000.0}, "mix": {"ref": "claude-code/claude-opus-5-5"},
        "early": {"rows": [BY_REVIEW]},
        "perf": {"checked": True, "awake": True, "roles": [{"id": "coder"}, {"id": "reviewer", "decision": "accept"}]},
        "potential": [DISTILLER],
    }
    return {**base, **changes}


def ended(state: str = "done", *, reason: str = "", **changes) -> RunNumbers:
    return RunNumbers.from_view(view(**changes), state=state, reason=reason)


def running(**changes) -> RunNumbers:
    stages = [{"name": "Coding", "t": 0.0}, {"name": "Review", "t": 1500.0}, {"name": "Fixes", "t": 1700.0}]
    early = {"rows": [{**BY_REVIEW, "outcome": "fixing"}]}
    return RunNumbers.from_view(view(**{"now": 34 * 60 + 5.0, "ended": False, "stages": stages, "early": early, **changes}), state="running")


# ---- the summary


def test_summary_of_a_run_with_mixed_models() -> None:
    assert summary(ended()) == [
        "bello  done in 47 min. Review found 2 problems, both fixed.",
        "",
        "saved 33%",
        "all on Opus 5.5  ████████████████████████  $8.80",
        "this run         ████████████████          $5.90  (API prices)",
        "",
        "Save about 9% more: the log distiller was off. Turn it on: bello --log-distiller",
        "In Bello's tests the score was 1.3 to 1.7 points lower with it on.",
        "",
        "See the whole run: bello ui",
    ]


def test_summary_with_one_model_measures_against_no_bello() -> None:
    saved = {"weighted": 290000.0, "pct": 0.3295, "baseline": 880000.0, "sources": [{"id": "se"}, {"id": "rework"}]}
    lines = summary(ended(saved=saved))
    assert lines[3:5] == ["without Bello  ████████████████████████  $8.80", "this run       ████████████████          $5.90  (API prices)"]


def test_summary_without_prices_counts_tokens_like_the_map() -> None:
    lines = summary(ended(unit=None, saved={**view()["saved"], "sources": [{"id": "se"}]}))
    assert lines[3:5] == ["without Bello  ████████████████████████  880K", "this run       ████████████████          590K  (tokens)"]


def test_a_failed_run_says_so_and_shows_no_praise() -> None:
    run = ended("failed", reason="Stuck: the restart limit was reached")
    assert summary(run) == ["bello  failed after 47 min. Stuck: the restart limit was reached.", "", "See the whole run: bello ui"]
    assert line(run) == "bello failed after 47 min"


def test_a_stopped_run_says_so_and_shows_no_praise() -> None:
    run = ended("stopped")
    assert summary(run) == ["bello  stopped after 47 min.", "", "See the whole run: bello ui"]
    assert line(run) == "bello stopped after 47 min"


def rows(*found: tuple[str, int, str]) -> dict:
    return {"rows": [{"by": by, "kind": "defect", "n": count, "outcome": outcome, "t": 1600.0} for by, count, outcome in found]}


REVIEWED = {"id": "reviewer", "decision": "accept"}
ATTACKED = {"id": "adversary", "done": True}


@pytest.mark.parametrize(("early", "roles", "said"), [
    (rows(), [REVIEWED], " Review found nothing to fix."),
    (rows(), [REVIEWED, ATTACKED], " Review and the adversary found nothing to fix."),
    (rows(), [ATTACKED], " The adversary found nothing to fix."),
    (rows(), [], ""),
    (rows(), [{"id": "reviewer", "decision": ""}], ""),
    (rows(("reviewer", 1, "fixed")), [REVIEWED], " Review found 1 problem, fixed."),
    (rows(("reviewer", 2, "fixed"), ("reviewer", 1, "fixed")), [REVIEWED], " Review found 3 problems, all fixed."),
    (rows(("reviewer", 2, "fixed"), ("reviewer", 1, "open")), [REVIEWED], " Review found 3 problems, 2 fixed."),
    (rows(("adversary", 1, "open")), [REVIEWED, ATTACKED], " The adversary found 1 problem, not fixed."),
    (rows(("reviewer", 2, "fixed"), ("adversary", 1, "fixed")), [REVIEWED, ATTACKED],
     " Review found 2 problems, both fixed. The adversary found 1 problem, fixed."),
    (rows(("supervisor", 2, "fixed")), [REVIEWED], " Review found nothing to fix."),
])
def test_what_the_checks_found(early: dict, roles: list, said: str) -> None:
    run = ended(early=early, perf={"checked": True, "awake": True, "roles": roles})
    assert summary(run)[0] == f"bello  done in 47 min.{said}"


def test_a_claim_the_checker_rejected_is_not_a_problem() -> None:
    early = {"rows": [{"by": "adversary", "kind": "false", "n": 1, "outcome": "rejected"}]}
    assert ended(early=early, perf={"checked": True, "roles": [ATTACKED]}).found == ("The adversary found nothing to fix.",)


@pytest.mark.parametrize("potential", [[], [{**DISTILLER, "shown": False}]])
def test_no_saver_worth_naming(potential: list) -> None:
    lines = summary(ended(potential=potential))
    assert not any("more" in text for text in lines)
    assert lines[-2:] == ["", "See the whole run: bello ui"] and lines[-3].startswith("this run")


def test_only_the_best_saver_is_named() -> None:
    other = {"id": "other", "label": "Other saver", "pct": 0.04, "shown": True, "how": "bello --other"}
    run = ended(potential=[{**other, "pct": 0.12}, DISTILLER])
    assert run.saver == Saver("other saver", 12, "", "bello --other")
    assert summary(run)[-3:] == ["Save about 12% more: the other saver was off. Turn it on: bello --other", "", "See the whole run: bello ui"]
    assert ended("failed", potential=[DISTILLER]).saver is None and running(potential=[DISTILLER]).saver is None


def test_a_saving_under_one_percent_is_left_out() -> None:
    saved = {**view()["saved"], "pct": 0.0099}
    assert summary(ended(saved=saved, potential=[])) == ["bello  done in 47 min. Review found 2 problems, both fixed.", "", "See the whole run: bello ui"]
    assert line(ended(saved=saved)) == "bello done in 47 min"
    assert line(running(saved=saved)) == "bello  code ✓  review ✓  fixes ●  34 min"


def test_colours_of_the_summary() -> None:
    lines = summary(ended(), colour=True)
    assert lines[2] == "\x1b[1;32msaved 33%\x1b[0m"
    assert lines[3] == f"all on Opus 5.5  \x1b[2m{'█' * 24}\x1b[0m  $8.80"
    assert lines[4] == f"this run         \x1b[32m{'█' * 16}\x1b[0m          $5.90  (API prices)"
    assert "\x1b" not in "".join(lines[:2] + lines[5:])


def test_bars_shrink_and_then_go_in_a_narrow_terminal() -> None:
    assert summary(ended(), width=48)[3:5] == ["all on Opus 5.5  ██████████  $8.80", "this run         ███████     $5.90  (API prices)"]
    assert summary(ended(), width=40)[3:5] == ["all on Opus 5.5  $8.80", "this run         $5.90  (API prices)"]


# ---- what the cards draw


def steps(run: RunNumbers) -> list[tuple[str, str]]:
    return [(step.name, step.amount) for step in run.steps]


def costing(spent: float, *, baseline: float = 0.0, **changes) -> RunNumbers:
    """A finished run that cost *spent* cents instead of *baseline*, and names a saver of 9 %."""

    saved = {**view()["saved"], "baseline": baseline * 1000, "pct": 1 - spent / baseline if baseline else 0.0}
    return ended(saved=saved, spent={"weighted": spent * 1000}, **changes)


def test_the_line_has_a_stretch_for_every_stage_that_was_there() -> None:
    assert running().stretches == (Stretch("code", 0.0), Stretch("review", 1500.0), Stretch("fixes", 1700.0))
    assert [stretch.name for stretch in ended().stretches] == ["code", "review", "fixes", "review 2"]
    assert ended("failed").stretches == ended().stretches and running(stages=[]).stretches == ()
    rounds = [{"name": f"Review {number}", "t": float(number)} for number in range(2, 90)]
    assert len(running(stages=rounds).stretches) == MOST_STRETCHES and running(stages=rounds).stretches[-1] == Stretch("review 89", 89.0)


def test_the_steps_are_the_prices_at_their_true_proportions() -> None:
    assert ended().steps == (Step("without Bello", "$8.80", "API prices", 1.0), Step("this run", "$5.90", "API prices", 590 / 880),
                             Step("next run", "$5.37", "API prices", 590 / 880 * 0.91))
    assert steps(ended(potential=[])) == [("without Bello", "$8.80"), ("this run", "$5.90")]
    assert running().steps == ended("failed").steps == ended("stopped").steps == ()


def test_without_a_saving_the_run_itself_is_the_highest_step() -> None:
    assert costing(35).steps == (Step("this run", "$0.35", "API prices", 1.0), Step("next run", "$0.32", "API prices", 0.91))
    assert steps(costing(35, potential=[])) == [("this run", "$0.35")]
    assert ended(recorded=False).steps == costing(0).steps == ()


def test_steps_without_prices_count_tokens() -> None:
    assert [(step.amount, step.unit) for step in ended(unit=None).steps] == [("880K", "tokens"), ("590K", "tokens"), ("537K", "tokens")]


@pytest.mark.parametrize(("spent", "baseline", "amounts"), [
    (35, 52, ["$0.52", "$0.35", "$0.32"]),
    (34.8, 35.2, ["$0.352", "$0.348", "$0.317"]),      # cents alone would say the same twice
    (0.4, 90, ["$0.900", "$0.0040", "$0.0036"]),       # a saving that is shown as 100 %
    (0.35, 0.52, ["$0.0052", "$0.0035", "$0.0032"]),
    (9.9, 12, ["$0.120", "$0.099", "$0.090"]),
    (123456, 1234567, ["$12,346", "$1,235", "$1,123"]),
    (9940, 10050, ["$101", "$99.40", "$90.45"]),
])
def test_prices_side_by_side_have_cents_or_as_many_digits_as_tell_them_apart(spent: float, baseline: float, amounts: list[str]) -> None:
    assert [amount for _, amount in steps(costing(spent, baseline=baseline))] == amounts


@pytest.mark.parametrize(("stages", "early", "doing"), [
    ([], rows(), "writing the code"),
    (["Coding"], rows(), "writing the code"),
    (["Coding", "Review"], rows(), "reviewing the work"),
    (["Coding", "Review", "Fixes"], rows(("reviewer", 2, "fixing")), "fixing the 2 problems the review found"),
    (["Coding", "Review", "Fixes"], rows(("reviewer", 1, "fixing"), ("supervisor", 1, "fixing")), "fixing the problem the review found"),
    (["Coding", "Review", "Fixes"], rows(), "fixing what the review found"),
    (["Coding", "Review", "Adversary"], rows(("reviewer", 2, "fixed")), "trying to break the code"),
    (["Coding", "Review", "Adversary", "Fixes"], rows(("reviewer", 2, "fixed"), ("adversary", 1, "fixing")), "fixing the problem the adversary found"),
])
def test_what_is_going_on_now(stages: list[str], early: dict, doing: str) -> None:
    assert running(stages=[{"name": name, "t": 0.0} for name in stages], early=early).doing == doing


def test_a_paused_run_says_so_and_an_ended_one_does_nothing() -> None:
    assert RunNumbers.from_view(view(ended=False), state="running", paused=True).doing == "paused"
    assert ended().doing == ended("failed").doing == ""


# ---- the line


def test_live_line() -> None:
    assert line(running()) == "bello  code ✓  review ✓  fixes ●  34 min  saved 33%"
    assert line(running(), colour=True) == ("bello  \x1b[2mcode ✓\x1b[0m  \x1b[2mreview ✓\x1b[0m  fixes ●  34 min  \x1b[32msaved 33%\x1b[0m")
    assert line(running(), ascii_only=True) == "bello  code ok  review ok  fixes ...  34 min  saved 33%"
    assert line(ended()) == "bello done in 47 min, saved 33%"


def test_a_stage_entered_again_shows_its_number_in_the_order_of_the_map() -> None:
    names = ["Coding", "Review", "Fixes", "Review 2", "Adversary", "Fixes 2", "Review 3"]
    run = running(stages=[{"name": name, "t": float(index)} for index, name in enumerate(names)], now=69 * 60.0)
    assert line(run) == "bello  code ✓  review 3 ●  adversary ✓  fixes 2 ✓  1 h 09 min  saved 33%"


def test_no_saving_before_the_map_shows_one() -> None:
    before = {"checked": False, "awake": False, "roles": []}
    assert line(running(perf=before)) == "bello  code ✓  review ✓  fixes ●  34 min"
    assert line(running(perf={**before, "awake": True})).endswith("saved 33%")


def test_the_line_is_never_wider_than_the_terminal() -> None:
    run = running()
    for width in range(0, 80):
        plain = line(run, width=width)
        assert len(plain) <= width
        assert re.sub(r"\x1b\[[0-9;]*m", "", line(run, width=width, colour=True)) == plain
        assert len(line(ended(), width=width)) <= width
    assert line(run, width=40) == "bello  fixes ●  34 min  saved 33%"
    assert line(run, width=20) == "fixes ●  34 min"


@pytest.mark.parametrize(("seconds", "text"), [(0, "under 1 min"), (59.9, "under 1 min"), (60, "1 min"), (34 * 60 + 59, "34 min"),
                                               (3600, "1 h 00 min"), (69 * 60, "1 h 09 min"), (26 * 3600, "26 h 00 min")])
def test_duration(seconds: float, text: str) -> None:
    assert duration(seconds) == text


def test_a_run_of_seconds_reads_as_a_sentence() -> None:
    assert line(ended("stopped", now=17.0)) == "bello stopped after less than a minute"
    assert summary(ended("stopped", now=17.0))[0] == "bello  stopped after less than a minute."


@pytest.mark.parametrize(("run", "words"), [
    (running, ("Bello is working", "for 34 min", "Fixing the 2 problems the review found.")),
    (lambda: running(now=5.0, stages=[{"name": "Coding", "t": 0.0}]), ("Bello is working", "for under 1 min", "Writing the code.")),
    (lambda: RunNumbers.from_view(view(ended=False), state="running", paused=True), ("Bello is paused", "after 47 min", "")),
    (ended, ("Bello is done", "in 47 min", "Review found 2 problems, both fixed.")),
    (lambda: ended(now=5.0), ("Bello is done", "in less than a minute", "Review found 2 problems, both fixed.")),
    (lambda: ended("failed", reason="Stuck: the restart limit was reached"), ("Bello failed", "after 47 min", "Stuck: the restart limit was reached.")),
    (lambda: ended("stopped"), ("Bello stopped", "after 47 min", "")),
])
def test_the_cards_words_for_how_a_run_is_going(run, words: tuple[str, str, str]) -> None:
    head, time, sentence = words
    assert said(run()) == words
    assert run().as_json()["said"] == f"{head} {time}. {sentence}".rstrip()


# ---- the file


def put(project: Path, data) -> Path:
    (project / ".supervisor").mkdir(exist_ok=True)
    path = project / ".supervisor" / "run_line.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def test_the_file_gives_back_the_same_numbers_and_ready_texts(tmp_path: Path) -> None:
    for run in (ended(), running(), ended("failed", reason="Stuck"), ended("stopped", reason="Stopped by you (/quit)")):
        data = run.as_json()
        put(tmp_path, data)
        assert read(tmp_path) == run
        assert (data["line"], data["time"]) == (line(run), duration(run.seconds))
        assert data["summary"] == ([] if run.state == "running" else summary(run))


def test_a_broken_or_foreign_file_reads_as_no_run(tmp_path: Path) -> None:
    assert read(tmp_path) is None
    for content in ("", "{", "[]", {"version": 2}, {**running().as_json(), "seconds": "soon"}, {**running().as_json(), "stages": 3},
                    {**running().as_json(), "stretches": None}, {**ended().as_json(), "steps": [{}]}, {**ended().as_json(), "saver": "x"},
                    {**ended().as_json(), "saver": {**ended().as_json()["saver"], "percent": 9.5}}):
        put(tmp_path, content)
        assert read(tmp_path) is None


def test_a_run_of_an_earlier_bello_has_no_line_and_no_steps(tmp_path: Path) -> None:
    put(tmp_path, {key: value for key, value in ended().as_json().items() if key not in {"stretches", "steps"}})
    run = read(tmp_path)
    assert run.stretches == run.steps == () and summary(run) == summary(ended())


def test_the_file_cannot_drive_the_terminal(tmp_path: Path) -> None:
    data = ended("failed").as_json()
    evil = "\x1b[2J\x1b]0;title\x07bad\nnews‮"
    put(tmp_path, {**data, "reason": evil, "doing": evil, "found": [evil], "stretches": [{"name": evil, "since": 1e300}] * 90,
                   "steps": [{"name": evil, "amount": evil, "unit": evil, "share": 7}] * 9,
                   "saver": {"name": evil, "percent": 9, "note": evil, "command": evil}})
    run = read(tmp_path)
    parts = [*run.stretches, *run.steps, run.saver]
    assert "".join([*summary(run), run.doing, *(str(value) for part in parts for value in vars(part).values())]).isprintable()
    assert (len(run.stretches), run.stretches[0].since, len(run.steps), run.steps[0].share) == (MOST_STRETCHES, run.seconds, 3, 1.0)


# ---- the process beside the run


def writer(project: Path, begun: float = 0.0) -> Writer:
    return Writer(project, begun)


def test_the_writer_shows_the_maps_numbers(tmp_path: Path) -> None:
    activity_story.write_run(tmp_path)
    run = writer(tmp_path)
    run.look()
    numbers, stats = read(tmp_path), json.loads(run.engine.stats_view())
    assert numbers.state == "done" and numbers.seconds == stats["now"]
    assert numbers.saving.percent == round(stats["saved"]["pct"] * 100)
    assert [stage.name for stage in numbers.stages] == ["code", "review 2", "adversary", "fixes"]
    assert [stretch.since for stretch in numbers.stretches] == [stage["t"] for stage in stats["stages"]]
    assert [step.name for step in numbers.steps][:2] == ["without Bello", "this run"]
    assert numbers.updated == pytest.approx(time.time(), abs=60)
    assert [path.name for path in (tmp_path / ".supervisor").glob(".run_line*")] == []


def test_the_writer_waits_for_its_own_run(tmp_path: Path) -> None:
    activity_story.write_run(tmp_path)  # of an earlier bello
    run = writer(tmp_path, begun=4e9)
    run.look()
    assert not run.finish(0)
    assert read(tmp_path) is None


def test_a_run_before_it_that_never_began_does_not_count(tmp_path: Path) -> None:
    def begin(run_id: str, ts: float) -> None:
        (tmp_path / ".supervisor").mkdir(exist_ok=True)
        with (tmp_path / ".supervisor" / "activity.new").open("w") as stream:
            for row in ({"kind": "run.meta", "schema": 1, "run_id": run_id, "mode": "fresh", "generation": 0, "first_seq": 0, "pid": os.getpid()},
                        {"kind": "bind", "role": "coder", "thread": run_id, "generation": 0}):
                stream.write(json.dumps({"v": 1, "ts": ts, **row}) + "\n")
        os.replace(tmp_path / ".supervisor" / "activity.new", tmp_path / ".supervisor" / "activity.jsonl")

    now = time.time()
    begin("earlier", now - 600)
    run = writer(tmp_path, begun=now - 60)
    run.look()
    assert read(tmp_path) is None
    begin("ours", now - 30)
    run.look()
    assert read(tmp_path).seconds == pytest.approx(30, abs=10)


def test_the_file_is_written_at_a_new_stage_and_at_most_every_ten_seconds(tmp_path: Path, monkeypatch) -> None:
    run, shown, clock, written = writer(tmp_path), [running()], [100.0], []
    monkeypatch.setattr(run, "numbers", lambda: shown[0])
    monkeypatch.setattr(run, "write", lambda numbers: written.append(clock[0]) or True)
    monkeypatch.setattr(run_line_writer.time, "monotonic", lambda: clock[0])
    for clock[0] in range(100, 112):
        run.look()
    assert written == [100, 110]
    clock[0], shown[0] = 113, running(stages=[{"name": "Coding", "t": 0.0}])
    run.look()
    assert written == [100, 110, 113]


@pytest.mark.parametrize(("code", "state"), [(130, "stopped"), (143, "stopped"), (None, "stopped"), (1, "failed")])
def test_a_run_without_a_recorded_end(tmp_path: Path, monkeypatch, code: int | None, state: str) -> None:
    activity_story.write_run(tmp_path)
    run = writer(tmp_path)
    run.numbers()
    run.engine.builder.run.update(status="running", ended=None, started=time.time() - 300)
    monkeypatch.setattr(run.engine, "step", lambda: False)
    assert run.finish(code)
    numbers = read(tmp_path)
    assert (numbers.state, duration(numbers.seconds)) == (state, "5 min")


def test_a_linked_state_folder_is_never_written(tmp_path: Path) -> None:
    project, elsewhere = tmp_path / "project", tmp_path / "elsewhere"
    project.mkdir()
    elsewhere.mkdir()
    try:
        (project / ".supervisor").symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("no links here")
    assert not writer(project).write(running())
    assert list(elsewhere.iterdir()) == []


def test_the_process_ends_with_the_run(tmp_path: Path) -> None:
    process = start_with_run(tmp_path)
    assert process is not None
    activity_story.write_run(tmp_path)
    assert end_with_run(process, 0) is False  # the recorded run is older than this bello
    assert process.returncode == run_line_writer.NOTHING_WRITTEN


def test_the_process_writes_the_end_of_a_run_whose_bello_is_gone(tmp_path: Path) -> None:
    activity_story.write_run(tmp_path)
    process = subprocess.Popen([sys.executable, "-P", "-m", "supervisor.run_line_writer", str(tmp_path), "0"],
                               stdin=subprocess.PIPE, env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2])})
    process.stdin.close()
    assert process.wait(timeout=30) == 0
    assert read(tmp_path).state == "done"


def test_a_writer_that_cannot_start_or_hangs_never_stops_the_run(tmp_path: Path, monkeypatch) -> None:
    assert end_with_run(None, 0) is False
    monkeypatch.setattr(run_line_writer, "FINISH_SECONDS", 0.1)
    hanging = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.PIPE)
    assert end_with_run(hanging, 0) is False
    assert hanging.poll() is not None

    def refuse(*_args, **_kwargs):
        raise OSError("no more processes")

    monkeypatch.setattr(run_line_writer.subprocess, "Popen", refuse)
    assert start_with_run(tmp_path) is None
