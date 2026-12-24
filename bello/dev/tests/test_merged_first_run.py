"""A first run and its resume with the run map asked for (--ui), the task given as text and Claude Code
as the only signed-in subscription: every role, cheap triage and the map's describer on Claude Code.

The run itself (`_run_bello`), the map server and the describer process are replaced; the sign-in
answers are made up.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from click.testing import CliRunner
import pytest

from supervisor import subscription_defaults as defaults
from supervisor.approval_triage import runtime_triage_config_from_env
from supervisor.describer import resolve_settings
from supervisor.main import cli
from supervisor.project_config import CLAUDE_CODE_DESCRIBER, load_project_config
from supervisor.runtime import subscriptions
from supervisor.runtime.subscriptions import SubscriptionStatus
from supervisor.task_text import TASK_TEXT_DIR

TASK = "create hello.txt containing the line hi"
SONNET, HAIKU = defaults.CLAUDE_SONNET, defaults.CLAUDE_HAIKU


@pytest.fixture
def first_run(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("BELLO_UI")  # tests/conftest.py turns the map off for the other tests
    monkeypatch.delenv("BELLO_RUNTIME_TRIAGE_MODEL", raising=False)  # cheap triage follows the runtime supervisor
    monkeypatch.setattr("supervisor.main._startup_update_gate", lambda: None)
    answers = {"openai-codex": SubscriptionStatus("openai-codex", "not-signed-in"),
               "claude-code": SubscriptionStatus("claude-code", "signed-in", plan="max")}
    asked: list[str] = []
    monkeypatch.setattr(subscriptions, "CHECKS", {
        provider: (lambda provider=provider: lambda **_kwargs: asked.append(provider) or answers[provider])()
        for provider in answers})
    maps: list[Path] = []
    describers: list[dict] = []
    runs: list[tuple] = []

    def start_map(root):
        maps.append(root)
        os.environ["BELLO_UI_URL"] = "http://127.0.0.1:9/#t=made-up"
        return object()

    monkeypatch.setattr("supervisor.ui.cli.start_with_run", start_map)
    monkeypatch.setattr("supervisor.ui.cli.stop_with_run", lambda _process: None)
    monkeypatch.setattr("supervisor.ui.cli.browser_unavailable", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("supervisor.describer.start_with_run",
                        lambda _root, **kwargs: describers.append(kwargs) or None)

    async def fake_run_bello(settings):
        runs.append((settings, os.environ.get("BELLO_UI_OPEN")))
        return 0

    monkeypatch.setattr("supervisor.main._run_bello", fake_run_bello)
    return tmp_path, asked, maps, describers, runs


def _bello(*args: str):
    return CliRunner().invoke(cli, [*args, "--no-auto-recover"])


def test_a_first_run_from_text_runs_every_role_and_the_describer_on_claude_code(first_run):
    root, asked, maps, describers, runs = first_run

    result = _bello(TASK, "--ui")

    assert result.exit_code == 0, result.output
    assert "[SYSTEM] models: Claude Code, from your Claude Code sign-in (max), because Codex is not signed in" \
        in result.output
    assert asked and set(asked) <= {"openai-codex", "claude-code"}
    settings, open_wanted = runs[0]
    assert (settings.coder_model, settings.runtime_model, settings.completion_model, settings.adversary_model) == (
        SONNET, HAIKU, HAIKU, HAIKU)
    # The task is kept in Bello's state folder; the project gets no task file.
    task = Path(settings.task_path)
    assert task.parent == root / TASK_TEXT_DIR and task.read_text(encoding="utf-8") == TASK + "\n"
    assert sorted(path.name for path in root.iterdir()) == [".supervisor"]
    assert load_project_config(root, create=False).task is None
    # The map started with the run and asked to be opened once the run starts; the describer follows the
    # runtime supervisor to Claude Code, as cheap triage does.
    assert maps == [root] and open_wanted == "1"
    assert describers[0]["runtime_model"] == HAIKU
    assert resolve_settings(root, runtime_model=describers[0]["runtime_model"]).model == CLAUDE_CODE_DESCRIBER
    assert runtime_triage_config_from_env(runtime_model=settings.runtime_model,
                                          run_models=(settings.coder_model, settings.runtime_model)).model == HAIKU


def test_its_resume_keeps_the_text_the_models_and_the_map(first_run):
    root, asked, maps, describers, runs = first_run
    assert _bello(TASK, "--ui").exit_code == 0
    task = runs[0][0].task_path
    # An interrupted run leaves its record; a plain `bello` resumes it.
    record = root / ".supervisor" / "controller" / "run.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"task_path": str(task)}), encoding="utf-8")
    asked.clear()

    result = _bello("--ui")

    assert result.exit_code == 0, result.output
    assert asked == []  # a resumed run keeps its models: no sign-in check
    settings, open_wanted = runs[1]
    assert Path(settings.task_path) == Path(task)
    assert (settings.coder_model, settings.runtime_model) == (SONNET, HAIKU)
    assert maps == [root, root] and open_wanted == "1"
    # No model was picked this time: the describer reads the saved runtime supervisor.
    assert describers[1]["runtime_model"] is None
    assert resolve_settings(root, runtime_model=None).model == CLAUDE_CODE_DESCRIBER


def test_the_plugins_task_text_option_is_the_same_task_as_text_in_the_command(first_run):
    root, asked, maps, describers, runs = first_run

    assert _bello("--task-text", TASK).exit_code == 0
    assert _bello(TASK, "--start-over").exit_code == 0

    assert runs[0][0].task_path == runs[1][0].task_path
    assert sorted(path.name for path in (root / TASK_TEXT_DIR).iterdir()) == [Path(runs[0][0].task_path).name]


def test_a_run_without_the_map_starts_no_describer(first_run):
    root, asked, maps, describers, runs = first_run

    result = _bello(TASK)

    assert result.exit_code == 0, result.output
    assert maps == [] and describers == [] and runs[0][1] is None
    assert runs[0][0].coder_model == SONNET
