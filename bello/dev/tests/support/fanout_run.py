"""Write a deterministic run folder in which the coder fans out to ten subagents.

The scenario is invented: the coder ports ten small text utilities, one
subagent per function, at most five working at the same time. Whenever a
subagent delivers its result the coder spawns the next one, which takes the
lane the finished subagent left, so the map never goes past lane 6 (0 is
supervision, 1 the coder, 2 to 6 the subagents). Subagent 7 answers with a long
Markdown result (heading, emphasis, lists, a table, code, a link and HTML that
must stay text) for the page tests. Completion review accepts, the adversary finds
nothing and the patch is applied. Every line is written by the real writers
(``ActivityLog`` and ``StateStore``, through the activity story's writer) with
a fixed clock, in time order, so the map built from it is stable enough for
golden tests.

    python -m tests.support.fanout_run OUT_DIR
"""
from __future__ import annotations

import sys
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from supervisor.activity import ActivityLog
from supervisor.schemas import AppEventSource, BelloConfig
from supervisor.state import ACTIVITY, StateStore
from tests.support import activity_story

START = 1794475800.0  # 2026-11-12T09:30:00Z
RUN_ID = "c5d6f003-fefb-44d2-96e2-4f884e21c25b"
CODER = "99fe4f38-964e-4171-ae57-62baf4fc9d6e"
COMPLETION = "0ab94aee-676f-478b-9177-8546c16ac178"
ADVERSARY = "05245481-de7b-4bb9-b25b-5884b18e116b"
NORMALIZER = "52dc44cd-f7f1-4bb7-a48a-58260a19ee94"
CODER_MODEL = "openai-codex/gpt-5.6"
SUB_MODEL = "openai-codex/gpt-5.6-mini"
RUNTIME_MODEL = "openai-codex/gpt-5.6-mini"
REVIEW_MODEL = "claude-code/claude-sonnet-5-5"
TASK = """# Port ten text utilities

Implement the ten functions in `textutil/` so the unit tests in `tests/` pass: slugify, title_case,
collapse_spaces, wrap_lines, strip_accents, truncate_words, escape_html, snake_case, count_words and
center_pad. One subagent per function, at most five at a time.
"""
WORK = "/tmp/bello-coder-textutil/workspace"
PLAN = ("Ten independent functions with one test file each. I'll give each to a subagent, five at a time, "
        "and start the next one whenever a result comes back.")
READY = "All ten functions are in textutil/ and the whole suite passes: 40 of 40 tests.\n\nBELLO_READY_FOR_REVIEW"
READY_SUMMARY = "Coder provided exact readiness marker; running configured final reviews."
ACCEPT_REASON = ("Each module matches its test file, a fresh run of the whole suite passes 40 of 40, "
                 "and escape_html replaces & before the other characters.")
