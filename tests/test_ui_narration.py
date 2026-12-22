"""Descriptions on the run map: stable row keys, narration.jsonl as a source, and the checks on the way."""
from __future__ import annotations

import warnings
from pathlib import Path

from supervisor.ui import narration as N
from supervisor.ui.safe_files import RunFiles
from tests.support import narration as NS
from tests.support.activity_story import write_run


def _story(tmp_path: Path, name: str = "story") -> Path:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return write_run(tmp_path / name)


def test_rows_carry_stable_keys_that_do_not_depend_on_node_ids(tmp_path):
    project = _story(tmp_path)
    keys = NS.keys(project)
    assert keys["Task: build a Markdown table formatter"]["key"] == "task"
    assert keys["Run npm test"]["key"].startswith("item:") and keys["Run npm test"]["key"].endswith(":c-test1")
    assert keys["Subagent 1 starts"]["key"].startswith("spawned:")
    assert keys["Result from Subagent 1"]["key"].startswith("result:") and keys["Result from Subagent 1"]["key"].endswith(":1")
    assert keys["Runtime steps in (wake #236)"]["key"] == "review:runtime:236"
    assert keys["Read the runtime intervention"]["key"].startswith("rec:activity:")
    # The patch row's key changed from "done" when the run got its own end vertex ("run-end"): older
    # descriptions of it called every patch an accepted one, also after a review budget finish.
    assert keys["Patch applied to the workspace"]["key"] == "patch"
    assert keys["Done: accepted by completion review"]["key"] == "run-end"
    # The same records give the same keys, whatever rows came before (another gap or phase shifts every id).
    from supervisor.ui.mapbuilder import MapBuilder
    from supervisor.ui.normalize import Normalizer
    engine = NS.build(project)
    shifted = MapBuilder(task_text=engine.builder.task_text)
    shifted._insert_thin("gap", "an extra row the new rules add", 0)
    files = RunFiles.for_project(project)
    from supervisor.ui.sources import ReplayReader
    replay = ReplayReader(files, speed=0)
    events = Normalizer().feed_all(replay._docs_for_replay() + replay.records + replay.final_docs())  # as the replay engine does
    shifted.apply(events)
    by_title = {shifted.nodes[node]["t"]: key for key, node in shifted.key_row.items()}
    for title, info in keys.items():
        if info["isKey"]:
            assert by_title.get(title) == info["key"], title
    assert {shifted.key_row[key] for key in ("task", "patch")} != {engine.builder.key_row[key] for key in ("task", "patch")}


def test_descriptions_wait_for_their_rows_and_come_out_as_narr_operations(tmp_path):
    from supervisor.ui.mapbuilder import MapBuilder

    builder = MapBuilder(task_text="# Task\nDo it\n")
    describe = {"kind": "narration.describe", "ts": 5.0, "cursor": "narration:0:1", "actor": None, "refs": {}, "data": {
        "run": "", "by": {"model": "m/x", "effort": "low", "prompt": "describer-v1"},
        "steps": [{"key": "task", "title": None, "summary": "The task."}, {"key": "item:t1:i1", "title": "Ran the tests", "summary": "All passed."}],
        "agents": [], "task": "Short task"}}
    builder.apply([describe])
    builder.flush()
    narr_ops = [op for _cursor, batch in builder.ops for op in batch if op[0] == "narr"]
    assert narr_ops and narr_ops[-1][1]["task"] == {"t": "Short task", "b": 0}
    assert builder.narr_steps["item:t1:i1"] == {"t": "Ran the tests", "s": "All passed.", "b": 0}
    assert builder.root is None, "a description never starts the map or its clock"
    assert builder.run["started"] is None
    # The row comes later: its description goes out right after it.
    builder.apply([{"kind": "item.finished", "ts": 6.0, "cursor": "activity:10:2", "seq": 3, "role": "coder",
                    "actor": {"thread": "t1", "parent": None, "engine": None, "model": None, "effort": None, "subagent": False},
                    "refs": {"item": "i1"}, "data": {"type": "commandExecution", "item": "i1", "command": "npm test", "exit": 0,
                                                       "output_tail": "Tests: 3 passed, 3 total"}}])
    builder.thread_agent["t1"] = "coder"
    builder.flush()
    snapshot = builder.snapshot()
    assert snapshot["narr"]["task"] == {"t": "Short task", "b": 0}
    assert snapshot["narr"]["by"] == [{"model": "m/x", "effort": "low", "prompt": "describer-v1"}]


