from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from supervisor import subscription_defaults as defaults
from supervisor.approval_triage import (
    CLAUDE_CODE_TRIAGE_MODEL,
    DEFAULT_TRIAGE_MODEL,
    default_triage_model,
    runtime_triage_config_from_env,
)
from supervisor.main import cli
from supervisor.project_config import (
    DEFAULT_MODEL,
    LEGACY_DEFAULT_MODEL,
    ProjectConfig,
    load_project_config,
    project_config_path,
)
from supervisor.runtime import subscriptions
from supervisor.runtime.subscriptions import SubscriptionStatus

SONNET, HAIKU = defaults.CLAUDE_SONNET, defaults.CLAUDE_HAIKU


def _statuses(codex: str, claude: str, *, codex_fetched: bool = False) -> dict[str, SubscriptionStatus]:
    return {"openai-codex": SubscriptionStatus("openai-codex", codex, plan="plus" if codex == "signed-in" else None,
                                               fetched_on_first_use=codex_fetched),
            "claude-code": SubscriptionStatus("claude-code", claude, plan="max" if claude == "signed-in" else None)}


def _signed_in(monkeypatch, codex: str, claude: str, *, codex_fetched: bool = False) -> list[str]:
    """Replace the official CLIs' answers; returns the log of checks made."""
    asked: list[str] = []
    answers = _statuses(codex, claude, codex_fetched=codex_fetched)

    def check(provider):
        def ask(**_kwargs):
            asked.append(provider)
            return answers[provider]
        return ask

    monkeypatch.setattr(subscriptions, "CHECKS", {provider: check(provider) for provider in answers})
    return asked


def _save(root: Path, payload: dict) -> None:
    path = project_config_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"review_limit_format": "explicit", **payload}), encoding="utf-8")


# --- what the project leaves to Bello ---

def test_a_project_without_saved_settings_leaves_every_role_and_pool(tmp_path):
    unset = defaults.unset_settings(tmp_path)

    assert unset.models == {"coder", "revision_coder", "runtime", "completion", "adversary"}
    assert unset.efforts == unset.models
    assert set(unset.pools) == set(defaults.POOLS)


def test_saved_keys_and_flags_are_the_users_and_legacy_names_count(tmp_path):
    _save(tmp_path, {"model": "openai-codex/gpt-6.2-sol", "coder_intelligence": "high",
                     "multi_agent": {"enabled": True, "default": {"model": "gpt-6-luna"}}})

    unset = defaults.unset_settings(tmp_path, models={"adversary": "pi/made-up-model"}, efforts={"runtime": "low"})

    # "model" names the coder, runtime and completion models; the revision coder follows the saved coder.
    assert unset.models == set()
    assert unset.efforts == {"completion", "adversary"}
    assert unset.pools == {"multi_agent": {"allowed"}, "completion_multi_agent": {"default", "allowed"},
                           "adversary_multi_agent": {"default", "allowed"}}


def test_only_roles_the_run_starts_ask_for_a_check(tmp_path):
    config = ProjectConfig()
    every_role = defaults.unset_settings(tmp_path, models={"coder": "pi/a", "runtime": "pi/b"})

    assert defaults.needs_models(every_role, config) is False  # completion, adversary and pools are off
    assert defaults.needs_models(every_role, config, completion=True) is True
    assert defaults.needs_models(defaults.unset_settings(tmp_path, models={"coder": "pi/a"}), config) is True
    assert defaults.needs_models(defaults.unset_settings(tmp_path, models={"coder": "pi/a"}), config,
                                 runtime=False) is False


# --- which subscription ---

@pytest.mark.parametrize(("codex", "claude", "source"), [
    ("signed-in", "signed-in", "codex"),
    ("signed-in", "not-signed-in", "codex"),
    ("unknown", "signed-in", "unknown"),
    ("not-signed-in", "signed-in", "claude-code"),
    ("not-installed", "signed-in", "claude-code"),
    ("not-signed-in", "unknown", "unknown"),
    ("not-signed-in", "not-signed-in", None),
    ("not-installed", "not-installed", None),
])
def test_choose(codex, claude, source):
    assert defaults.choose(_statuses(codex, claude)) == source


def test_neither_signed_in_names_both_sign_in_commands_and_an_explicit_api_route(monkeypatch):
    _signed_in(monkeypatch, "not-signed-in", "not-installed")

    with pytest.raises(defaults.NoSubscriptionSignedIn) as raised:
        defaults.decide()

    text = str(raised.value)
    assert "Codex: not signed in. Sign in with: bello runtime login openai-codex" in text
    assert "Claude Code: not installed yet. Sign in with: bello runtime login claude-code" in text
    assert "API provider is used only when you choose its models yourself" in text


