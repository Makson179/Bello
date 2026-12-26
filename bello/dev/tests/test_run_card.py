"""The card of a run in the Codex app: the server that the plugin starts, and its page. All numbers are made up."""
from __future__ import annotations

import io
import json
import re
import subprocess
import sys
import time
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from supervisor import run_card, run_line
from supervisor.project_config import project_config_path
from supervisor.run_card import COMMANDS, PAGE, PAGE_ADDRESS, PAGE_TYPE, Refused, Server, card, project_folder, serve
from supervisor.run_line import RunNumbers
from supervisor.tui import print_run_summary
from supervisor.ui.stats import QUALITY
from tests.test_config_validation_ux import claude_only  # (here, since what it imports needs the real subprocess.Popen)
from tests.test_run_line import DISTILLER, costing, ended, running, view


def keep(project: Path, run: RunNumbers | dict | str, age: float = 0.0) -> Path:
    """Write *run* where a run keeps its numbers."""

    (project / ".supervisor").mkdir(parents=True, exist_ok=True)
    if isinstance(run, RunNumbers):
        run = {**run.as_json(), "updated": time.time() - age}
    text = run if isinstance(run, str) else json.dumps(run)
    (project / ".supervisor" / "run_line.json").write_text(text, encoding="utf-8")
    return project


def settings(project: Path, saved: object) -> Path:
    """Write *saved* where ``bello config`` saves the project's settings."""

    (project / ".supervisor").mkdir(parents=True, exist_ok=True)
    text = saved if isinstance(saved, str) else json.dumps({"log_distiller": {"enabled": saved, "model_path": None}} if isinstance(saved, bool) else saved)
    project_config_path(project).write_text(text, encoding="utf-8")
    return project


def talk(*messages: dict | bytes) -> list[dict]:
    """What the server answers to these messages."""

    said = io.BytesIO()
    lines = [message if isinstance(message, bytes) else json.dumps(message).encode() for message in messages]
    serve(io.BytesIO(b"\n".join(lines) + b"\n"), said)
    return [json.loads(line) for line in said.getvalue().splitlines()]


def request(method: str, number: int = 1, **params) -> dict:
    return {"jsonrpc": "2.0", "id": number, "method": method, "params": params}


def call(tool: str, project: object, **more) -> dict:
    [answer] = talk(request("tools/call", name=tool, arguments={"project": str(project), **more}))
    return answer["result"]


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[tuple[tuple, dict]]:
    """What a press would start, instead of starting it; the setting is saved as ``bello config`` does."""

    commands: list[tuple[tuple, dict]] = []

    def run(command, **how):
        commands.append((tuple(command), how))
        settings(how["cwd"], json.loads(how["input"]))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(run_card.subprocess, "run", run)
    monkeypatch.setattr(run_card.subprocess, "Popen", lambda *a, **k: pytest.fail("nothing else may start"))
    return commands


# ---- the server


def test_the_hidden_command_answers_over_stdio_and_ends_with_its_pipe(tmp_path: Path) -> None:
    keep(tmp_path, ended())
    asked = [request("initialize", 1, protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "test", "version": "1"}),
             {"jsonrpc": "2.0", "method": "notifications/initialized"},
             request("tools/call", 2, name="show_run", arguments={"project": str(tmp_path)})]
    done = subprocess.run([sys.executable, "-m", "supervisor.main", "card-server"], input="\n".join(map(json.dumps, asked)),
                          capture_output=True, encoding="utf-8", timeout=60)
    first, second = map(json.loads, done.stdout.splitlines())

    assert done.returncode == 0
    assert (first["id"], first["result"]["protocolVersion"], first["result"]["serverInfo"]["name"]) == (1, "2025-06-18", "bello")
    assert second["result"]["structuredContent"]["head"] == "Bello is done"


def test_the_command_is_hidden() -> None:
    from supervisor.main import cli

    assert cli.commands["card-server"].hidden


def test_a_protocol_the_server_does_not_know_gets_its_newest() -> None:
    [answer] = talk(request("initialize", protocolVersion="1999-01-01"))
    assert answer["result"]["protocolVersion"] == run_card.PROTOCOLS[0]