def test_a_description_from_another_run_never_lands_on_this_map(tmp_path):
    project = _story(tmp_path)
    keys = NS.keys(project)
    NS.write(project, NS.record(run="someone-elses-run", steps=[{"key": keys["Run npm test"]["key"], "title": "Wrong run",
                                                                 "summary": "From another run."}]),
             NS.record(run="", steps=[{"key": keys["Rerun npm test"]["key"], "title": "Second test run",
                                       "summary": "It ran again."}]))
    builder = NS.build(project).builder
    rows = builder.narr_view()["rows"]
    assert keys["Run npm test"]["node"] not in rows
    assert rows[keys["Rerun npm test"]["node"]]["t"] == "Second test run"


def test_narration_records_are_checked_again_on_the_way_to_the_page():
    good = NS.record(task="Short task title here", steps=[{"key": "item:a:b", "title": "A fine title", "summary": "One. Two."}],
                     agents=[{"key": "sub:x", "name": "Slug helper"}])
    parsed = N.parse_record(good)
    assert parsed["steps"] == [{"key": "item:a:b", "title": "A fine title", "summary": "One. Two."}]
    assert parsed["agents"] == [{"key": "sub:x", "name": "Slug helper"}] and parsed["task"] == "Short task title here"
    assert N.parse_record({**good, "v": 2}) is None and N.parse_record("text") is None
    assert N.parse_record({**good, "by": {"model": "<script>"}}) is None
    bad_steps = [{"key": "item:a:b", "title": "one two three four five six seven eight nine ten eleven", "summary": "x"},
                 {"key": "bad key with spaces", "title": "Fine", "summary": "Fine."},
                 {"key": "item:c:d", "title": "<b>bold</b>", "summary": "One. Two. Three. Four. Five."},
                 {"key": "item:e:f", "title": "Line\nbreak‮and bidi", "summary": "A" * 700}]
    parsed = N.parse_record({**good, "steps": bad_steps, "agents": [{"key": "sub:x", "name": "Subagent 1"},
                                                                    {"key": "sub:y", "name": "a b c d e"}], "task": {"title": "x " * 10}})
    assert parsed["steps"] == [{"key": "item:a:b", "title": None, "summary": "x"},
                               {"key": "item:e:f", "title": "Line break and bidi", "summary": None}]
    assert parsed["agents"] == [] and parsed["task"] is None
    assert N.clean_title("Implement `top_words` in **counts.py**") == "Implement top_words in counts.py"
    assert N.sentences("Edited slug.py and wrap.py. Ran 1.5 s. Done") == 3
    status = N.parse_record({"v": 1, "kind": "status", "state": "failed", "reason": "the model did not answer in time",
                             "by": {"model": "m/x"}})
    assert status["state"] == "failed" and status["by"]["model"] == "m/x"