NO_FINDINGS = "The adversary tried 2,000 random inputs on all ten functions and reported no findings or observations."
WAKE = 41  # the completion review's wake; the adversary runs on it
# Subagent 7's answer, about 1,600 characters on many lines. ActivityLog keeps only a 600-character preview of a
# message or a result (and its full length), so everything the page tests check comes first: the heading, the HTML
# sentence, the table, the lists, the code block and the link. The preview is cut in the plain paragraph after them.
SUB7_RESULT = """## Result

`escape_html` is done: **6 of 6 tests pass** and *no other module* changed.

The page now escapes <script>window.__fanoutXss = 1</script> and <img src=x onerror="window.__fanoutXss = 2"> as text.

| Input | Output |
|---|---|
| `&` | `&amp;` |
| `<` | `&lt;` |
| `"` | `&quot;` |

- `&` is replaced first
  - so `&lt;` never turns into `&amp;lt;`
- `'` becomes `&#x27;` only with `quote=True`

1. Read tests/test_escape_html.py
2. Wrote textutil/escape_html.py
3. Ran the tests

```html
<p>Fish &amp; chips</p>
```

More in the [escaping notes](https://example.invalid/docs). Everything below is detail for the review: the edge cases \
I checked, the whole test output and what I left alone on purpose.

### Edge cases

- Text without special characters comes back unchanged, so the common case builds no new string.
- Non-ASCII text passes through as it is; only `&`, `<`, `>`, `"` and `'` are replaced.
- `None` raises `TypeError`, the same as `html.escape`, and a test pins the message.
- Escaping twice is not idempotent on purpose: `&amp;` becomes `&amp;amp;`.
- An empty string comes back empty.

### Test output

```
......
----------------------------------------------------------------------
Ran 6 tests in 0.006s

OK
```

### Left alone

I did not touch `textutil/__init__.py`, because the coder owns the package exports, and I did not add an \
`unescape_html`, because no test asks for one. If the page ever needs attribute values in single quotes, \
`quote=True` already covers them; without it a single quote stays as it is, which the tests check too.
"""
# The first line of each subagent's task (its subtitle on the map) and the result it reports.
JOBS = {
    "slugify": ("slugify(text): lowercase words joined by dashes",
                "slugify passes 5 of 5 tests; accents fold to ASCII and punctuation never doubles a dash."),
    "title_case": ("title_case(text): capitalize all but small words",
                   "title_case passes 4 of 4 tests; small words stay lowercase except at the start."),
    "collapse_spaces": ("collapse_spaces(text): one space per whitespace run",
                        "collapse_spaces passes 3 of 3 tests, tabs and newlines included."),
    "wrap_lines": ("wrap_lines(text, width): greedy word wrap, no hyphens",
                   "wrap_lines passes 5 of 5 tests; a word longer than the width gets a line of its own."),
    "strip_accents": ("strip_accents(text): drop combining marks after NFKD",
                      "strip_accents passes 4 of 4 tests: NFKD first, then every combining mark goes."),
    "truncate_words": ("truncate_words(text, n): n words, then an ellipsis",
                       "truncate_words passes 4 of 4 tests; text that already fits gets no ellipsis."),
    "escape_html": ("escape_html(text, quote=True): escape &, <, >, quotes", SUB7_RESULT),
    "snake_case": ("snake_case(name): turn CamelCase into snake_case",
                   "snake_case passes 4 of 4 tests, including runs of capitals such as HTTPServer."),
    "count_words": ("count_words(text): words separated by whitespace",
                    "count_words passes 3 of 3 tests; empty and blank strings count as 0."),
    "center_pad": ("center_pad(text, width, fill): center within width",
                   "center_pad passes 2 of 2 tests; when the padding is odd the extra fill goes right."),
}
# Subagent n, by start order: its thread, its function, how many tests that function has, and when (seconds after
# START) it is spawned, reads its test file, writes its module, runs its tests and says its result. Its turn ends a
# second after the result, and the coder has the result a second later. The coder spawns 6 to 10 three seconds
# after a result comes in, so at most five work at once and each new one takes the lane that just became free.
SUBS = [
    ("c2d356e5-853b-42dc-9f33-17cdb366e420", "slugify", 5, 12, 17, 41, 67, 78),            # lane 2, result 01:20
    ("4a702b0f-03a6-46ca-8707-66a8632d4a38", "title_case", 4, 13, 18, 59, 98, 109),        # lane 3, result 01:51
    ("bf4a90b9-140b-40a8-8732-d6c1b99307ba", "collapse_spaces", 3, 14, 19, 33, 50, 58),    # lane 4, result 01:00 (first)
    ("777dc419-841a-4996-80b2-49edc6cab283", "wrap_lines", 5, 15, 20, 74, 113, 124),       # lane 5, result 02:06
    ("7a47cbc3-106b-40fa-bbb3-ad856a8f18c9", "strip_accents", 4, 16, 21, 49, 84, 92),      # lane 6, result 01:34
    ("05e9d0d0-6e83-46a1-80ab-08bb6586859e", "truncate_words", 4, 63, 68, 95, 128, 139),   # after 3: lane 4
    ("b4c777ea-b966-49a0-9b17-b0991749feec", "escape_html", 6, 83, 88, 122, 160, 181),     # after 1: lane 2
    ("0591bd2b-0b86-4672-bb4d-29e82f9a205d", "snake_case", 4, 97, 102, 131, 152, 163),     # after 5: lane 6
    ("d8cba534-4c3e-4560-8b52-6a9e2f59e516", "count_words", 3, 114, 119, 146, 178, 196),   # after 2: lane 3
    ("2f3ebd8d-3f09-40c4-a7da-227e901c1b1b", "center_pad", 2, 129, 134, 154, 170, 187),    # after 4: lane 5
]
MODULES = [f"textutil/{name}.py" for _, name, *_ in SUBS]
Schedule = Callable[[float, Callable[[], Any]], None]


