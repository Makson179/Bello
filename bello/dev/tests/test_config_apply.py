"""`bello config --apply`: saving settings without a terminal (offline).

Discovery runs through the editor's real RuntimeClient path with the recorded Claude Code
catalog of test_config_validation_ux; Codex, Pi and ACP are fakes that are not connected.
No engine or CLI starts and no model request is made.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import threading

from click.testing import CliRunner
import pytest

from supervisor import config_editor
from supervisor.controller_recovery import RunOwner
from supervisor.main import cli
from supervisor.project_config import load_project_config, project_config_path, save_project_config
from supervisor.runtime.client import RuntimeClient
from supervisor.schemas import BelloStatus
from supervisor.state import StateStore
from tests.test_claude_sonnet55_config import Unavailable, claude
from tests.test_config_validation_ux import AUTHENTICATED, HAIKU, SONNET_55, claude_only


RUNTIME_STATE = {"status": BelloStatus.COMPLETE, "coder_thread_id": "thread-1", "generation": 3,
                 "restart_count": 1, "last_event_sequence": 17, "adversary_run_count": 2,
                 "completion_return_count": 4}


@pytest.fixture(autouse=True)
def isolated_effort_catalog(monkeypatch):
    monkeypatch.setattr(config_editor, "_model_effort_catalog", {})


@pytest.fixture
def project(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def discovery(monkeypatch, tmp_path) -> list[dict]:
    """The editor's discovery against the recorded Claude engine; records each client's options."""
    clients: list[dict] = []

    def make_client(*, cwd, **kwargs):
        clients.append(kwargs)
        engine = claude(tmp_path / "engine", AUTHENTICATED)[0]
        return RuntimeClient(cwd=cwd, backends={
            "codex": Unavailable("native Codex login required"), "pi": Unavailable("Pi dependencies are not installed"),
            "acp": Unavailable("no ACP harness is installed"), "claude-code": engine,
        }, **kwargs)

    monkeypatch.setattr(config_editor, "RuntimeClient", make_client)
    return clients


def saved(project: Path, config=None) -> str:
    """A saved Claude-only configuration with the runtime state a finished run leaves; its raw text."""
    save_project_config(project, config or claude_only())
    StateStore(project).update_bello_config(lambda current: current.model_copy(update=RUNTIME_STATE))
    return project_config_path(project).read_text(encoding="utf-8")


def apply(tmp_path: Path, payload, *options: str):
    source = tmp_path / "settings.json"  # outside the project, as the plugin skills write it
    source.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
    return CliRunner().invoke(cli, ["config", "--apply", str(source), *options])


def raw(project: Path) -> dict:
    return json.loads(project_config_path(project).read_text(encoding="utf-8"))


def test_partial_apply_changes_only_given_fields_and_keeps_runtime_state(project, discovery, tmp_path):
    before = json.loads(saved(project))

    result = apply(tmp_path, {"coder_intelligence": "medium", "async_tools": False})

    assert result.exit_code == 0, result.output
    assert f"Saved Bello config: {project_config_path(project)}" in result.output
    assert "coder-intelligence: medium" in result.output and "async-tools: false" in result.output
    after = raw(project)
    assert {key for key in after if after[key] != before.get(key)} == {"coder_intelligence", "async_tools"}
    for key in ("coder_thread_id", "generation", "restart_count", "last_event_sequence", "adversary_run_count",
                "completion_return_count"):
        assert after[key] == RUNTIME_STATE[key]
    assert after["status"] == "complete"
    # Discovery ran with the engines' state in a temporary directory, not in the project.
    assert len(discovery) == 1 and not Path(discovery[0]["state_dir"]).exists()
    assert not (project / ".supervisor" / "engines").exists()


def test_discovery_state_directory_does_not_change_the_catalog(project, discovery, tmp_path):
    elsewhere = tmp_path / "engines"
    private = config_editor.available_model_choices(project, state_dir=elsewhere)
    assert elsewhere.is_dir() and not (project / ".supervisor").exists()
    editor = config_editor.available_model_choices(project)
    assert (project / ".supervisor" / "engines").is_dir()  # the editor keeps today's location
    assert tuple(private) == tuple(editor) and private.catalog == editor.catalog


@pytest.mark.parametrize("payload", [
    {"start_over": True}, {"protected_path": []}, {"protected_path": ["tests/hidden", "other"]},
])
def test_start_over_and_protected_path_keep_their_saved_values(project, discovery, tmp_path, payload):
    before = saved(project, claude_only(protected_path=("tests/hidden",)))

    result = apply(tmp_path, {**payload, "coder_intelligence": "medium"})

    assert result.exit_code == 1, result.output
    assert "Bello config not saved" in result.output
    assert "- error [workspace] Kept from the saved configuration:" in result.output
    assert "interactive bello config editor" in result.output and "--start-over" in result.output
    assert project_config_path(project).read_text(encoding="utf-8") == before


def test_unchanged_start_over_and_protected_path_are_accepted(project, discovery, tmp_path):
    saved(project, claude_only(protected_path=("tests/hidden",)))

    result = apply(tmp_path, {"start_over": False, "protected_path": [" tests/hidden "], "coder_intelligence": "low"})

    assert result.exit_code == 0, result.output
    assert raw(project)["coder_intelligence"] == "low"
    assert load_project_config(project).protected_path == ("tests/hidden",)


@pytest.mark.parametrize("key", [
    "coder_model", "model", "fast", "task_path", "protected_paths", "completion_review_enabled",
    "cheap_runtime_enabled", "super_mod", "supervisor_model", "runtime_model", "completion_model",
    "adversary_model", "super_intelligence", "supervisor_intelligence", "max_completion_returns_per_generation",
    "status", "coder_thread_id", "nonsense",
])
def test_unknown_and_legacy_alias_keys_are_input_errors(project, discovery, tmp_path, key):
    result = apply(tmp_path, {key: "value", "coder_intelligence": "low"})

    assert result.exit_code == 2
    assert f"unknown or legacy alias keys: {key}" in result.output
    assert not (project / ".supervisor").exists() and discovery == []


@pytest.mark.parametrize("payload,named", [
    ({"multi_agent": {"enable": True}}, "multi_agent.enable"),
    ({"adversary_multi_agent": {"default": {"effort": "high"}}}, "adversary_multi_agent.default.effort"),
])
def test_unknown_nested_multi_agent_keys_are_input_errors(project, discovery, tmp_path, payload, named):
    result = apply(tmp_path, payload)

    assert result.exit_code == 2 and named in result.output and discovery == []


@pytest.mark.parametrize("payload,message", [
    ("{not json", "not valid JSON"),
    ("[1, 2]", "expected a JSON object"),
    ({"goal": "yes"}, "goal must be true or false"),
    ({"review_limit_format": "legacy"}, "review_limit_format must be 'explicit'"),
    ({"describer": {"enabled": True, "colour": "blue"}}, "describer: unknown keys colour"),
    ({"adversary": True, "max_adversary_runs": 0}, "adversary is true but max_adversary_runs is 0"),
])
def test_malformed_values_are_input_errors(project, discovery, tmp_path, payload, message):
    before = saved(project)

    result = apply(tmp_path, payload)

    assert result.exit_code == 2
    assert message in result.output
    assert project_config_path(project).read_text(encoding="utf-8") == before


def test_model_change_keeps_the_effort_the_editor_keeps_and_says_so(project, discovery, tmp_path):
    saved(project, claude_only(coder_intelligence="max"))

    result = apply(tmp_path, {"coder_mod": HAIKU})

    assert result.exit_code == 0, result.output
    # Haiku advertises no effort: the editor's rule selects 'default' and its notice names the change.
    assert f"- note: coder effort max -> default (max is not offered by {HAIKU})" in result.output
    assert raw(project)["coder_mod"] == HAIKU and raw(project)["coder_intelligence"] == "default"

    result = apply(tmp_path, {"coder_mod": SONNET_55, "coder_intelligence": "low"})

    assert result.exit_code == 0, result.output
    assert "- note:" not in result.output  # an effort the input names is not changed by Bello
    assert raw(project)["coder_intelligence"] == "low"


def test_an_unchanged_model_keeps_its_saved_effort(project, discovery, tmp_path):
    before = saved(project, claude_only(coder_intelligence="ultra"))

    result = apply(tmp_path, {"coder_mod": SONNET_55})

    # Only a model change lowers an effort; an unusable saved effort is reported, never replaced.
    assert result.exit_code == 1, result.output
    assert "- error [effort] Effort not advertised: 'ultra'" in result.output
    assert project_config_path(project).read_text(encoding="utf-8") == before


def test_adversary_switch_and_run_count_follow_the_editor(project, discovery, tmp_path):
    saved(project)
    assert raw(project)["max_adversary_runs"] == 0

    result = apply(tmp_path, {"adversary": True, "adversary_mod": SONNET_55, "adversary_intelligence": "high"})
    assert result.exit_code == 0, result.output
    assert (raw(project)["adversary"], raw(project)["max_adversary_runs"]) == (True, 1)

    assert apply(tmp_path, {"max_adversary_runs": 3}).exit_code == 0
    assert (raw(project)["adversary"], raw(project)["max_adversary_runs"]) == (True, 3)

    assert apply(tmp_path, {"max_adversary_runs": 0}).exit_code == 0
    assert (raw(project)["adversary"], raw(project)["max_adversary_runs"]) == (False, 0)


def test_nested_sections_merge_field_by_field(project, discovery, tmp_path):
    saved(project, claude_only(api_fallback={"describer": "anthropic/claude-haiku-4-5"}))

    result = apply(tmp_path, {
        "no_need_for_context": {"enabled": True, "retain_percent": 10},
        "describer": {"enabled": False},
        "multi_agent": {"allowed": {SONNET_55: ["low", "medium"]}, "default": {"model": SONNET_55}},
        "api_fallback": {"describer": None},
    })

    assert result.exit_code == 0, result.output
    config = load_project_config(project)
    assert config.no_need_for_context.to_json_data() == {"enabled": True, "threshold_tokens": 244800,
                                                         "retain_percent": 10}
    assert (config.describer.enabled, config.describer.model, config.describer.effort) == (False, None, "medium")
    assert config.multi_agent.allowed == {SONNET_55: ("low", "medium")}
    assert (config.multi_agent.default.model, config.multi_agent.default.intelligence) == (SONNET_55, "medium")
    assert f"multi-agent default effort high -> medium (high is not allowed for {SONNET_55})" in result.output
    assert config.api_fallback == {}

    # A warning is printed and does not block the save.
    result = apply(tmp_path, {"api_fallback": {"describer": "anthropic/claude-haiku-4-5"}})
    assert result.exit_code == 0, result.output
    assert "- warning [fallback] API fallback on a role not on ACP:" in result.output
    assert load_project_config(project).api_fallback == {"describer": "anthropic/claude-haiku-4-5"}


@pytest.mark.parametrize("payload,title", [
    ({"coder_intelligence": "ultra"}, "Effort not advertised"),
    ({"coder_mod": "claude-code/claude-opus-9"}, "Saved model unavailable"),
    ({"runtime_mod": "openai-codex/gpt-6.2-sol"}, "Saved model unavailable"),
])
def test_invalid_model_or_effort_for_the_live_catalog_is_refused(project, discovery, tmp_path, payload, title):
    before = saved(project)

    result = apply(tmp_path, payload)

    assert result.exit_code == 1, result.output
    assert result.output.startswith("Bello config not saved:")
    assert f"] {title}:" in result.output and "- error [" in result.output
    assert project_config_path(project).read_text(encoding="utf-8") == before


def test_a_saved_model_that_codex_hides_stays_valid(project, monkeypatch, tmp_path):
    class Codex:
        async def request(self, method, params, timeout=30):
            return {"data": [{"id": name, "provider": "openai-codex", "qualifiedId": f"openai-codex/{name}", "hidden": hidden,
                              "supportedEfforts": ["low", "high"]} for name, hidden in (("gpt-6-luna", False), ("gpt-reserve", True))]}

        async def stop(self):
            pass

    away = Unavailable("not connected")
    monkeypatch.setattr(config_editor, "RuntimeClient", lambda *, cwd, **kwargs: RuntimeClient(
        cwd=cwd, backends={"codex": Codex(), "pi": away, "acp": away, "claude-code": away}, **kwargs))
    reserve, luna = "openai-codex/gpt-reserve", "openai-codex/gpt-6-luna"
    saved(project, claude_only(coder_mod=reserve, coder_intelligence="high", runtime_mod=luna, runtime_intelligence="low"))

    # Another setting is saved beside it, and an effort it does not list is still refused.
    result = apply(tmp_path, {"runtime_intelligence": "high"})
    assert result.exit_code == 0, result.output
    assert raw(project)["coder_mod"] == reserve and raw(project)["runtime_intelligence"] == "high"
    refused = apply(tmp_path, {"coder_intelligence": "xhigh"})
    assert refused.exit_code == 1 and "Effort not advertised" in refused.output


def test_failed_discovery_refuses_to_save(project, monkeypatch, tmp_path):
    before = saved(project)

    def broken(**_kwargs):
        raise RuntimeError("socket failure with private payload")

    monkeypatch.setattr(config_editor, "RuntimeClient", broken)
    result = apply(tmp_path, {"coder_intelligence": "low"})

    assert result.exit_code == 1, result.output
    assert "Model catalog not verified" in result.output
    assert "cannot be validated against the live catalog" in result.output and "private payload" not in result.output
    assert project_config_path(project).read_text(encoding="utf-8") == before


def test_check_validates_and_writes_nothing(project, discovery, tmp_path):
    result = apply(tmp_path, claude_only().to_json_data(), "--check")

    assert result.exit_code == 0, result.output
    assert result.output.startswith("Bello config is valid (not saved):")
    assert not (project / ".supervisor").exists()

    before = saved(project)
    result = apply(tmp_path, {"coder_intelligence": "low"}, "--check")
    assert result.exit_code == 0 and "coder-intelligence: low" in result.output
    assert project_config_path(project).read_text(encoding="utf-8") == before

    result = apply(tmp_path, {"coder_intelligence": "ultra"}, "--check")
    assert result.exit_code == 1 and "Effort not advertised" in result.output


def test_check_requires_apply(project):
    result = CliRunner().invoke(cli, ["config", "--check"])

    assert result.exit_code == 2 and "--check requires --apply" in result.output


def test_active_run_is_refused_before_discovery(project, discovery, tmp_path):
    before = saved(project)
    owned, release = threading.Event(), threading.Event()

    def run():  # another execution context, as a run's controller holds the project
        with RunOwner(project):
            owned.set()
            release.wait(10)

    holder = threading.Thread(target=run)
    holder.start()
    try:
        assert owned.wait(10)
        result = apply(tmp_path, {"coder_intelligence": "low"})
    finally:
        release.set()
        holder.join(10)

    assert result.exit_code == 1, result.output
    assert "- error [run] Bello run active:" in result.output and "after that run finishes" in result.output
    assert discovery == []
    assert project_config_path(project).read_text(encoding="utf-8") == before


def test_apply_reads_stdin(project, discovery):
    saved(project)

    result = CliRunner().invoke(cli, ["config", "--apply", "-"], input=json.dumps({"coder_intelligence": "low"}))

    assert result.exit_code == 0, result.output
    assert raw(project)["coder_intelligence"] == "low"


def test_apply_reads_a_file_with_a_byte_order_mark(project, discovery, tmp_path):
    saved(project)

    result = apply(tmp_path, "\ufeff" + json.dumps({"coder_intelligence": "low"}))

    assert result.exit_code == 0, result.output
    assert raw(project)["coder_intelligence"] == "low"


def test_plain_config_without_a_terminal_creates_nothing(project):
    result = CliRunner().invoke(cli, ["config"])

    assert result.exit_code == 1
    assert "requires an interactive terminal" in result.output and "bello config --apply" in result.output
    assert not (project / ".supervisor").exists()


def test_apply_creates_the_editor_scaffold_only_after_validation(project, discovery, tmp_path):
    result = apply(tmp_path, {**claude_only().to_json_data(), "coder_mod": "claude-code/claude-opus-9"})
    assert result.exit_code == 1, result.output
    assert not (project / ".supervisor").exists()

    result = apply(tmp_path, claude_only().to_json_data())

    assert result.exit_code == 0, result.output
    assert "Saved Bello config" in result.output
    # The same files and settings as the editor's first load and save, plus the ownership lock.
    editor = tmp_path / "editor"
    editor.mkdir()
    save_project_config(editor, claude_only())
    assert load_project_config(project, create=False) == load_project_config(editor, create=False)
    assert set(os.listdir(project / ".supervisor")) == {*os.listdir(editor / ".supervisor"), "controller"}


def test_unchanged_input_writes_nothing(project, discovery, tmp_path):
    before = saved(project)

    result = apply(tmp_path, {"coder_mod": SONNET_55})

    assert result.exit_code == 0, result.output
    assert result.output.startswith("Bello config unchanged:")
    assert project_config_path(project).read_text(encoding="utf-8") == before
    assert not (project / ".supervisor" / "controller").exists()



def test_the_run_map_setting_is_applied_and_checked(project, discovery, tmp_path):
    saved(project)
    result = apply(tmp_path, {"run_map": "link"})
    assert result.exit_code == 0, result.output
    assert "run-map: link" in result.output and raw(project)["run_map"] == "link"
    assert load_project_config(project, create=False).run_map == "link"
    refused = apply(tmp_path, {"run_map": "sometimes"})
    assert refused.exit_code != 0 and "run_map must be one of: open, link, off" in refused.output
    assert raw(project)["run_map"] == "link"