def test_one_tool_is_for_the_model_and_three_are_for_the_card() -> None:
    [answer] = talk(request("tools/list"))
    tools = {tool["name"]: tool for tool in answer["result"]["tools"]}

    assert {name: tool["_meta"]["ui"]["visibility"] for name, tool in tools.items()} == {
        "show_run": ["model"], "run_numbers": ["app"], "turn_saver": ["app"], "open_map": ["app"]}
    assert [name for name, tool in tools.items() if "resourceUri" in tool["_meta"]["ui"]] == ["show_run"]
    assert {name for name, tool in tools.items() if not tool["annotations"]["readOnlyHint"]} == {"turn_saver", "open_map"}
    assert all("project" in tool["inputSchema"]["required"] for tool in tools.values())


def test_the_page_is_an_mcp_app_that_may_reach_no_network() -> None:
    [tools, listed] = talk(request("tools/list"), request("resources/list"))
    address = next(tool["_meta"]["ui"]["resourceUri"] for tool in tools["result"]["tools"] if tool["name"] == "show_run")
    [answer, older, other] = talk(request("resources/read", uri=address), request("resources/read", uri=f"{PAGE_ADDRESS}/older.html"),
                                  request("resources/read", uri="file:///etc/hosts"))
    [content] = answer["result"]["contents"]

    assert [resource["uri"] for resource in listed["result"]["resources"]] == [address]
    assert (content["uri"], content["mimeType"], content["text"]) == (address, PAGE_TYPE, PAGE.read_text(encoding="utf-8"))
    assert content["_meta"]["ui"]["csp"] == {"connectDomains": [], "resourceDomains": []}
    assert older["result"]["contents"][0]["text"] == content["text"]  # a card of an older conversation
    assert "error" in other