class Writer(activity_story.Writer):
    """The activity story's writer with this run's task, configuration, ids and clock."""

    def __init__(self, project: Path) -> None:  # replaces the story's set-up, which is deliberately not called
        self.project = project
        project.mkdir(parents=True, exist_ok=True)
        (project / "TASK.md").write_text(TASK, encoding="utf-8")
        self.store = StateStore(project)
        config = BelloConfig(
            project_root=str(project), task="TASK.md", task_path="TASK.md",
            coder_mod=CODER_MODEL, runtime_mod=RUNTIME_MODEL, completion_mod=REVIEW_MODEL, adversary_mod=CODER_MODEL,
            coder_model=CODER_MODEL, runtime_model=RUNTIME_MODEL, completion_model=REVIEW_MODEL, adversary_model=CODER_MODEL,
            coder_intelligence="high", runtime_intelligence="high", completion_intelligence="high",
            adversary_intelligence="high", cheap_runtime=False, adversary=True, max_adversary_runs=1,
            no_need_for_context={"enabled": True, "threshold_tokens": 36000, "retain_tokens": 9000},
            coder_thread_id=CODER, status="running",
        )
        self.store.initialize_bello(config, mode="fresh")
        self.clock = activity_story._Clock()
        self.at(0)
        self.activity = ActivityLog(self.store.path(ACTIVITY), enabled=True, clock=self.clock)
        self.seq = 0
        self.activity.arm(run_id=RUN_ID, mode="fresh", generation=0, first_seq=0)

    def at(self, seconds: float) -> None:
        self.clock.now = START + seconds

    # ``item`` in two halves: subagents work side by side, so one item's start and end have other steps between them.
    def started(self, thread: str, turn: str, item_id: str, item: dict[str, Any]) -> None:
        self.note("item/started", {"threadId": thread, "turnId": turn, "item": {**item, "id": item_id, "status": "inProgress",
                                                                              "aggregatedOutput": None}},
                  thread=thread, turn=turn, item=item_id)

    def completed(self, thread: str, turn: str, item_id: str, item: dict[str, Any], ms: int) -> None:
        self.note("item/completed", {"threadId": thread, "turnId": turn,
                                     "item": {"status": "completed", "durationMs": ms, **item, "id": item_id}},
                  thread=thread, turn=turn, item=item_id)


def _command(command: str, output: str | None = None, **extra: Any) -> dict[str, Any]:
    item = {"type": "commandExecution", "command": command, "cwd": WORK, **extra}
    if output is not None:
        item["aggregatedOutput"] = output
    return item


def _files(*paths: str, kind: str = "update") -> dict[str, Any]:
    return {"type": "fileChange", "changes": [{"path": f"{WORK}/{path}", "kind": {"type": kind}} for path in paths]}


def _unittest(tests: int, seconds: float) -> str:
    return f"{'.' * tests}\n{'-' * 70}\nRan {tests} tests in {seconds:.3f}s\n\nOK\n"


def _test_head(name: str) -> str:
    title = "".join(part.title() for part in name.split("_"))
    return f"import unittest\n\nfrom textutil.{name} import {name}\n\n\nclass {title}Test(unittest.TestCase):\n"