def test_codex_without_its_helper_is_asked_after_the_helper_a_run_needs_anyway_is_prepared(monkeypatch):
    asked = _signed_in(monkeypatch, "not-installed", "not-signed-in", codex_fetched=True)
    prepared = []

    decision = defaults.decide(prepare_codex=lambda: prepared.append(True),
                               codex_status=lambda: SubscriptionStatus("openai-codex", "signed-in", plan="pro"))

    assert prepared == [True]
    assert decision.source == "codex"
    assert sorted(asked) == ["claude-code", "openai-codex"]


def test_the_helper_is_not_prepared_when_claude_code_is_signed_in(monkeypatch):
    _signed_in(monkeypatch, "not-installed", "signed-in", codex_fetched=True)

    decision = defaults.decide(prepare_codex=lambda: pytest.fail("no download when Claude Code is signed in"))

    assert decision.source == "claude-code"


def test_a_failed_helper_download_reads_unknown_and_changes_nothing(monkeypatch):
    _signed_in(monkeypatch, "not-installed", "not-signed-in", codex_fetched=True)

    def broken():
        raise OSError("offline")

    assert defaults.decide(prepare_codex=broken).source == "unknown"


# --- the models ---

def test_claude_code_models_fill_only_what_the_project_leaves(tmp_path):
    _save(tmp_path, {"coder_mod": "claude-code/claude-opus-5-5", "coder_intelligence": "high",
                     "runtime_intelligence": "medium"})
    config = load_project_config(tmp_path, create=False)

    chosen = defaults.with_defaults(config, defaults.unset_settings(tmp_path), "claude-code")

    assert (chosen.coder_mod, chosen.coder_intelligence) == ("claude-code/claude-opus-5-5", "high")
    # The revision coder follows the saved coder, as before.
    assert (chosen.revision_coder_mod, chosen.revision_coder_intelligence) == ("claude-code/claude-opus-5-5", "high")
    assert (chosen.runtime_mod, chosen.runtime_intelligence) == (HAIKU, "medium")
    assert (chosen.completion_mod, chosen.completion_intelligence) == (HAIKU, "medium")
    assert (chosen.adversary_mod, chosen.adversary_intelligence) == (HAIKU, "medium")
    assert chosen.multi_agent.default.model == HAIKU
    assert set(chosen.multi_agent.allowed) == {HAIKU, SONNET}
    assert chosen.multi_agent.enabled is False


def test_a_fresh_claude_code_project_gets_the_whole_profile(tmp_path):
    chosen = defaults.with_defaults(ProjectConfig(), defaults.unset_settings(tmp_path), "claude-code")

    assert [(getattr(chosen, f"{role}_mod"), getattr(chosen, f"{role}_intelligence"))
            for role in ("coder", "revision_coder", "runtime", "completion", "adversary")] == [
        (SONNET, "medium"), (SONNET, "medium"), (HAIKU, "low"), (HAIKU, "medium"), (HAIKU, "medium")]
    # The describer and cheap triage follow the runtime supervisor to Claude Code.
    assert chosen.describer.effective_model(chosen.runtime_mod) == "claude-code/claude-sonnet-5-5"
    assert default_triage_model(chosen.runtime_mod, (chosen.coder_mod, chosen.runtime_mod)) == HAIKU
    # Never an API (Pi) route.
    models = [chosen.coder_mod, chosen.revision_coder_mod, chosen.runtime_mod, chosen.completion_mod,
              chosen.adversary_mod, *chosen.multi_agent.allowed]
    assert all(model.startswith("claude-code/") for model in models)


@pytest.mark.parametrize("source", ["codex", "unknown", None])
def test_codex_or_unknown_keeps_todays_defaults(tmp_path, source):
    assert defaults.with_defaults(ProjectConfig(), defaults.unset_settings(tmp_path), source) == ProjectConfig()


def test_header_lines(tmp_path):
    unset = defaults.unset_settings(tmp_path)
    claude = defaults.Decision("claude-code", _statuses("not-signed-in", "signed-in"))
    line = defaults.header_line(claude, defaults.with_defaults(ProjectConfig(), unset, "claude-code"), unset)

    assert line.startswith("models: Claude Code, from your Claude Code sign-in (max), because Codex is not signed in:")
    assert f"coder {SONNET} (medium)" in line and f"runtime supervisor {HAIKU} (low)" in line
    codex = defaults.Decision("codex", _statuses("signed-in", "unknown"))
    assert defaults.header_line(codex, ProjectConfig(), unset) == (
        "models: Bello's Codex defaults, from your Codex sign-in (plus)")
    assert defaults.header_line(codex, ProjectConfig(), defaults.UnsetSettings()) is None