def test_a_changed_page_gets_a_new_address(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = Server(io.BytesIO()).page
    changed = tmp_path / "page.html"
    changed.write_text("<!doctype html>", encoding="utf-8")
    monkeypatch.setattr(run_card, "PAGE", changed)
    assert Server(io.BytesIO()).page != before


@pytest.mark.parametrize(("message", "code"), [
    (b"not json", -32700), (b"\xff\xfe", -32700), (b"[" * 200_000, -32700), (b"[]", -32600), (b'{"id": 1, "method": 5}', -32600),
    (b'{"id": 1, "method": "nonsense"}', -32601), (b'{"id": 1, "method": "tools/call", "params": {"name": "rm"}}', -32602),
    (b'{"id": 1, "method": "tools/call", "params": []}', -32602), (b'{"id": 1, "method": "resources/read"}', -32002),
])
def test_a_bad_message_gets_an_error_and_the_server_goes_on(message: bytes, code: int) -> None:
    bad, good = talk(message, request("ping", 2))
    assert bad["error"]["code"] == code
    assert good == {"jsonrpc": "2.0", "id": 2, "result": {}}


# ---- the project of a call


def test_a_project_is_an_absolute_folder_with_a_supervisor_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    keep(tmp_path / "project", ended())
    (tmp_path / "file").mkdir()
    (tmp_path / "file" / ".supervisor").write_text("", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert project_folder(str(tmp_path / "project")) == tmp_path / "project"
    for wrong in ("project", "", ".", str(tmp_path), str(tmp_path / "file"), str(tmp_path / "missing"), "\0", None, 5, ["/"], "/" + "a" * 5000):
        with pytest.raises(Refused):
            project_folder(wrong)


@pytest.mark.skipif(sys.platform == "win32", reason="links need a privilege there")
def test_a_supervisor_folder_that_is_a_link_is_refused(tmp_path: Path) -> None:
    keep(tmp_path / "elsewhere", ended())
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / ".supervisor").symlink_to(tmp_path / "elsewhere" / ".supervisor")
    with pytest.raises(Refused):
        project_folder(str(tmp_path / "project"))


@pytest.mark.parametrize("tool", ["show_run", "run_numbers", "turn_saver", "open_map"])
def test_every_tool_refuses_a_relative_project(tool: str, started: list) -> None:
    done = {}
    server = Server(io.BytesIO())
    server._send = lambda number, result=None, *, error=None: done.update(result or {})
    server._call(1, server.tools[tool][1], {"arguments": {"project": "project", "on": True}})
    assert done["isError"] and "absolute path" in done["content"][0]["text"] and not started


# ---- the card's words are the terminal's


ENDS = {
    "done": lambda: ended(), "no saver": lambda: ended(potential=[]), "failed": lambda: ended("failed", reason="Stuck: the restart limit was reached"),
    "stopped": lambda: ended("stopped"), "tokens": lambda: ended(unit=None, saved={**view()["saved"], "sources": [{"id": "se"}]}),
    "nothing saved": lambda: ended(saved={**view()["saved"], "pct": 0.0}, potential=[]),
}


@pytest.mark.parametrize("name", ENDS)
def test_an_ended_run_has_the_terminals_numbers(name: str, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    print_run_summary(keep(tmp_path, ENDS[name]()))
    printed = capsys.readouterr().out.strip()
    result = call("show_run", tmp_path)
    shown = result["structuredContent"]

    assert result["content"] == [{"type": "text", "text": printed}] and shown["text"] == printed
    first = printed.splitlines()[0].removeprefix("bello  ")
    assert f"{shown['head'].removeprefix('Bello is ').removeprefix('Bello ')} {shown['time']}." in first
    assert shown["sentence"] in first
    amounts = {step["name"]: step["amount"] for step in shown["steps"]}
    assert ("without Bello" in amounts) == bool(shown["against"]) == ("saved" in printed)
    if shown["against"]:
        for row, step in ((shown["against"], "without Bello"), ("this run", "this run")):
            assert re.search(rf"^{re.escape(row)} +\S+ +{re.escape(amounts[step])}\b", printed, re.M)


def test_the_agent_learns_what_the_checks_found_and_that_it_is_fixed(tmp_path: Path) -> None:
    found = [{"by": by, "kind": "defect", "n": count, "outcome": "fixed", "t": 1600.0} for by, count in (("reviewer", 2), ("adversary", 1))]
    result = call("show_run", keep(tmp_path, ended(early={"rows": found})))
    said = "Review found 2 problems, both fixed. The adversary found 1 problem, fixed."

    # An agent is given the structured content alone where a result has one, so its text is in there too.
    assert said in result["content"][0]["text"] and said in result["structuredContent"]["text"]
    assert result["structuredContent"]["sentence"] == said


def test_a_run_that_goes_on_has_a_branch_for_each_of_its_stages(tmp_path: Path) -> None:
    run = running()
    shown = call("run_numbers", keep(tmp_path, run))["structuredContent"]

    assert shown["text"] == run_line.line(run) == "bello  code ✓  review ✓  fixes ●  34 min  saved 33%"
    assert (shown["state"], shown["head"], shown["time"]) == ("running", "Bello is working", "for 34 min")
    assert shown["sentence"] == "Fixing the 2 problems the review found."
    assert (shown["seconds"], shown["stretches"]) == (2045.0, [
        {"name": "code", "since": 0.0}, {"name": "review", "since": 1500.0}, {"name": "fixes", "since": 1700.0}])
    assert (shown["steps"], shown["saver"], shown["told"]) == ([], None, False)


def test_a_paused_run_says_so(tmp_path: Path) -> None:
    shown = card(keep(tmp_path, RunNumbers.from_view(view(ended=False, now=1300.0), state="running", paused=True)))
    assert (shown["state"], shown["head"], shown["time"], shown["sentence"]) == ("paused", "Bello is paused", "after 21 min", "")


@pytest.mark.parametrize("state", ["failed", "stopped"])
def test_a_run_without_success_shows_no_prices_and_no_switch(state: str, tmp_path: Path) -> None:
    shown = card(keep(tmp_path, ended(state, reason="Stuck: the restart limit was reached")))
    assert (shown["state"], shown["head"], shown["sentence"]) == (state, f"Bello {state}", "Stuck: the restart limit was reached.")
    assert (shown["steps"], shown["saver"], len(shown["stretches"])) == ([], None, 4)


def test_a_run_that_went_silent_is_not_shown_as_going_on(tmp_path: Path) -> None:
    shown = card(keep(tmp_path, running(), age=300))
    assert (shown["state"], shown["head"], shown["time"]) == ("lost", "No news from Bello", "for 5 min")
    assert (shown["stretches"], shown["steps"]) == ([], [])


@pytest.mark.parametrize(("run", "steps"), [
    (lambda: costing(35, baseline=52), [("without Bello", "$0.52"), ("this run", "$0.35"), ("next run", "$0.32")]),
    (lambda: costing(35, baseline=52, potential=[]), [("without Bello", "$0.52"), ("this run", "$0.35")]),
    (lambda: costing(35, baseline=52, potential=[{**DISTILLER, "label": "Other saver"}]), [("without Bello", "$0.52"), ("this run", "$0.35")]),
    (lambda: costing(35), [("this run", "$0.35"), ("next run", "$0.32")]),
    (lambda: costing(35, potential=[]), [("this run", "$0.35")]),
    (lambda: costing(35, recorded=False), []),
])
def test_only_the_prices_that_are_known_are_shown_and_a_next_one_only_with_its_switch(run, steps: list, tmp_path: Path) -> None:
    shown = card(keep(tmp_path, run()))
    assert [(step["name"], step["amount"]) for step in shown["steps"]] == steps
    assert bool(shown["saver"]) == ("next run" in dict(steps))


def test_a_run_of_an_earlier_bello_is_told_in_words(tmp_path: Path) -> None:
    data = {**ended().as_json(), "updated": time.time()}
    for new in ("stretches", "steps", "said"):
        del data[new]
    shown = card(keep(tmp_path, data))
    assert (shown["head"], shown["sentence"], shown["steps"], shown["saver"]) == ("Bello is done", "Review found 2 problems, both fixed.", [], None)


def test_a_card_that_followed_the_run_hears_whether_its_end_has_a_card_of_its_own(tmp_path: Path) -> None:
    server = Server(io.BytesIO())
    project = keep(tmp_path, running())
    follow = lambda: server._numbers(project)["told"]
    server._show(project)
    assert not follow()
    keep(project, ended())
    assert follow()  # the agent has not looked yet
    keep(project, ended(), age=run_card.OWN_SECONDS + 1)
    assert not follow()  # it never will: the card shows the prices itself
    server._show(project)
    assert follow() and not Server(io.BytesIO())._numbers(project)["told"]


def test_the_saver_and_its_price_are_the_ones_the_run_names(tmp_path: Path) -> None:
    shown = card(keep(tmp_path, ended(potential=[{**DISTILLER, "quality": QUALITY["distiller"]}])))
    assert shown["saver"] == OFF
    assert "1.3 to 1.7 points lower" in shown["text"]  # what the run itself says
    assert card(keep(tmp_path, ended(potential=[])))["saver"] is None


# ---- the switch is the saved setting


OFF = {"text": "Log distiller: about 9% less next time", "does": "shorter test logs", "price": "score 1.3 to 1.7 points lower in our tests",
       "on": False, "note": ""}
ON = {**OFF, "on": True, "note": "Log distiller on from the next run."}


def test_the_switch_shows_what_is_saved_whoever_saved_it(tmp_path: Path) -> None:
    project = keep(tmp_path, ended())
    assert card(project)["saver"] == OFF  # nothing is saved yet
    for saved in (True, False, True):
        settings(project, saved)
        assert call("run_numbers", project)["structuredContent"]["saver"] == call("show_run", project)["structuredContent"]["saver"] == (ON if saved else OFF)


def test_the_setting_is_read_where_bello_config_saves_it(tmp_path: Path) -> None:
    from supervisor.project_config import default_project_config, save_project_config, sync_runtime_config_fields

    project, default = keep(tmp_path, ended()), default_project_config()
    save_project_config(project, default)
    assert card(project)["saver"] == OFF
    sync_runtime_config_fields(project, replace(default, log_distiller=replace(default.log_distiller, enabled=True)), ("log_distiller",))
    assert card(project)["saver"] == ON


@pytest.mark.parametrize("saved", [
    "", "{", "null", "5", "[]", '"log_distiller"', "{}", "[" * 100_000, '"\\ud83d"', {"log_distiller": True}, {"log_distiller": [True]}, {"log_distiller": {}},
    {"log_distiller": {"enabled": 1}}, {"log_distiller": {"enabled": "true"}}, {"log_distiller": {"enabled": None}}, {"enabled": True},
    json.dumps({"log_distiller": {"enabled": True}, "task": "x" * run_card.SETTINGS_LIMIT}),
], ids=lambda saved: str(saved)[:40])
def test_anything_unexpected_in_the_settings_counts_as_off(saved: object, tmp_path: Path) -> None:
    result = call("show_run", settings(keep(tmp_path, ended()), saved))
    assert "isError" not in result and result["structuredContent"]["saver"] == OFF


def test_settings_that_are_no_plain_file_count_as_off(tmp_path: Path) -> None:
    project = keep(tmp_path / "project", ended())
    project_config_path(project).mkdir()
    assert card(project)["saver"] == OFF
    if sys.platform != "win32":  # links need a privilege there
        project_config_path(project).rmdir()
        project_config_path(project).symlink_to(project_config_path(settings(tmp_path / "elsewhere", True)))
        assert card(project)["saver"] == OFF


def test_the_settings_are_read_only_when_a_finished_run_names_a_saver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_card, "is_on", lambda *_: pytest.fail("no need to look"))
    data = {**ended().as_json(), "updated": time.time()}
    named = {"saver": data["saver"], "updated": time.time()}
    for run in ({**running().as_json(), **named}, {**ended("failed").as_json(), **named}, {**data, "saver": None}, {**data, "saver": {**data["saver"], "name": "x"}}):
        assert card(keep(tmp_path, run))["saver"] is None


# ---- the coder can write the file


@pytest.mark.parametrize("content", ["", "null", "[]", "{}", "5", "[" * 100_000, '{"state": "done"', '"\\ud83d"'])
def test_a_file_that_says_nothing_makes_an_empty_card(content: str, tmp_path: Path) -> None:
    result = call("show_run", keep(tmp_path, content))
    assert "isError" not in result and result["structuredContent"]["state"] == "none"


@pytest.mark.parametrize("wrong", [
    {"name": "kitchen sink"}, {"name": "log distiller; id"}, {"name": "Log distiller"}, {"name": ""}, {"percent": 0}, {"percent": 100},
    {"percent": -9}, {"percent": 9.5}, {"percent": "9"}, {"percent": None},
])
def test_only_a_saver_of_ours_with_a_whole_number_of_per_cent_has_a_switch(wrong: dict, tmp_path: Path, started: list) -> None:
    data = {**ended().as_json(), "updated": time.time()}
    project = keep(tmp_path, {**data, "saver": {**data["saver"], **wrong}})
    assert card(project)["saver"] is None
    with pytest.raises(Refused):
        run_card.turn_saver(project, True)
    assert not started


def test_the_command_in_the_file_is_never_the_one_that_runs(tmp_path: Path, started: list) -> None:
    data = {**ended().as_json(), "updated": time.time()}
    project = keep(tmp_path, {**data, "saver": {**data["saver"], "command": "rm -rf /", "note": "<img src=x onerror=alert(1)>", "setting": "coder_mod"}})
    assert card(project)["saver"] == OFF
    run_card.turn_saver(project, True)
    [(command, how)] = started
    assert command == COMMANDS["settings"] and json.loads(how["input"]) == {"log_distiller": {"enabled": True}}


@pytest.mark.parametrize("percent", [0, -5, 101, 10**9])
def test_an_impossible_saving_is_no_saving(percent: int, tmp_path: Path) -> None:
    data = {**ended().as_json(), "updated": time.time()}
    shown = card(keep(tmp_path, {**data, "saving": {**data["saving"], "percent": percent}}))
    assert shown["against"] == "" and "saved" not in shown["text"]


@pytest.mark.parametrize("wrong", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("key", ["seconds", "updated", "saving share", "steps share", "stretches since"])
@pytest.mark.parametrize("run", [running, ended])
def test_an_answer_is_always_strict_json(run, key: str, wrong: float, tmp_path: Path) -> None:
    said = io.BytesIO()
    data = {**json.loads(json.dumps(run().as_json())), "updated": time.time()}
    place, _, inside = key.partition(" ")
    for at in [data] if not inside else data[place] if isinstance(data[place], list) else [data[place]]:
        at[inside or place] = wrong
    project = keep(tmp_path, data)
    serve(io.BytesIO(json.dumps(request("tools/call", name="show_run", arguments={"project": str(project)})).encode()), said)
    json.loads(said.getvalue(), parse_constant=lambda name: pytest.fail(f"{name} is not JSON"))


# ---- a press


@pytest.mark.parametrize("on", [True, False])
def test_the_switch_saves_the_setting_from_the_next_run_on(on: bool, tmp_path: Path, started: list) -> None:
    project = settings(keep(tmp_path, ended()), not on)
    assert run_card.turn_saver(project, on) == card(project)
    assert card(project)["saver"] == (ON if on else OFF)
    [(command, how)] = started
    assert command == COMMANDS["settings"] and command[-3:] == ("config", "--apply", "-")
    assert how["cwd"] == tmp_path and "shell" not in how
    assert json.loads(how["input"]) == {"log_distiller": {"enabled": on}}


@pytest.mark.parametrize("saved", [True, False])
def test_after_a_press_the_saved_file_decides(saved: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_card.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="Saved", stderr=""))
    assert run_card.turn_saver(settings(keep(tmp_path, ended()), saved), not saved)["saver"] == (ON if saved else OFF)


def test_bello_config_takes_the_switchs_setting(tmp_path: Path, started: list) -> None:
    from supervisor.config_apply import merged_config, read_input

    before = claude_only()
    run_card.turn_saver(keep(tmp_path, ended()), True)
    after = merged_config(before, read_input(started[0][1]["input"]))
    assert (before.log_distiller.enabled, after.log_distiller.enabled) == (False, True)


THEIRS = Path(__file__).resolve().parents[2] / "plugins" / "bello" / "claude-code"


def test_the_card_in_claude_code_presses_the_same_savers_and_says_the_same_of_them() -> None:
    script = (THEIRS / "run.js").read_text(encoding="utf-8")
    [savers] = re.findall(r"^const SAVERS = new Map\(\[\n(.*?)^\]\)$", script, re.M | re.S)
    assert {name: dict(re.findall(r"(\w+): '([^']+)'", about)) for name, about in re.findall(r"^  \['([^']+)', \{ (.*) \}\],$", savers, re.M)} == {
        name: asdict(saver) for name, saver in run_card.SAVERS.items()}


def test_both_cards_say_it_in_the_same_words() -> None:
    theirs = "".join((THEIRS / name).read_text(encoding="utf-8") for name in ("run.js", "run-line.jsx", "card.jsx"))
    ours = Path(run_card.__file__).read_text(encoding="utf-8") + PAGE.read_text(encoding="utf-8")
    for words in ("without Bello", "this run", "next run", "about ", "tokens", " on from the next run", "ot saved: ", "bello did not answer",
                  "bello config gave an error", "Open the map", "No Bello run to show in this project",
                  "The map did not start. In the project's folder: bello ui"):
        assert words in theirs and words in ours, words
    assert "run.said" in theirs and "run_line.said(run)" in ours  # how the run is going: from the run itself


def test_both_cards_have_the_same_mascot_and_the_same_line() -> None:
    page, script = PAGE.read_text(encoding="utf-8"), (THEIRS / "mascot.js").read_text(encoding="utf-8")
    ours, theirs = (re.sub(r";|\bexport ", "", re.search(r"^const MAN = .*?^  return \{ tip.*?^\}", text, re.M | re.S)[0]) for text in (page, script))
    assert ours == theirs


@pytest.mark.parametrize("on", [None, 1, "true", {"command": "id"}])
def test_the_switch_takes_only_on_or_off(on: object, tmp_path: Path, started: list) -> None:
    with pytest.raises(Refused):
        run_card.turn_saver(keep(tmp_path, ended()), on)
    assert not started


def test_a_refused_setting_says_why(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    said = "Not applied.\n- error [models] Saved model unavailable: pick another one\n"
    monkeypatch.setattr(run_card.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout=said, stderr=""))
    with pytest.raises(Refused, match="^Not saved: Saved model unavailable. Pick another one$"):
        run_card.turn_saver(keep(tmp_path, ended()), True)


@pytest.mark.parametrize(("ends", "why"), [
    (lambda: SimpleNamespace(returncode=2, stdout="", stderr="x"), "bello config gave an error"), (lambda: (_ for _ in ()).throw(OSError()), "bello did not answer"),
])
def test_a_command_that_says_nothing_is_told_of(ends, why: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_card.subprocess, "run", lambda *a, **k: ends())
    with pytest.raises(Refused, match=f"^Not saved: {why}. Try it in a terminal: bello config$"):
        run_card.turn_saver(keep(tmp_path, ended()), True)


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from supervisor.ui import cli

    links: list[str] = []
    monkeypatch.setattr(cli, "browser_unavailable", lambda: False)
    monkeypatch.setattr(cli, "open_in_browser", links.append)
    return links


def test_the_button_opens_one_map_for_a_project_and_the_same_one_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened: list[str],
) -> None:
    real, commands = subprocess.Popen, []

    def popen(command, **how):
        commands.append((command, how))
        return real([sys.executable, "-c", "print('{\"url\": \"http://127.0.0.1:1/x\"}', flush=True); input()"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    monkeypatch.setattr(run_card.subprocess, "Popen", popen)
    maps, project = run_card.Maps(), keep(tmp_path, ended())
    try:
        assert maps.show(project) == maps.show(project) == {"text": "The run map is open in the browser."}
    finally:
        for process, _ in maps._open.values():
            process.kill()
            process.communicate()
    [(command, how)] = commands

    assert opened == ["http://127.0.0.1:1/x"] * 2
    assert tuple(command[:len(COMMANDS["map"])]) == COMMANDS["map"] and command[-2:] == ["--", str(project)]
    assert "--exit-with-parent" in command and "shell" not in how


def test_a_map_that_does_not_start_leaves_nothing_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened: list[str]) -> None:
    real, processes = subprocess.Popen, []

    def popen(command, **how):
        processes.append(real([sys.executable, "-c", "print('5', flush=True); input()"], stdin=subprocess.PIPE, stdout=subprocess.PIPE))
        return processes[-1]

    monkeypatch.setattr(run_card.subprocess, "Popen", popen)
    with pytest.raises(Refused, match="bello ui"):
        run_card.Maps().show(keep(tmp_path, ended()))
    assert processes[0].poll() is not None and not opened


def test_the_commands_are_fixed_and_import_nothing_from_a_project() -> None:
    assert all(command[:3] == (sys.executable, "-P", "-m") and command[3].startswith("supervisor.") for command in COMMANDS.values())


# ---- the page


def test_the_page_stands_alone_and_makes_no_html_of_texts() -> None:
    page = PAGE.read_text(encoding="utf-8")

    assert not re.search(r"https?://|\bsrc=|<link|@import|url\(|\bfetch\(|XMLHttpRequest|WebSocket|\bimport\b", page)
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|DOMParser", page)


def test_the_page_calls_only_tools_that_are_for_it() -> None:
    called = set(re.findall(r"\bcall\('(\w+)'", PAGE.read_text(encoding="utf-8")))
    [answer] = talk(request("tools/list"))
    assert called == {tool["name"] for tool in answer["result"]["tools"] if tool["_meta"]["ui"]["visibility"] == ["app"]}