def _subagent(w: Writer, at: Schedule, parent_turn: str, n: int, thread: str, name: str, tests: int,
              spawned: float, read: float, wrote: float, tested: float, said: float, *, turn_end: float = 1) -> None:
    """Schedule one subagent's steps; ``at`` puts the steps of all subagents in time order."""

    a, turn = w.activity, f"turn-sub-{n}"
    does, result = JOBS[name]
    task = (f"Implement {does}.\nRead tests/test_{name}.py first, write only textutil/{name}.py, then run "
            f"`python3 -m unittest tests.test_{name}` and report the result in your last message.")

    def spawn() -> None:
        w.thread(thread, model=SUB_MODEL, effort="medium", role="coder", parent=CODER)
        a.client_event("spawn", {"parent": CODER, "child": thread, "turn": parent_turn, "model": SUB_MODEL,
                                 "effort": "medium", "message": task})

    at(spawned, spawn)
    at(spawned + 1, partial(w.note, "turn/started", {"threadId": thread, "turnId": turn, "turn": {"id": turn}},
                            thread=thread, turn=turn))
    run = f"/bin/zsh -lc 'python3 -m unittest tests.test_{name}'"
    for step, item, start, end in (
            ("read", _command(f"/bin/zsh -lc 'cat tests/test_{name}.py'", _test_head(name), exitCode=0), read, read + 1),
            ("write", _files(f"textutil/{name}.py"), wrote, wrote + 6),
            ("test", _command(run, _unittest(tests, tests / 1000), exitCode=0), tested, tested + 2)):
        at(start, partial(w.started, thread, turn, f"s{n}-{step}", item))
        at(end, partial(w.completed, thread, turn, f"s{n}-{step}", item, int((end - start) * 1000)))
    at(said, partial(w.message, thread, turn, f"s{n}-final", result, said))
    at(said + turn_end, partial(w.note, "turn/completed", {"threadId": thread, "turnId": turn,
                                                           "turn": {"id": turn, "status": "completed"}}, thread=thread, turn=turn))
    # Like the runtime's wait_agent: the parent gets the child's last turn once that turn has completed.
    at(said + 2, partial(a.client_event, "child.result", {"parent": CODER, "child": thread, "findings": [result]}))


