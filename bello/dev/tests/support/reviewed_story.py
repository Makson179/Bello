"""Write a short run with every check in it, the way a finished run most often goes, for the map's tree view.

The scenario is invented: a coder builds a recipe scaler with tests and says it is ready; the completion review accepts,
the adversary claims three defects, the findings checker keeps two of them, the coder fixes both, and a second review
accepts. Every line is written by Bello's own writers (``real_run.RealRun``) with a fixed clock, the usage of every
model request too, so the page can say what the run saved; the describer's titles (``narration.jsonl``) come a few
seconds after their steps, as they do beside a real run.

    python -m tests.support.reviewed_story OUT_DIR
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from tests.support import narration as NS
from tests.support.real_run import CODER, REVIEW_MODEL, T0, WORK, RealRun

TASK = """# Build a recipe scaler with tests

Write a small Python package that scales recipes to another number of servings: units with their
short forms, fractions rounded to quarters, a command line. Tests must pass.
"""
REPORT = """## Findings requiring correction

1. Scaling to 0 servings divides by zero in `scaler/scale.py`.
2. A unit written in capitals ("TBSP") is not recognised.

## Observations requiring investigation

- A recipe file with Windows line endings keeps them in the printed list.
"""
REASON = "3 claims checked; 2 kept, 1 rejected: the task itself says that fractions are rounded to quarters."
FAILS, PASSES, MORE = ("Ran 18 tests in 0.21s\n\nFAILED (failures=3)", "Ran 18 tests in 0.19s\n\nOK", "Ran 21 tests in 0.22s\n\nOK")
SUITE = "python3 -m unittest"
# what the describer calls the steps: the title of the row (the n-th of that name), its words, when they came
TITLES = (
    ("Declare ready", "Coder declares the work ready", 61),
    ("Completion review: accept", "Review accepts: all 18 tests pass", 88),
    ("Adversary: report ready", "Adversary claims three defects, including zero servings", 116),
    ("Findings checked: 2 findings kept", "Findings checker keeps 2 of 3 claims", 125),
    ("Declare ready again", "Coder declares the work ready again", 146),
    ("Completion review: accept, attempt 2", "Review accepts: earlier findings fixed, 21 tests pass", 166),
    ("Done: accepted by completion review", "Run ends: accepted, no sent-back reviews", 170),
)


def _reads(run: RealRun, at: float, paths: tuple[str, ...], *, thread: str | None = None, every: float = 1.3) -> None:
    for number, path in enumerate(paths):
        run.at(at + number * every).item({"type": "fileRead", "tool": "read", "paths": [f"{WORK}/{path}"]}, thread=thread, took=0.3)


def _writes(run: RealRun, at: float, paths: tuple[str, ...], *, every: float = 2.0) -> None:
    for number, path in enumerate(paths):
        run.at(at + number * every).write(path)


def _review(run: RealRun, *, start: float, end: float, attempt: int, files: tuple[str, ...], output: str, reason: str) -> int:
    """A completion review whose reviewer reads the files, reruns the tests and accepts."""

    run.at(start)
    run.wakes += 10
    wake = run.seq + run.wakes
    thread = f"c0c0{wake:04d}-0000-4000-8000-000000000002"
    summary = "Coder provided exact readiness marker; running configured final reviews."
    run.activity.review("started", "completion", wake=wake, seq=run.seq, model=REVIEW_MODEL, attempt=attempt, summary=summary)
    run.activity.bind("completion_review", thread)
    run.thread(thread, model=REVIEW_MODEL, effort="low", role="completion_review")
    _reads(run, start + 2, files, thread=thread, every=(end - start - 7) / len(files))
    run.at(end - 3).command(SUITE, output=output, thread=thread, took=1.2)
    run.at(end).turn_ends(2400, thread=thread)
    run.wake("completion_review", thread, {"decision": "accept", "reason": reason},
             {"current_summary": summary, "completion_attempt_count": attempt - 1}, wake=wake)
    run.activity.review("finished", "completion", wake=wake, seq=run.seq, model=REVIEW_MODEL, attempt=attempt, summary=summary,
                        decision="accept", reason=reason, status="decision", latency_ms=int((end - start) * 1000))
    run.log({"type": "completion_review_anchor", "decision": "accept", "wake_sequence": wake, "reason": reason, "packet_mode": "full",
             "changed_files": ["scaler/units.py", "scaler/scale.py"], "validation_ids": ["validation-1"]})
    return wake


def write_run(project: Path, *, described: bool = True) -> Path:
    run = RealRun(project, task=TASK)
    run.tokens = 6400
    run.at(1.5).note("turn/started", {"threadId": CODER, "turn": {"id": run.turn, "status": "inProgress"}}, thread=CODER, turn=run.turn)
    # the coder builds the package; its first test run fails, the next one passes
    _reads(run, 3, ("TASK.md", "README.md", "pyproject.toml"))
    _writes(run, 8, ("scaler/units.py", "scaler/recipe.py", "scaler/scale.py", "scaler/cli.py", "tests/test_units.py", "tests/test_scale.py"))
    run.at(21).command(SUITE, output=FAILS, exit_code=1, took=1.2)
    _writes(run, 29, ("scaler/units.py", "scaler/scale.py", "scaler/recipe.py", "tests/test_scale.py", "README.md"), every=2.6)
    run.at(44).command(SUITE, output=PASSES, took=1.1)
    run.at(57).ready("The scaler is built and all 18 tests pass. BELLO_READY_FOR_REVIEW")
    run.turn_ends(14800)
    wake = _review(run, start=58, end=84, attempt=1, output=PASSES, reason="Every rule of the task is covered; all 18 tests pass on a fresh run.",
                   files=("TASK.md", "scaler/units.py", "scaler/scale.py", "scaler/cli.py", "scaler/recipe.py", "tests/test_units.py", "tests/test_scale.py", "README.md"))
    # the adversary claims three defects, the findings checker keeps two of them
    adversary = run.at(85).adversary_report(wake=wake, findings=True, steps=9)
    run.turn_ends(8300, thread=adversary)
    checker = run.at(113).checker_starts(wake=wake)
    run.at(121).turn_ends(1900, thread=checker, turn="turn-check")
    run.checker_decides(wake=wake, forward=True, reason=REASON, report=REPORT)
    # the coder fixes both and says so
    run.turn = "turn-coder-2"
    run.note("turn/started", {"threadId": CODER, "turn": {"id": run.turn, "status": "inProgress"}}, thread=CODER, turn=run.turn)
    _reads(run, 123, ("scaler/scale.py", "scaler/units.py", "tests/test_scale.py", "tests/test_units.py"))
    _writes(run, 129, ("scaler/scale.py", "scaler/units.py", "tests/test_scale.py", "tests/test_units.py"))
    run.at(138).command(SUITE, output=MORE, took=1.2)
    run.at(142).ready("Both findings are fixed, with three new tests; 21 tests pass. BELLO_READY_FOR_REVIEW")
    run.turn_ends(6100)
    _review(run, start=143, end=162, attempt=2, output=MORE, reason="Both findings are fixed and covered by new tests; 21 tests pass.",
            files=("TASK.md", "scaler/scale.py", "scaler/units.py", "tests/test_scale.py", "tests/test_units.py"))
    run.at(164).patch_applied("scaler/units.py", "scaler/scale.py", "scaler/recipe.py", "scaler/cli.py", "tests/test_units.py", "tests/test_scale.py", "README.md")
    run.at(165).finish("complete", "accepted by completion_review: both findings fixed", accepted=True, files=["scaler/units.py", "scaler/scale.py"])
    if described:
        _describe(project)
    return project


def _describe(project: Path) -> None:
    keys = NS.keys(project)
    first = json.loads((project / ".supervisor" / "activity.jsonl").read_text(encoding="utf-8").splitlines()[0])["run_id"]
    NS.write(project, NS.record(run=first, task="Build a recipe scaler with tests", ts=T0 + 6))
    for row, title, at in TITLES:
        found = next((entry for name, entry in keys.items() if name == row or name.startswith(row)), None)
        assert found is not None, f"no row titled {row!r} among {list(keys)}"
        NS.write(project, NS.record(run=first, ts=T0 + at, steps=[{"key": found["key"], "title": title, "summary": ""}]))


if __name__ == "__main__":
    print(write_run(Path(sys.argv[1])))