def test_decision_survives_the_trip_to_the_watchdog_worker():
    decision = defaults.Decision("claude-code", _statuses("not-installed", "signed-in"))

    again = defaults.decision_from_env({defaults.DECISION_ENV: decision.to_env()})

    assert again.source == "claude-code"
    assert again.statuses["claude-code"].plan == "max"
    assert defaults.decision_from_env({defaults.DECISION_ENV: "{broken"}) is None


# --- cheap triage ---

def test_cheap_triage_follows_a_claude_code_runtime_only_without_codex_roles(monkeypatch):
    for name in ("BELLO_RUNTIME_TRIAGE_MODEL", "BELLO_RUNTIME_TRIAGE_EFFORT"):
        monkeypatch.delenv(name, raising=False)

    assert default_triage_model(HAIKU, (SONNET, HAIKU)) == CLAUDE_CODE_TRIAGE_MODEL
    assert default_triage_model(HAIKU, (DEFAULT_MODEL, HAIKU)) == DEFAULT_TRIAGE_MODEL
    assert default_triage_model(DEFAULT_MODEL, (SONNET,)) == DEFAULT_TRIAGE_MODEL
    assert default_triage_model() == DEFAULT_TRIAGE_MODEL
    claude = runtime_triage_config_from_env(runtime_model=HAIKU, run_models=(SONNET,))
    assert (claude.model, claude.effort) == (CLAUDE_CODE_TRIAGE_MODEL, None)
    monkeypatch.setenv("BELLO_RUNTIME_TRIAGE_MODEL", "openai-codex/gpt-6-luna")
    assert runtime_triage_config_from_env(runtime_model=HAIKU, run_models=(SONNET,)).model == "openai-codex/gpt-6-luna"


# --- the run ---