def write_run(project: Path, *, turn_end: float = 1) -> Path:
    """Write the run. A subagent's turn ends ``turn_end`` seconds after its result: with 0 its line on the map
    ends where its result leaves it."""

    w = Writer(project)
    a = w.activity
    T = "turn-coder-1"
    # 00:01 the coder starts, reads the task and plans
    w.at(1)
    w.thread(CODER, model=CODER_MODEL, effort="high", role="coder")
    a.bind("coder", CODER, generation=0)
    w.note("turn/started", {"threadId": CODER, "turnId": T, "turn": {"id": T, "status": "inProgress"}}, thread=CODER, turn=T)
    w.item(CODER, T, "c-read", _command("/bin/zsh -lc 'cat TASK.md'", TASK, exitCode=0), start=3, end=4)
    w.message(CODER, T, "m-plan", PLAN, 8)
    w.usage(CODER, T, 6900, 9)
    # 00:12 subagents 1 to 5; from 01:03 each result that comes in starts the next subagent in the freed lane
    steps: list[tuple[float, int, Callable[[], Any]]] = []

    def at(seconds: float, step: Callable[[], Any]) -> None:
        steps.append((seconds, len(steps), step))

    for n, row in enumerate(SUBS, start=1):
        _subagent(w, at, T, n, *row, turn_end=turn_end)
    for seconds, _, step in sorted(steps):
        w.at(seconds)
        step()
    # 03:24 all ten results are in: the whole suite, then ready
    w.usage(CODER, T, 21400, 200)
    w.item(CODER, T, "c-suite", _command("/bin/zsh -lc 'python3 -m unittest discover -s tests -t .'", _unittest(40, 0.031),
                                         exitCode=0), start=204, end=207)
    ready = w.message(CODER, T, "m-ready", READY, 214)
    a.mark("ready", seq=ready, item="m-ready")
    w.at(215)
    w.note("turn/completed", {"threadId": CODER, "turnId": T, "turn": {"id": T, "status": "completed"}}, thread=CODER, turn=T)
    # 03:36 completion review accepts
    w.at(216)
    a.review("started", "completion", wake=WAKE, seq=w.seq, model=REVIEW_MODEL, attempt=1, summary=READY_SUMMARY)
    a.bind("completion_review", COMPLETION)
    w.at(217)
    w.thread(COMPLETION, model=REVIEW_MODEL, effort="high", role="completion_review", engine="claude-code")
    w.item(COMPLETION, "turn-cr", "cr-suite", {"type": "commandExecution", "command": "python3 -m unittest discover -s tests",
                                                "cwd": "/review", "exitCode": 0, "aggregatedOutput": _unittest(40, 0.029)},
           start=224, end=229)
    w.at(241)
    w.wake("completion_review", WAKE, COMPLETION, {"decision": "accept", "reason": ACCEPT_REASON, "behavior_surface": [
        {"category": "Each function passes its own unit tests", "status": "verified"},
        {"category": "escape_html never escapes an ampersand twice", "status": "verified"}]},
        {"current_summary": READY_SUMMARY, "completion_attempt_count": 0, "last_readiness_marker_sequence": ready})
    a.review("finished", "completion", wake=WAKE, decision="accept", attempt=1, status="decision", latency_ms=25000,
             reason=ACCEPT_REASON)
    w.log({"type": "completion_review_anchor", "decision": "accept", "wake_sequence": WAKE, "generation": 0,
           "reason": ACCEPT_REASON, "packet_mode": "full", "changed_files": MODULES, "validation_ids": ["validation-1"]})
    # 04:02 the adversary attacks a copy and finds nothing
    w.at(242)
    a.review("started", "adversary", run=1, max_runs=1, wake=WAKE, model=CODER_MODEL)
    a.bind("adversary", ADVERSARY)
    w.at(243)
    w.thread(ADVERSARY, model=CODER_MODEL, effort="high", role="adversary")
    w.item(ADVERSARY, "turn-adv", "adv-fuzz", {"type": "commandExecution", "command": "python3 probes/fuzz_textutil.py --cases 2000",
                                                "cwd": "/adv", "exitCode": 0,
                                                "aggregatedOutput": "2000 random inputs x 10 functions: 0 counterexamples"},
           start=262, end=275)
    w.at(301)
    a.review("finished", "adversary", run=1, max_runs=1, wake=WAKE, thread=ADVERSARY, findings=False, report_chars=1240,
             status="decision", latency_ms=59000)
    w.log({"type": "adversary_report", "generation": 0, "completion_wake_sequence": WAKE, "candidate_finding": False,
           "thread_id": ADVERSARY, "turn_id": "turn-adv", "adversary_run_count": 1, "max_adversary_runs": 1, "report_chars": 1240})
    w.at(302)
    w.event("adversary/report_ready", source=AppEventSource.SUPERVISOR, decision="normalize",
            reason="pre-complete adversarial report is ready for normalization")
    a.review("started", "adv_report", wake=WAKE, model=REVIEW_MODEL)
    a.bind("adv_report_controller", NORMALIZER)
    w.at(309)
    a.review("finished", "adv_report", wake=WAKE, forward=False, reason=NO_FINDINGS, status="decision", latency_ms=7000)
    w.log({"type": "adv_report_controller_decision", "generation": 0, "completion_wake_sequence": WAKE,
           "forward_to_coder": False, "reason": NO_FINDINGS, "report_to_coder": None})
    # 05:10 nothing to send back: accepted, the patch is applied
    w.at(310)
    w.event("adversary/report_normalized", source=AppEventSource.SUPERVISOR, decision="complete", reason=NO_FINDINGS)
    w.event("completion/accept", source=AppEventSource.SUPERVISOR, decision="accept", reason=ACCEPT_REASON)
    w.at(311)
    w.log({"type": "coder_snapshot_patch_applied", "applied": True, "patch_bytes": 12608, "changed_paths": MODULES,
           "ignored_paths": []})
    w.config(status="complete")
    return project


if __name__ == "__main__":
    out = write_run(Path(sys.argv[1]))
    print(out)
