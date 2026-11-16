"""The run map's describer in Bello's config: the section, the one-run flag, `bello config` and validation."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from supervisor.project_config import (DescriberConfig, ProjectConfig, ProjectConfigError, _config_from_payload,
                                       changed_project_config_fields, load_project_config, save_project_config)


def test_describer_config_defaults_round_trip_and_strict_shape(tmp_path):
    assert ProjectConfig().describer == DescriberConfig(enabled=True, model=None, effort="low")
    payload = ProjectConfig().to_json_data()
    assert payload["describer"] == {"enabled": True, "model": None, "effort": "low"}
    assert _config_from_payload(payload, path=Path("c.json")).describer == DescriberConfig()
    # A config written before the describer existed has it on (the default).
    del payload["describer"]
    assert _config_from_payload(payload, path=Path("c.json")).describer.enabled is True
    own = {**payload, "describer": {"enabled": False, "model": "claude-code/claude-haiku-5-5", "effort": "medium"}}
    assert _config_from_payload(own, path=Path("c.json")).describer == DescriberConfig(False, "claude-code/claude-haiku-5-5", "medium")
    for bad in ({"enabled": "yes"}, {"model": ""}, {"model": "not a model"}, {"effort": "turbo"}, {"colour": 1}, [], "on",
                {"model": "gpt-5.5", "effort": "ultra"}):  # gpt-5.5 has no ultra
        with pytest.raises(ProjectConfigError):
            _config_from_payload({**payload, "describer": bad}, path=Path("c.json"))
    # The effort is checked against the model actually used: the runtime model when none is chosen.
    with pytest.raises(ProjectConfigError):
        _config_from_payload({**payload, "runtime_mod": "gpt-5.5", "describer": {"effort": "ultra"}}, path=Path("c.json"))
    from supervisor.schemas import BelloConfig
    assert BelloConfig(project_root="/p", task_path="T").describer == {"enabled": True, "model": None, "effort": "low"}
    with pytest.raises(ValueError):
        BelloConfig(project_root="/p", task_path="T", describer={"enabled": 1})


def test_saving_keeps_the_describer_and_names_it_as_the_changed_field(tmp_path):
    (tmp_path / "TASK.md").write_text("# Task\n")
    before = ProjectConfig(task="TASK.md")
    after = ProjectConfig(task="TASK.md", describer=DescriberConfig(enabled=False))
    save_project_config(tmp_path, after)
    assert load_project_config(tmp_path, create=False).describer == DescriberConfig(enabled=False)
    assert changed_project_config_fields(before, after) == ("describer",)


def test_the_one_run_flag_changes_the_settings_line_but_never_the_saved_describer(tmp_path):
    from supervisor.controller import BelloController
    from supervisor.main import _resolve_run_settings

    task = tmp_path / "TASK.md"
    task.write_text("# Task\n")
    project_config = ProjectConfig(task="TASK.md", runtime_mod="claude-code/claude-haiku-5-5", runtime_intelligence="low")
    assert _resolve_run_settings(project_config=project_config, describer_enabled=False).describer is False
    assert _resolve_run_settings(project_config=project_config).describer is None
    controller = BelloController(tmp_path, task_path=task, runtime_model="claude-code/claude-haiku-5-5",
                                 runtime_intelligence="low", describer=False, project_config=project_config)
    controller.initialize_state()
    assert "describer=off " in controller._runtime_settings_summary()
    saved = json.loads((tmp_path / ".supervisor" / "config.json").read_text())
    assert saved["describer"] == {"enabled": True, "model": None, "effort": "low"}
    controller.describer = None
    assert "describer=on(claude-code/claude-haiku-5-5/low) " in controller._runtime_settings_summary()
    own = ProjectConfig(task="TASK.md", describer=DescriberConfig(model="gpt-5.6-luna", effort="medium"))
    controller.project_config = own
    assert "describer=on(gpt-5.6-luna/medium) " in controller._runtime_settings_summary()


def test_bello_config_lists_the_describer_rows_and_edits_them(tmp_path, monkeypatch):
    from supervisor import config_editor as E
    from supervisor.main import cli

    config = ProjectConfig(runtime_mod="claude-code/claude-haiku-5-5", runtime_intelligence="low")
    rows = {row.key: row for row in E.parameter_defs(config, ("claude-code/claude-haiku-5-5", "claude-code/claude-sonnet-5-5"))}
    assert rows["describer_enabled"].value == "true" and rows["describer_enabled"].help_text
    assert rows["describer_mod"].value.startswith("same as runtime")
    assert rows["describer_mod"].options[0].label == "same as runtime" and rows["describer_mod"].options[0].value is None
    assert rows["describer_intelligence"].value == "low"
    assert E._option_matches_current(config, rows["describer_mod"], rows["describer_mod"].options[0])
    chosen = E._replace_config_field(config, "describer_mod", "claude-code/claude-sonnet-5-5")
    assert chosen.describer.model == "claude-code/claude-sonnet-5-5" and chosen.describer.effort == "low"
    off = E._replace_config_field(config, "describer_enabled", False)
    off_rows = [row.key for row in E.parameter_defs(off, ("claude-code/claude-haiku-5-5",))]
    assert "describer_enabled" in off_rows and "describer_mod" not in off_rows and "describer_intelligence" not in off_rows
    # Following the runtime model: a runtime change keeps the describer's effort valid for it.
    follows = E._replace_config_field(ProjectConfig(describer=DescriberConfig(effort="ultra")), "runtime_mod", "gpt-5.5")
    assert follows.describer.model is None and follows.describer.effort in {"low", "medium", "high", "xhigh"}
    # The summary printed after the editor.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("supervisor.main.run_config_editor", lambda root: off)
    output = CliRunner().invoke(cli, ["config"]).output
    assert "describer: false (runs with the run map)" in output and "describer-mod" not in output
    monkeypatch.setattr("supervisor.main.run_config_editor", lambda root: config)
    output = CliRunner().invoke(cli, ["config"]).output
    assert "describer: true (runs with the run map)" in output
    assert "describer-mod: runtime model (claude-code/claude-haiku-5-5)" in output and "describer-intelligence: low" in output


def test_validation_warns_about_the_describer_but_never_blocks(tmp_path):
    from supervisor.config_validation import ModelCatalog, validate_project_config

    config = ProjectConfig(coder_mod="claude-code/claude-sonnet-5-5", runtime_mod="claude-code/claude-sonnet-5-5",
                           completion_mod="claude-code/claude-sonnet-5-5", adversary_mod="claude-code/claude-sonnet-5-5",
                           coder_intelligence="low", runtime_intelligence="low", completion_intelligence="low",
                           adversary_intelligence="low", describer=DescriberConfig(model="claude-code/claude-nonexistent"))
    report = validate_project_config(config, ModelCatalog(discovered=True))
    issues = [issue for issue in report.issues if issue.category == "describer"]
    assert issues and all(issue.level == "warning" for issue in issues)
    assert issues[0].settings == ("describer_mod",) and "run goes on" in issues[0].message
    assert not validate_project_config(ProjectConfig(describer=DescriberConfig(enabled=False)),
                                       ModelCatalog(discovered=True)).for_setting("describer_mod")


def test_the_advisor_scripts_know_the_describer():
    from tests.test_config_advisor_060 import INSPECTOR, config, validate

    candidate = config()
    assert validate(candidate) == []
    for bad in ({"enabled": "yes"}, {"model": "no slash or known id"}, {"effort": "turbo"}, {"extra": 1}):
        assert any("describer" in error for error in validate({**candidate, "describer": {**candidate["describer"], **bad}}))
    del candidate["describer"]
    assert validate(candidate) == []
    assert INSPECTOR._normalize({}, config_exists=True)["describer"] == {"enabled": True, "model": None, "effort": "low"}
