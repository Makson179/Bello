"""`bello config --apply`: save settings without the terminal editor.

The input (full or partial, with the keys the editor saves) is merged over the saved
configuration the way the editor's rows change it, including the effort the editor keeps
when a model changes. It is then checked with the editor's own report against the live
model catalog and written through the editor's save boundary, so runtime-owned state
survives. start_over and protected paths always keep their saved values here.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import json
from pathlib import Path
import tempfile
from typing import Any

from supervisor import config_editor as _editor
from supervisor.config_validation import ConfigIssue, ConfigReport
from supervisor.controller_recovery import RecoveryBlocked, RunOwner, recovery_disposition, recovery_root
from supervisor.project_config import (
    MultiAgentConfig,
    ProjectConfig,
    ProjectConfigError,
    changed_project_config_fields,
    ensure_runtime_state_initialized,
    load_project_config,
    parse_project_config,
    project_config_path,
    sync_runtime_config_fields,
)
from supervisor.review_limits import RUN_MAP_DEFAULT_FIELD
from supervisor.subscription_defaults import initial_project_config


# The keys the editor saves; api_fallback and run_map are written only once they are set.
INPUT_KEYS = frozenset(ProjectConfig().to_json_data()) | {"api_fallback", "run_map"}
# Kept from the saved configuration: changed in the editor or by a run flag, never here.
KEPT_KEYS = ("start_over", "protected_path")
_ROLES = ("coder", "revision_coder", "runtime", "completion", "adversary")
_MULTI_AGENT_KEYS = frozenset(MultiAgentConfig().to_json_data())


class ConfigInputError(ValueError):
    """The input cannot be merged into the saved settings (a usage error)."""


@dataclass(frozen=True)
class ApplyOutcome:
    config: ProjectConfig | None  # saved, or what would be saved; None when refused before reading it
    issues: tuple[ConfigIssue, ...] = ()
    notice: str | None = None
    saved: bool = False

    @property
    def errors(self) -> tuple[ConfigIssue, ...]:
        return tuple(issue for issue in self.issues if issue.level == "error")


def read_input(text: str) -> dict[str, Any]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigInputError(f"not valid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise ConfigInputError("expected a JSON object of saved settings")
    unknown = sorted(set(data) - INPUT_KEYS)
    for field in _editor.MULTI_AGENT_CONFIG_FIELDS:
        section = data.get(field)
        if isinstance(section, dict):
            unknown += [f"{field}.{key}" for key in section if key not in _MULTI_AGENT_KEYS]
            default = section.get("default")
            if isinstance(default, dict):
                unknown += [f"{field}.default.{key}" for key in default if key not in ("model", "intelligence")]
    if unknown:
        raise ConfigInputError(f"unknown or legacy alias keys: {', '.join(unknown)}; use the keys bello config "
                               "saves (for example coder_mod, not coder_model; speed, not fast)")
    return data


def apply_project_config(project_root: Path, data: dict[str, Any], *, check: bool,
                         source: str = "<input>") -> ApplyOutcome:
    root = project_root.resolve()
    owner: RunOwner | None = None
    try:
        try:
            # A run rewrites config.json: refuse before discovery, and keep runs out until the
            # write is done. Without controller state no run can own the project yet.
            if recovery_root(root).is_dir():
                owner = _own(root)
        except RecoveryBlocked as exc:
            return ApplyOutcome(None, (_active_run(root, exc),))
        # A project's first configuration takes the signed-in subscription's models for what `data` omits.
        before = initial_project_config(root, load_project_config(root, create=False))
        with tempfile.TemporaryDirectory(prefix="bello-config-") as engines:
            # The editor's discovery, with the engines' private state outside the project, of the
            # Codex a run with the settings being saved starts.
            choices = _editor.available_model_choices(root, state_dir=Path(engines),
                                                      settings=_codex_settings(before, data))
        after = merged_config(before, data, catalog=getattr(choices, "catalog", None), source=source)
        report = _editor.editor_report(after, choices)
        issues = (*_unverified(report), *_kept(before, after, data), *report.issues)
        outcome = ApplyOutcome(after, issues, effort_notice(before, after, data))
        changed = changed_project_config_fields(before, after)
        unsaved = not project_config_path(root).exists()
        if check or outcome.errors or not (changed or unsaved):
            return outcome
        # As the editor's first load: a project without .supervisor gets its scaffold.
        ensure_runtime_state_initialized(root, before)
        if owner is None:
            try:
                owner = _own(root)
            except RecoveryBlocked as exc:
                return ApplyOutcome(None, (_active_run(root, exc),))
        sync_runtime_config_fields(root, after, changed)
        return replace(outcome, saved=True)
    finally:
        if owner is not None:
            owner.__exit__(None, None, None)


def merged_config(before: ProjectConfig, data: dict[str, Any], *, catalog=None,
                  source: str = "<input>") -> ProjectConfig:
    """`data` over the saved settings: values replace, nested sections merge field by field."""
    payload = {**before.to_json_data(), "api_fallback": dict(before.api_fallback), RUN_MAP_DEFAULT_FIELD: "off"}
    for key, value in data.items():
        saved = payload.get(key)
        if isinstance(value, dict) and isinstance(saved, dict):
            value = _merged_section(key, saved, value)
        payload[key] = value
    _apply_editor_rules(payload, before, data, catalog)
    try:
        after = parse_project_config(payload, path=Path(source))
    except ProjectConfigError as exc:
        raise ConfigInputError(str(exc)) from exc
    if after.describer.problem:
        raise ConfigInputError(f"describer: {after.describer.problem}")
    return after


def _codex_settings(before: ProjectConfig, data: dict[str, Any]) -> ProjectConfig:
    """The saved settings with the input's switches that choose the Codex a run starts.

    An unusable value leaves the saved switches here: merging the whole input reports it.
    """
    payload = {**before.to_json_data(), "api_fallback": dict(before.api_fallback)}
    for key in ("async_tools", "no_need_for_context", "log_distiller"):
        if key in data:
            value, saved = data[key], payload.get(key)
            payload[key] = _merged_section(key, saved, value) if isinstance(value, dict) and isinstance(saved, dict) else value
    try:
        return parse_project_config(payload, path=Path("<input>"))
    except ProjectConfigError:
        return before


def _merged_section(key: str, saved: dict[str, Any], given: dict[str, Any]) -> dict[str, Any]:
    merged = {**saved, **given}  # api_fallback: a null role is dropped when the result is read
    if key == "no_need_for_context" and {"retain_tokens", "retain_percent"} & set(given):
        # One retention target replaces the other, as the editor's retention rows do.
        for name in {"retain_tokens", "retain_percent"} - set(given):
            merged.pop(name, None)
    if key in _editor.MULTI_AGENT_CONFIG_FIELDS and isinstance(given.get("default"), dict):
        merged["default"] = {**saved["default"], **given["default"]}  # `allowed` is replaced whole
    return merged


def _apply_editor_rules(payload: dict[str, Any], before: ProjectConfig, data: dict[str, Any], catalog) -> None:
    """Values the editor changes along with a changed setting, unless the input names them itself.

    Each comes from the editor's own update (config_editor._replace_config_field) applied to the
    saved settings, so an effort is kept or lowered against the live catalog as the editor does.
    An unusable input value is left in place: reading the result reports it.
    """
    update = _editor._replace_config_field
    for role in _ROLES:
        model = _model(data.get(f"{role}_mod"))
        if model not in (None, getattr(before, f"{role}_mod")) and f"{role}_intelligence" not in data:
            payload[f"{role}_intelligence"] = getattr(update(before, f"{role}_mod", model, catalog=catalog),
                                                      f"{role}_intelligence")
    _describer_effort(payload, before, data, catalog)
    for field in _editor.MULTI_AGENT_CONFIG_FIELDS:
        section = data.get(field)
        default = section.get("default") if isinstance(section, dict) else None
        model = _model(default.get("model")) if isinstance(default, dict) else None
        allowed = payload[field].get("allowed") if isinstance(payload[field], dict) else None
        if model in (None, getattr(before, field).default.model) or "intelligence" in default \
                or not isinstance(allowed, dict) or not isinstance(allowed.get(model), list):
            continue
        settings = replace(getattr(before, field), allowed={model: tuple(allowed[model])})
        updated = update(replace(before, **{field: settings}), f"{field}_default_model", model, catalog=catalog)
        payload[field]["default"]["intelligence"] = getattr(updated, field).default.intelligence
    _adversary(payload, before, data)


def _describer_effort(payload: dict[str, Any], before: ProjectConfig, data: dict[str, Any], catalog) -> None:
    describer = data.get("describer") if isinstance(data.get("describer"), dict) else {}
    if "effort" in describer or not isinstance(payload["describer"], dict):
        return
    model = _model(describer["model"]) if "model" in describer else before.describer.model
    if model is None and describer.get("model") is not None:
        return
    runtime = _model(data.get("runtime_mod")) or before.runtime_mod
    # The editor's describer row; without a model of its own the describer follows the runtime model.
    if (model or runtime) != (before.describer.model or before.runtime_mod):
        payload["describer"]["effort"] = _editor._replace_config_field(
            replace(before, runtime_mod=runtime), "describer_mod", model, catalog=catalog).describer.effort


def _adversary(payload: dict[str, Any], before: ProjectConfig, data: dict[str, Any]) -> None:
    enabled, runs = data.get("adversary"), data.get("max_adversary_runs")
    if not {"adversary", "max_adversary_runs"} & set(data) or ("adversary" in data and type(enabled) is not bool) \
            or ("max_adversary_runs" in data and (type(runs) is not int or runs < 0)):
        return
    if enabled is True and runs == 0:
        raise ConfigInputError("adversary is true but max_adversary_runs is 0")
    adversary = before
    if runs is not None:
        adversary = _editor._replace_config_field(adversary, "adversary_runs", runs)  # a count switches it on or off
    if enabled is not None:
        adversary = _editor._replace_config_field(adversary, "adversary", enabled)  # on keeps at least one run
    payload["adversary"], payload["max_adversary_runs"] = adversary.adversary, adversary.adversary_runs


def effort_notice(before: ProjectConfig, after: ProjectConfig, data: dict[str, Any]) -> str | None:
    """The editor's notice for efforts changed with a model; an effort the input names is not one."""
    named: dict[str, Any] = {field: getattr(after, field) for field in _editor._EFFORT_FIELDS if field in data}
    if isinstance(data.get("describer"), dict) and "effort" in data["describer"]:
        named["describer"] = replace(before.describer, effort=after.describer.effort)
    for field in _editor.MULTI_AGENT_CONFIG_FIELDS:
        section = data.get(field)
        if isinstance(section, dict) and isinstance(section.get("default"), dict) \
                and "intelligence" in section["default"]:
            settings = getattr(before, field)
            chosen = getattr(after, field).default.intelligence
            named[field] = replace(settings, default=replace(settings.default, intelligence=chosen))
    notice = _editor._effort_change_notice(replace(before, **named), after)
    return notice.removeprefix("Saved; ") if notice else None