def test_the_map_server_tails_narration_like_its_other_sources(tmp_path):
    from supervisor.ui.engine import Engine
    from supervisor.ui.safe_files import is_allowed_state_path
    from supervisor.ui.sources import ReplayReader

    assert is_allowed_state_path("narration.jsonl") and not is_allowed_state_path("narration.jsonl.lock")
    project = _story(tmp_path)
    keys = NS.keys(project)
    files = RunFiles.for_project(project)
    engine = Engine(files, poll_seconds=0.01)
    engine.step()
    cursor = engine.builder.cursor
    assert engine.snapshot()["narr"]["rows"] == {}
    NS.write(project, NS.record(steps=[{"key": keys["Run npm test"]["key"], "title": "Tests fail twice", "summary": "Two failed."}],
                                ts=2_000_000_000.0))
    engine.step()
    ops = [op for _c, batch in engine.builder.ops_since(cursor) for op in batch]
    assert ["narr", {"rows": {keys["Run npm test"]["node"]: {"t": "Tests fail twice", "s": "Two failed.", "b": 0}},
                     "info": {"steps": 1, "agents": 0, "by": 0, "state": "on"}}] in ops
    # A description written long after the run never stretches its clock or a replay.
    assert engine.builder.run["lastTs"] < 2_000_000_000.0
    replay = ReplayReader(files, speed=0)
    assert replay.end_ts < 2_000_000_000.0 and all(r.source != "narration" for r in replay._docs_for_replay())
    late = [r for r in replay.records if r.source == "narration"]
    assert late and all(r.ts == replay.end_ts for r in late)  # comes with the replay's end
    replayed = Engine(files, replay=ReplayReader(files, speed=0))
    for _ in range(4):
        replayed.step()
    assert replayed.snapshot()["narr"]["rows"][keys["Run npm test"]["node"]]["t"] == "Tests fail twice"


def test_the_run_map_package_never_calls_a_model():
    root = Path(__file__).resolve().parents[1] / "supervisor" / "ui"
    for path in root.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for forbidden in ("supervisor.runtime", "supervisor.appserver", "supervisor.describer", "RuntimeClient", "from supervisor import describer"):
            assert forbidden not in text, (path.name, forbidden)


def test_texts_by_any_valid_model_id_and_names_that_are_plain_words():
    record = NS.record(model="claude-code/claude-sonnet-5-5[1m]", steps=[{"key": "item:a:b", "title": "Fine", "summary": "Fine."}],
                       agents=[{"key": "sub:a", "name": "~~Width~~ [rules](x)"}, {"key": "sub:b", "name": "top_words helper"}])
    parsed = N.parse_record(record)
    assert parsed["by"]["model"] == "claude-code/claude-sonnet-5-5[1m]"
    assert parsed["agents"] == [{"key": "sub:b", "name": "top_words helper"}], "names carry no Markdown into Bello's sentences"


def test_record_keys_carry_the_record_time_because_some_files_start_over_on_a_resume(tmp_path):
    keys = NS.keys(_story(tmp_path))
    assert keys["Read the runtime intervention"]["key"].startswith("rec:activity:")
    assert "@" in keys["Read the runtime intervention"]["key"]


def test_a_new_run_in_the_folder_clears_the_end_of_the_previous_one():
    from supervisor.ui.mapbuilder import MapBuilder

    builder = MapBuilder(task_text="# Task\n")
    builder.apply([{"kind": "item.unrecorded", "ts": 1.0, "cursor": "events:0:1", "actor": None, "refs": {}, "data": {}}])
    builder.apply([{"kind": "run.config", "ts": 2.0, "cursor": "doc:1:2", "actor": None, "refs": {}, "data": {"status": "complete"}}])
    assert builder.run["ended"] is not None
    builder.apply([{"kind": "run.config", "ts": 3.0, "cursor": "doc:2:3", "actor": None, "refs": {}, "data": {"status": "running"}}])
    assert builder.run["ended"] is None and builder.run["live"] is True


# --------------------------------------------------------------------------------------------- describer-v2 plain texts

def test_plain_texts_are_checked_part_by_part_and_a_bad_part_is_dropped_not_the_step():
    plain = {"summary": "The coder ran the tests. They all passed.", "outcome": "All 413 tests passed.",
             "why": "It shows the code works. Two sentences are too many.",
             "facts": ["2 files changed", "<b>bold</b>", "one two three four five six seven", "No problems found", "fourth"],
             "story": ["Ran the tests.", "x" * 200, "Read the result."],
             "commands": ["Ran the tests", "one two three four five six seven", "Looked at the changes"]}
    step = {"key": "item:a:b", "title": "All 413 tests pass", "summary": "One. Two.", "plain": plain}
    parsed = N.parse_record(NS.record(steps=[step]))
    out = parsed["steps"][0]["plain"]
    assert out == {"summary": "The coder ran the tests. They all passed.", "outcome": "All 413 tests passed.",
                   "facts": ["2 files changed", "No problems found", "fourth"], "story": ["Ran the tests.", "Read the result."],
                   "commands": ["Ran the tests", "", "Looked at the changes"]}
    assert "plain" not in N.parse_record(NS.record(steps=[{**step, "plain": {"facts": "x", "why": "<i>x</i>."}}]))["steps"][0]


