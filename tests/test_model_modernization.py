"""New defaults, legacy choices, and provider-scoped retirement guidance."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from supervisor.config_validation import catalog_from_model_list, model_retirement_notice, validate_project_config
from supervisor.project_config import (
    DEFAULT_MODEL,
    LEGACY_DEFAULT_MODEL,
    MODEL_GPT_5_5,
    MODEL_GPT_5_6_LUNA,
    MODEL_GPT_6_1_TERRA,
    MODEL_GPT_6_2_SOL,
    MODEL_GPT_6_3_ASTRA,
    MODEL_GPT_6_ASTRA,
    MODEL_GPT_6_LUNA,
    ProjectConfig,
    SUPPORTED_MODEL_CHOICES,
    removed_model_message,
    intelligence_choices_for_model,
    load_project_config,
    project_config_path,
    save_project_config,
)
from supervisor.runtime.models import parse_model_selection


ROLES = ('coder', 'revision_coder', 'runtime', 'completion', 'adversary')


def test_every_default_is_the_newest_model_of_its_family(tmp_path: Path) -> None:
    from supervisor.approval_triage import DEFAULT_TRIAGE_MODEL
    from supervisor.schemas.models import MultiAgentSettings
    config = load_project_config(tmp_path)
    assert DEFAULT_MODEL == MODEL_GPT_6_3_ASTRA
    assert LEGACY_DEFAULT_MODEL == MODEL_GPT_6_2_SOL
    assert all(getattr(config, f'{role}_mod') == MODEL_GPT_6_3_ASTRA for role in ROLES)
    assert all(getattr(config, f'{role}_intelligence') == 'xhigh' for role in ROLES)
    assert config.multi_agent.default.model == MODEL_GPT_6_LUNA
    assert config.multi_agent.allowed == {MODEL_GPT_6_LUNA: ('medium', 'high', 'xhigh'), MODEL_GPT_6_1_TERRA: ('medium', 'high')}
    settings = MultiAgentSettings()
    assert settings.default.model == MODEL_GPT_6_LUNA
    assert settings.allowed == {MODEL_GPT_6_LUNA: ['medium', 'high', 'xhigh'], MODEL_GPT_6_1_TERRA: ['medium', 'high']}
    assert DEFAULT_TRIAGE_MODEL == MODEL_GPT_6_LUNA
    assert parse_model_selection(DEFAULT_MODEL).billing_route == 'subscription'
    reloaded = load_project_config(tmp_path, create=False)
    assert all(getattr(reloaded, f'{role}_mod') == MODEL_GPT_6_3_ASTRA for role in ROLES)


def test_existing_partial_config_retains_effective_legacy_defaults_and_bytes(tmp_path: Path) -> None:
    path = project_config_path(tmp_path)
    path.parent.mkdir()
    original = '{"task": "TASK.md", "coder_mod": "openai/gpt-5.5"}\n'
    path.write_text(original)
    config = load_project_config(tmp_path)
    assert config.coder_mod == config.revision_coder_mod == 'openai/gpt-5.5'
    assert parse_model_selection(config.coder_mod).billing_route == 'provider-api'
    for role in ('runtime', 'completion', 'adversary'):
        assert getattr(config, f'{role}_mod') == LEGACY_DEFAULT_MODEL == MODEL_GPT_6_2_SOL
    assert path.read_text() == original


@pytest.mark.parametrize('model', [MODEL_GPT_6_ASTRA, MODEL_GPT_5_6_LUNA, MODEL_GPT_5_5])
def test_existing_model_choices_keep_every_supported_effort(tmp_path: Path, model: str) -> None:
    for effort in intelligence_choices_for_model(model):
        config = ProjectConfig(adversary=True, **{
            **{f'{role}_mod': model for role in ROLES},
            **{f'{role}_intelligence': effort for role in ROLES},
        })
        save_project_config(tmp_path, config)
        original = project_config_path(tmp_path).read_bytes()
        assert load_project_config(tmp_path, create=False) == config
        assert project_config_path(tmp_path).read_bytes() == original


@pytest.mark.parametrize('model', ['gpt-5.5', 'openai-codex/gpt-5.5'])
def test_retirement_notice_is_scoped_and_does_not_rewrite_subscription_choice(model: str) -> None:
    notice = model_retirement_notice(model)
    assert notice is not None
    assert 'October 14, 2026' in notice
    assert 'ChatGPT sign-in' in notice
    assert 'OpenAI API is unaffected' in notice
    config = ProjectConfig(coder_mod=model, runtime_enabled=False)
    report = validate_project_config(config, None)
    retirement = [issue for issue in report.issues if issue.category == 'retirement']
    assert len(retirement) == 1
    assert retirement[0].level == 'warning'
    assert config.coder_mod == model
    assert parse_model_selection(config.coder_mod).billing_route == 'subscription'


@pytest.mark.parametrize('model', ['gpt-5.5', 'openai-codex/gpt-5.5'])
def test_gpt_55_notice_names_openai_replacements(model: str) -> None:
    notice = model_retirement_notice(model)
    assert 'retired from Codex' in notice
    assert 'gpt-6.2-sol' in notice and 'gpt-6-luna' in notice


@pytest.mark.parametrize(('model', 'replacement'), [
    ('gpt-5.6-sol', 'GPT-6.2 Sol (gpt-6.2-sol)'),
    ('openai-codex/gpt-5.6-sol', 'GPT-6.2 Sol (gpt-6.2-sol)'),
    ('gpt-5.6-terra', 'GPT-6.1 Terra (gpt-6.1-terra)'),
    ('openai-codex/gpt-5.6-terra', 'GPT-6.1 Terra (gpt-6.1-terra)'),
])
def test_removed_gpt_56_sol_and_terra_fail_validation_naming_the_replacement(
    tmp_path: Path, model: str, replacement: str,
) -> None:
    message = removed_model_message(model)
    assert message is not None and replacement in message
    assert model_retirement_notice(model) is None
    config = ProjectConfig(coder_mod=model, runtime_enabled=False)
    errors = [issue for issue in validate_project_config(config, None).errors if issue.category == 'retirement']
    assert [(issue.title, issue.message, issue.settings) for issue in errors] == [
        ('Model removed from Bello', message, ('coder_mod',)),
    ]
    # A saved choice still loads, so the editor can show the error; it is never switched.
    path = project_config_path(tmp_path)
    path.parent.mkdir()
    path.write_text(json.dumps({'coder_mod': model, 'multi_agent': {
        'default': {'model': model, 'intelligence': 'high'}, 'allowed': {model: ['high']},
    }}))
    loaded = load_project_config(tmp_path, create=False)
    assert loaded.coder_mod == loaded.multi_agent.default.model == model
    issues = validate_project_config(loaded, None).errors
    assert any(issue.category == 'retirement' for issue in issues)


@pytest.mark.parametrize('model', ['gpt-5.6-sol', 'gpt-5.6-terra'])
def test_removed_models_are_not_offered_and_runs_refuse_them(model: str) -> None:
    from supervisor.config_editor import _normalize_model_choices
    from supervisor.main import _validate_model_intelligence
    assert model not in SUPPORTED_MODEL_CHOICES
    assert _normalize_model_choices([model, f'openai-codex/{model}', MODEL_GPT_6_2_SOL]) == (MODEL_GPT_6_2_SOL,)
    with pytest.raises(RuntimeError, match='Bello does not switch the saved model'):
        _validate_model_intelligence('coder', model, 'high')


@pytest.mark.parametrize('model', [
    'openai/gpt-5.5', 'openrouter/openai/gpt-5.5', 'openai/gpt-5.6-sol', 'gpt-5.6-luna', 'gpt-6-astra',
    'gpt-6.3-astra', 'gpt-6.2-sol', 'gpt-6.1-terra', 'gpt-6-luna',
])
def test_retirement_does_not_conflate_api_or_other_models(model: str) -> None:
    assert model_retirement_notice(model) is None


def test_newer_announced_profiles_still_require_exact_discovered_capabilities(tmp_path: Path) -> None:
    model = 'openai-codex/gpt-6.1-sol'
    config = ProjectConfig(coder_mod=model, runtime_enabled=False)
    empty = catalog_from_model_list({'data': []})
    assert any(issue.category == 'availability' for issue in validate_project_config(config, empty).issues)
    catalog = catalog_from_model_list({'data': [{
        'qualifiedId': model, 'provider': 'openai-codex', 'model': 'gpt-6.1-sol',
        'supportedEfforts': ['high', 'xhigh'], 'available': True,
    }]})
    # The run map's describer follows the (unlisted) runtime model: only its own warning remains.
    assert not [issue for issue in validate_project_config(config, catalog).issues if issue.category != 'describer']
    save_project_config(tmp_path, config)
    assert json.loads(project_config_path(tmp_path).read_text())['coder_mod'] == model
