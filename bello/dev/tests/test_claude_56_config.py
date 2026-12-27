"""Opus 5.6 and Sonnet 5.6 on the subscription route, and Bello's own Claude models next to them.

The fixture contains the model rows official Claude Code 2.1.358 gave Bello's list read
(claude-agent-sdk 0.2.205) on 2026-12-26 in an empty, signed-out CLAUDE_CONFIG_DIR, with no prompt
and no model request. Without the two rows Bello asks for (``claude._PREVIOUS_MODELS``) that answer
ends after the five aliases. These offline tests replay the rows; they are not a claim about an
account's entitlement or live generation, and no static model is inserted into production.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from supervisor import config_editor
from supervisor.appserver import AppServerError
from supervisor.approval_triage import CLAUDE_CODE_TRIAGE_MODEL
from supervisor.config_validation import validate_project_config
from supervisor.controller import _selected_model_availability
from supervisor.project_config import CLAUDE_CODE_DESCRIBER, ProjectConfig, load_project_config, save_project_config
from supervisor.runtime import claude as claude_runtime
from supervisor.runtime.models import NO_EFFORT
from supervisor.subscription_defaults import (
    CLAUDE_CODE_PROFILES,
    CLAUDE_CODE_SUBAGENT_ALLOWED,
    CLAUDE_CODE_SUBAGENT_DEFAULT,
)
from tests.test_claude_haiku55_config import HAIKU_55_CLI_MODELS
from tests.test_claude_sonnet55_config import (
    advisor_config,
    advisor_module,
    choose,
    claude,
    editor_runtime,  # noqa: F401 - shared offline discovery fixture
    isolated_effort_catalog,  # noqa: F401 - shared autouse fixture
    project_root,
    queries,
    runtime_catalog,
)


CLI_MODELS = json.loads(
    (Path(__file__).parent / "fixtures" / "claude_code_2_1_358_models.json").read_text(encoding="utf-8")
)
EFFORTS = ["low", "medium", "high", "xhigh", "max"]
MODELS_56 = {"opus": "claude-opus-5-6", "sonnet": "claude-sonnet-5-6"}


async def test_catalog_lists_both_56_models_their_aliases_and_efforts(tmp_path):
    engine, factory, _ = claude(tmp_path, CLI_MODELS)
    try:
        by_id = {entry["id"]: entry for entry in (await engine.request("model/list", {}))["data"]}
        for family, model in MODELS_56.items():
            for identifier, alias in ((model, False), (family, True)):
                entry = by_id[identifier]
                assert (entry["qualifiedId"], entry["resolvedModel"], entry["alias"]) == (
                    f"claude-code/{identifier}", model, alias)
                assert entry["supportedEfforts"] == EFFORTS
            for effort in EFFORTS:
                result = await engine.request(
                    "model/validate", {"provider": "claude-code", "model": model, "effort": effort})
                assert result["valid"] is True
        assert by_id["default"]["resolvedModel"] == "claude-opus-5-6"
        assert queries(factory) == []
    finally:
        await engine.stop()


async def test_a_fresh_sign_in_still_lists_every_claude_model_bello_picks_itself(tmp_path):
    picked = {*CLAUDE_CODE_PROFILES.values(),
              (CLAUDE_CODE_SUBAGENT_DEFAULT.model, CLAUDE_CODE_SUBAGENT_DEFAULT.intelligence),
              *((model, effort) for model, efforts in CLAUDE_CODE_SUBAGENT_ALLOWED.items() for effort in efforts),
              (CLAUDE_CODE_DESCRIBER, "medium"), (CLAUDE_CODE_TRIAGE_MODEL, "low")}
    listed = {row["qualifiedId"]: row for row in (await runtime_catalog(tmp_path / "with", CLI_MODELS))["data"]}
    for model, effort in picked:
        assert effort in listed[model]["supportedEfforts"], model

    # Why Bello asks for the previous models: the CLI's own rows leave out the default coder.
    own = [row for row in CLI_MODELS if row["value"] not in claude_runtime._PREVIOUS_MODELS]
    without = {row["qualifiedId"] for row in (await runtime_catalog(tmp_path / "without", own))["data"]}
    assert CLAUDE_CODE_PROFILES["coder"][0] not in without


async def test_only_the_list_read_asks_for_the_previous_models(tmp_path):
    engine, factory, _ = claude(tmp_path, CLI_MODELS)
    try:
        await engine.request("model/list", {})
        settings = json.loads(factory.clients[-1].options.settings)
        assert settings["modelPicker"] == {"options": [{"model": "claude-opus-5-5"}, {"model": "claude-sonnet-5-5"}]}
        await engine.request("thread/start", {
            "threadId": "session", "provider": "claude-code", "model": "claude-sonnet-5-6",
            "cwd": str(tmp_path), "tools": [], "effort": "low",
        })
        assert "modelPicker" not in json.loads(engine._options(engine._record("session"), {"effort": "low"}).settings)
    finally:
        await engine.stop()


@pytest.mark.parametrize("model", MODELS_56.values())
async def test_an_older_cli_refuses_56_without_a_model_request(tmp_path, model):
    engine, factory, _ = claude(tmp_path, HAIKU_55_CLI_MODELS)
    try:
        with pytest.raises(AppServerError, match=f"did not advertise model '{model}'"):
            await engine.request("model/validate", {"provider": "claude-code", "model": model})
        assert queries(factory) == []
    finally:
        await engine.stop()


def test_a_saved_alias_moves_to_56_and_a_saved_55_model_stays(tmp_path, editor_runtime):  # noqa: F811
    project = project_root(tmp_path)
    alias, exact = "claude-code/sonnet", "claude-code/claude-sonnet-5-5"
    saved = ProjectConfig(coder_mod=alias, coder_intelligence=NO_EFFORT, revision_coder_mod=exact,
                          revision_coder_intelligence="medium", runtime_enabled=False, cheap_runtime=False,
                          adversary_runs=0)
    save_project_config(project, saved)
    for rows, now in ((HAIKU_55_CLI_MODELS, "claude-sonnet-5-5"), (CLI_MODELS, "claude-sonnet-5-6")):
        editor_runtime(rows)
        catalog = config_editor.available_model_choices(project).catalog
        assert (catalog.get(alias).resolved_model, catalog.get(exact).resolved_model) == (now, "claude-sonnet-5-5")
    assert load_project_config(project, create=False) == saved


@pytest.mark.parametrize("model", [f"claude-code/{identifier}" for identifier in MODELS_56.values()])
def test_the_editor_offers_and_saves_an_exact_56_model(tmp_path, editor_runtime, model):  # noqa: F811
    editor_runtime(CLI_MODELS)
    project = project_root(tmp_path)
    choices = config_editor.available_model_choices(project)
    config = ProjectConfig(coder_mod="gpt-6-astra", coder_intelligence="ultra", runtime_enabled=False,
                           cheap_runtime=False, adversary_runs=0)
    chosen = choose(config, choices, "coder_mod", model)
    assert (chosen.coder_mod, chosen.coder_intelligence) == (model, "max")
    save_project_config(project, chosen)
    assert validate_project_config(load_project_config(project, create=False), choices.catalog).errors == ()


@pytest.mark.parametrize("model", [f"claude-code/{identifier}" for identifier in MODELS_56.values()])
async def test_advisor_and_run_start_accept_56_only_where_the_cli_lists_it(tmp_path, model):
    validator = advisor_module("validate_config")
    candidate = advisor_config()
    candidate["coder_mod"], candidate["coder_intelligence"] = model, "xhigh"
    for name, rows, listed in (("current", CLI_MODELS, True), ("old", HAIKU_55_CLI_MODELS, False)):
        response = await runtime_catalog(tmp_path / name, rows)
        errors = validator.validate(candidate, catalog=response, allow_clean=False, allow_unlimited=False)
        assert (errors == []) is listed
        assert _selected_model_availability(
            response, coder_model=model, runtime_model=model, completion_model=model, adversary_model=model,
        ).ok is listed