def test_the_fact_check_drops_a_fact_that_repeats_or_contradicts_the_title_or_an_earlier_fact():
    # The same noun with another number: a contradiction, the later one goes.
    assert N.check_facts(["5 checks at once", "4 checks ran together"]) == ["5 checks at once"]
    # The same number of the same thing as the title: a repeat.
    assert N.check_facts(["413 tests passed", "2 files changed"], "All 413 tests pass") == ["2 files changed"]
    assert N.check_facts(["413 of 413 tests passed"], "All 413 tests pass again") == []
    # Number words count as numbers; "code checks" and "checks" count the same thing.
    assert N.check_facts(["5 code checks clean"], "Five checks run at once") == []
    # Near-duplicate wording.
    assert N.check_facts(["Work accepted", "413 tests still pass"], "Reviewer accepts the work") == ["413 tests still pass"]
    assert N.check_facts(["All tests pass", "All the tests passed"]) == ["All tests pass"]
    # Different things are kept, also with the same number.
    assert N.check_facts(["4 small tests pass", "4 files checked", "Only built-in tools used"],
                         "Helper reports its first part is done") == ["4 small tests pass", "4 files checked", "Only built-in tools used"]
    # On read, too.
    step = {"key": "item:a:b", "title": "Five code checks run at once", "summary": "One.",
            "plain": {"facts": ["5 checks at once", "4 checks ran together", "All passed"]}}
    assert N.parse_record(NS.record(steps=[step]))["steps"][0]["plain"] == {"facts": ["All passed"]}


def test_a_key_fact_that_is_only_bellos_machinery_is_dropped():
    out = N.clean_plain({"summary": "The supervisor stepped in. It told the coder to read the failures.",
                         "facts": ["Decision: escalate", "Exit code 0", "Took 5.3 seconds", "1 completion return", "2 tests still fail"]})
    assert out["facts"] == ["2 tests still fail"], out
    # four sentences fit now (who did what, what came out, the reason, what happens next)
    four = "The reviewer sent the work back. The code passes all 129 tests. The final run is missing. The coder must run it."
    assert N.clean_plain({"summary": four})["summary"] == four


def test_a_why_that_only_says_something_did_not_match_is_dropped():
    vague = ["The code is fine; the required process and the coder's report do not match the record.",
             "The test runs didn't match the steps.", "There were process gaps.", "The reviewer found no problems."]
    for why in vague:
        assert "why" not in (N.clean_plain({"summary": "The reviewer sent the work back.", "why": why}) or {}), why
    for concrete in ("The coder's report mentions a second test run that is not in the record.",
                     "The rendered text did not match the expected HTML for nested loops."):
        assert N.clean_plain({"summary": "The reviewer sent the work back.", "why": concrete})["why"] == concrete


def test_a_plain_summary_over_its_limits_keeps_its_first_whole_sentences():
    five = "The adversary attacked a copy. It tried 18 inputs. It claims no defect. It notes two gaps. The checker decides next."
    assert N.clean_plain({"summary": five})["summary"] == \
        "The adversary attacked a copy. It tried 18 inputs. It claims no defect. It notes two gaps."
    one_fits = "First sentence here. Second sentence " + "x " * 300 + "end."
    assert "summary" not in (N.clean_plain({"summary": one_fits}) or {}), "one whole sentence is not a summary"
    assert "summary" not in (N.clean_plain({"summary": "A" * 700}) or {})