@pytest.fixture
def project(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("supervisor.main._startup_update_gate", lambda: None)
    (tmp_path / "task.md").write_text("Create hello.txt containing one made-up line.\n", encoding="utf-8")
    runs = []

    async def fake_run_bello(settings):
        runs.append(settings)
        return 0

    monkeypatch.setattr("supervisor.main._run_bello", fake_run_bello)
    return tmp_path, runs


def _saved_models_of(config: ProjectConfig) -> tuple:
    return tuple((getattr(config, f"{role}_mod"), getattr(config, f"{role}_intelligence"))
                 for role in ("coder", "revision_coder", "runtime", "completion", "adversary")) + (
        config.multi_agent.default, config.multi_agent.allowed)


def _saved_models(root: Path) -> tuple:
    return _saved_models_of(load_project_config(root, create=False))


def _run(*args: str):
    return CliRunner().invoke(cli, ["--task", "task.md", "--no-auto-recover", *args])


def test_claude_only_fresh_project_runs_on_claude_code_and_saves_the_models(monkeypatch, project):
    root, runs = project
    _signed_in(monkeypatch, "not-signed-in", "signed-in")

    result = _run()

    assert result.exit_code == 0, result.output
    assert "[SYSTEM] models: Claude Code, from your Claude Code sign-in (max), because Codex is not signed in" \
        in result.output
    settings = runs[0]
    assert (settings.coder_model, settings.coder_intelligence) == (SONNET, "medium")
    assert (settings.runtime_model, settings.runtime_intelligence) == (HAIKU, "low")
    assert settings.project_config.completion_mod == HAIKU
    saved = load_project_config(root, create=False)
    assert (saved.coder_mod, saved.runtime_mod, saved.adversary_mod) == (SONNET, HAIKU, HAIKU)


def test_codex_signed_in_keeps_todays_defaults(monkeypatch, project):
    root, runs = project
    asked = _signed_in(monkeypatch, "signed-in", "signed-in")

    result = _run()

    assert result.exit_code == 0, result.output
    assert "[SYSTEM] models: Bello's Codex defaults, from your Codex sign-in (plus)" in result.output
    assert (runs[0].coder_model, runs[0].runtime_model, runs[0].coder_intelligence) == (
        DEFAULT_MODEL, DEFAULT_MODEL, "xhigh")
    assert _saved_models(root) == _saved_models_of(ProjectConfig())
    assert "openai-codex" in asked


def test_unknown_behaves_as_before(monkeypatch, project):
    root, runs = project
    _signed_in(monkeypatch, "unknown", "signed-in")

    result = _run()

    assert result.exit_code == 0, result.output
    assert runs[0].coder_model == DEFAULT_MODEL
    assert _saved_models(root) == _saved_models_of(ProjectConfig())


def test_neither_signed_in_stops_before_anything_is_created(monkeypatch, project):
    root, runs = project
    _signed_in(monkeypatch, "not-signed-in", "not-signed-in")

    result = _run()

    assert result.exit_code == 2
    assert "Bello found no signed-in subscription to run this task with" in result.output
    assert "bello runtime login openai-codex" in result.output and "bello runtime login claude-code" in result.output
    assert runs == []
    assert not (root / ".supervisor").exists()


def test_explicit_flags_and_saved_settings_win_and_are_not_rewritten(monkeypatch, project):
    root, runs = project
    _signed_in(monkeypatch, "not-signed-in", "signed-in")

    result = _run("--coder-mod", "claude-code/claude-opus-5-5", "--coder-intelligence", "high")

    assert result.exit_code == 0, result.output
    assert (runs[0].coder_model, runs[0].coder_intelligence) == ("claude-code/claude-opus-5-5", "high")
    assert runs[0].runtime_model == HAIKU
    saved_before = project_config_path(root).read_bytes()
    # A saved configuration that names every role is never checked or changed.
    asked = _signed_in(monkeypatch, "not-signed-in", "not-signed-in")
    result = _run("--start-over")
    assert result.exit_code == 0, result.output
    assert asked == []
    assert project_config_path(root).read_bytes() == saved_before
    assert runs[1].coder_model == SONNET  # the saved model; the flag was for one run


def test_a_saved_partial_configuration_keeps_its_models(monkeypatch, project):
    root, runs = project
    _save(root, {"coder_mod": "openai-codex/gpt-6.2-sol", "runtime_mod": "openai-codex/gpt-6-luna"})
    _signed_in(monkeypatch, "not-signed-in", "signed-in")

    result = _run()

    assert result.exit_code == 0, result.output
    assert (runs[0].coder_model, runs[0].runtime_model) == ("openai-codex/gpt-6.2-sol", "openai-codex/gpt-6-luna")
    # Roles it leaves (completion, adversary) get Claude Code models; the run saves them with the rest.
    assert runs[0].project_config.completion_mod == HAIKU
    assert runs[0].completion_model == HAIKU


def test_a_resumed_run_keeps_the_models_it_started_with(monkeypatch, project):
    root, runs = project
    _signed_in(monkeypatch, "not-signed-in", "signed-in")
    assert _run().exit_code == 0
    (root / ".supervisor" / "controller").mkdir(parents=True, exist_ok=True)
    (root / ".supervisor" / "controller" / "run.json").write_text("{}", encoding="utf-8")
    # Codex is signed in by now: the interrupted run still continues on the models it started with.
    asked = _signed_in(monkeypatch, "signed-in", "signed-in")

    result = _run()

    assert result.exit_code == 0, result.output
    assert asked == []
    assert (runs[1].coder_model, runs[1].runtime_model) == (SONNET, HAIKU)


def test_the_describer_follows_the_chosen_runtime(monkeypatch, project):
    root, runs = project
    _signed_in(monkeypatch, "not-signed-in", "signed-in")
    started = {}
    monkeypatch.setattr("supervisor.ui.cli.start_with_run", lambda _root: object())
    monkeypatch.setattr("supervisor.ui.cli.stop_with_run", lambda _process: None)
    monkeypatch.setattr("supervisor.describer.start_with_run",
                        lambda _root, **kwargs: started.update(kwargs) or None)

    result = _run("--ui")

    assert result.exit_code == 0, result.output
    assert started["runtime_model"] == HAIKU


def test_the_editors_first_configuration_takes_the_signed_in_subscription(monkeypatch, tmp_path):
    _signed_in(monkeypatch, "not-installed", "signed-in")

    chosen = defaults.initial_project_config(tmp_path, ProjectConfig())

    assert chosen.coder_mod == SONNET
    _save(tmp_path, {"coder_mod": "openai-codex/gpt-6.2-sol"})
    saved = load_project_config(tmp_path, create=False)
    assert defaults.initial_project_config(tmp_path, saved) is saved
    _signed_in(monkeypatch, "not-signed-in", "not-signed-in")
    assert defaults.initial_project_config(tmp_path / "other", ProjectConfig()) == ProjectConfig()
    assert LEGACY_DEFAULT_MODEL == load_project_config(tmp_path, create=False).completion_mod
