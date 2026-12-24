"""The saved run map setting (run_map: open, link or off): the config, a run start, recovery, the editor and the advisor."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from supervisor.project_config import (RUN_MAP_CHOICES, ProjectConfig, ProjectConfigError, _config_from_payload,
                                       changed_project_config_fields, load_project_config, save_project_config,
                                       sync_runtime_config_fields)


def test_run_map_is_written_only_when_set_and_read_strictly():
    assert ProjectConfig().run_map == "off" and RUN_MAP_CHOICES == ("open", "link", "off")
    payload = ProjectConfig().to_json_data()
    # Existing configurations keep their exact shape.
    assert "run_map" not in payload
    assert _config_from_payload(payload, path=Path("c.json")).run_map == "off"
    for value, expected in (("link", "link"), (" OFF ", "off"), ("open", "open"), (None, "off")):
        assert _config_from_payload({**payload, "run_map": value}, path=Path("c.json")).run_map == expected
    assert ProjectConfig(run_map="open").to_json_data()["run_map"] == "open"
    for bad in ("sometimes", 1, True, ["off"]):
        with pytest.raises(ProjectConfigError, match="run_map must be one of: open, link, off"):
            _config_from_payload({**payload, "run_map": bad}, path=Path("c.json"))


def test_the_run_state_mirror_never_fails_on_it():
    from supervisor.schemas import BelloConfig

    assert BelloConfig(project_root="/p", task_path="T").run_map == "off"
    for value, expected in (("link", "link"), ("open", "open"), (" Off", "off"), ("bogus", "off"), (3, "off"), (None, "off")):
        assert BelloConfig(project_root="/p", task_path="T", run_map=value).run_map == expected


def test_saving_keeps_it_and_names_it_as_the_changed_field(tmp_path):
    (tmp_path / "TASK.md").write_text("# Task\n")
    before = ProjectConfig(task="TASK.md")
    after = ProjectConfig(task="TASK.md", run_map="link")
    save_project_config(tmp_path, after)
    assert load_project_config(tmp_path, create=False).run_map == "link"
    assert json.loads((tmp_path / ".supervisor" / "config.json").read_text())["run_map"] == "link"
    assert changed_project_config_fields(before, after) == ("run_map",)
    from supervisor.ui.cli import saved_run_map
    assert saved_run_map(tmp_path) == "link"


@pytest.mark.parametrize("saved", ["open", "link", "off"])
def test_a_run_start_keeps_the_saved_setting(tmp_path, saved):
    from supervisor.controller import BelloController

    task = tmp_path / "TASK.md"
    task.write_text("# Task\n")
    project_config = ProjectConfig(task="TASK.md", run_map=saved)
    save_project_config(tmp_path, project_config)
    controller = BelloController(tmp_path, task_path=task, project_config=project_config)
    controller.initialize_state()
    assert json.loads((tmp_path / ".supervisor" / "config.json").read_text())["run_map"] == saved
    assert load_project_config(tmp_path, create=False).run_map == saved
    # Without a loaded project config the saved value is kept as well.
    controller.project_config = None
    assert controller._saved_run_map() == saved


def test_an_open_that_090_wrote_by_itself_opens_no_map_but_a_choice_does(tmp_path):
    from supervisor.config_apply import merged_config
    from supervisor.state import StateStore
    from supervisor.ui.cli import run_map_switches

    save_project_config(tmp_path, ProjectConfig(task="TASK.md"))
    path = tmp_path / ".supervisor" / "config.json"
    # 0.9.0 wrote its default, open, into every config, and no word about the default.
    old = {key: value for key, value in json.loads(path.read_text()).items() if key != "run_map_default"}
    path.write_text(json.dumps({**old, "run_map": "open"}))
    config = load_project_config(tmp_path, create=False)
    assert config.run_map == StateStore(tmp_path).get_bello_config().run_map == "off"
    assert run_map_switches(tmp_path, ui=None, no_open=False, environ={}) == (False, False)
    # Saving another setting does not turn it into a choice.
    sync_runtime_config_fields(tmp_path, ProjectConfig(task="TASK.md", speed="fast"), ("speed",))
    assert run_map_switches(tmp_path, ui=None, no_open=False, environ={}) == (False, False)
    # What a person sets from now on, in the editor or with --apply, is one.
    path.write_text(json.dumps({**old, "run_map": "open"}))
    chosen = merged_config(config, {"run_map": "open"})
    assert changed_project_config_fields(config, chosen) == ("run_map",)
    sync_runtime_config_fields(tmp_path, chosen, ("run_map",))
    assert load_project_config(tmp_path, create=False).run_map == "open"
    assert run_map_switches(tmp_path, ui=None, no_open=False, environ={}) == (True, True)


def test_changing_it_after_a_complete_run_is_a_saved_setting_change():
    from supervisor.controller_recovery import _saved_setting_keys

    assert "run_map" in _saved_setting_keys() and "describer" in _saved_setting_keys()


def test_the_editor_offers_it_and_saves_the_choice():
    from supervisor.config_editor import parameter_defs
    from supervisor.config_editor_updates import _replace_config_field

    rows = {row.key: row for row in parameter_defs(ProjectConfig(task="TASK.md"))}
    row = rows["run_map"]
    assert row.label == "run map" and row.value == "off" and row.help_text
    assert [option.value for option in row.options] == list(RUN_MAP_CHOICES)
    assert _replace_config_field(ProjectConfig(task="TASK.md"), "run_map", "link").run_map == "link"



@pytest.mark.parametrize(("environment", "platform", "saved", "level", "text"), [
    ({}, "darwin", "open", "ok", "Run map: starts with every run, prints its link and opens it once in the browser"),
    ({"DISPLAY": ":0"}, "linux", "open", "ok",
     "Run map: starts with every run, prints its link and opens it once in the browser"),
    ({}, "linux", "open", "ok",
     "Run map: starts with every run and prints its link; no browser is opened here (no display)"),
    ({}, "darwin", None, "info", "Run map: off"),
    ({"BELLO_UI": "0"}, "linux", "open", "info", "Run map: off (BELLO_UI turns it off)"),
    ({}, "linux", "off", "info", "Run map: off"),
    ({}, "linux", "link", "ok",
     "Run map: starts with every run and prints its link (this folder's saved run_map is link)"),
    ({"CI": "true"}, "darwin", "open", "ok",
     "Run map: starts with every run and prints its link; no browser is opened here (CI)"),
])
def test_doctor_says_what_a_run_here_does_with_its_map(monkeypatch, tmp_path, environment, platform, saved, level,
                                                       text):
    from supervisor import doctor
    from supervisor.ui import cli as ui_cli
    monkeypatch.chdir(tmp_path)
    # The browser rule reads these variables and the platform, so the machine running the test decides nothing.
    for name in ("BELLO_UI", "CI", "BROWSER", "DISPLAY", "WAYLAND_DISPLAY", "SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"):
        monkeypatch.delenv(name, raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(ui_cli.sys, "platform", platform)
    if saved is not None:
        (tmp_path / ".supervisor").mkdir()
        (tmp_path / ".supervisor" / "config.json").write_text(
            json.dumps({"run_map": saved, "run_map_default": "off"}), encoding="utf-8")
    result = doctor._run_map_result()
    assert (result.level, result.message.split(";")[0] if level == "info" else result.message) == (
        level, text.split(";")[0] if level == "info" else text)