def _model(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _own(root: Path) -> RunOwner:
    owner = RunOwner(root)
    owner.__enter__()
    return owner


def _active_run(root: Path, exc: RecoveryBlocked) -> ConfigIssue:
    record = recovery_disposition(root)
    named = ", ".join(f"{label} {record[key]}" for key, label in (("task_path", "task"), ("run_id", "run"))
                      if record.get(key))
    return ConfigIssue("error", "run", "Bello run active",
                       f"{exc}{f' ({named})' if named else ''}. Nothing was saved; run bello config --apply "
                       "again after that run finishes.", ())


def _unverified(report: ConfigReport) -> tuple[ConfigIssue, ...]:
    if report.verified:
        return ()
    reason = f"model discovery failed ({report.discovery_error})" if report.discovery_error else "no model discovery ran"
    return (ConfigIssue("error", "availability", "Model catalog not verified",
                        f"{reason}, so the configuration cannot be validated against the live catalog. Check "
                        "bello runtime models, then try again.", ()),)


def _kept(before: ProjectConfig, after: ProjectConfig, data: dict[str, Any]) -> tuple[ConfigIssue, ...]:
    changed = [key for key in KEPT_KEYS if key in data and getattr(after, key) != getattr(before, key)]
    if not changed:
        return ()
    saved = json.dumps({key: before.to_json_data()[key] for key in KEPT_KEYS})
    return (ConfigIssue("error", "workspace", "Kept from the saved configuration",
                        f"--apply keeps {' and '.join(changed)} as saved ({saved}). Change start_over and "
                        "protected_path in the interactive bello config editor or for one run with --start-over "
                        "or --protected-path; here, omit them or send the saved values.", tuple(changed)),)
