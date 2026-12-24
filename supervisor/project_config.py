from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from supervisor.review_limits import (
    EXPLICIT_REVIEW_LIMIT_FORMAT,
    REVIEW_LIMIT_FORMAT_FIELD,
    RUN_MAP_DEFAULT_FIELD,
    ReviewLimit,
    normalize_review_limit,
    normalize_review_limit_payload,
)


# Newest Codex model of each family, from developers.openai.com/codex/models and
# the openai/codex bundled catalog (checked 2026-12-14).
MODEL_GPT_6_3_ASTRA = "gpt-6.3-astra"
MODEL_GPT_6_2_SOL = "gpt-6.2-sol"
MODEL_GPT_6_1_TERRA = "gpt-6.1-terra"
MODEL_GPT_6_LUNA = "gpt-6-luna"
LATEST_FAMILY_MODELS = (
    MODEL_GPT_6_3_ASTRA,
    MODEL_GPT_6_2_SOL,
    MODEL_GPT_6_1_TERRA,
    MODEL_GPT_6_LUNA,
)
MODEL_GPT_6_ASTRA = "gpt-6-astra"
MODEL_GPT_5_6_LUNA = "gpt-5.6-luna"
MODEL_GPT_5_5 = "gpt-5.5"
SUPPORTED_MODEL_CHOICES = (*LATEST_FAMILY_MODELS, MODEL_GPT_6_ASTRA, MODEL_GPT_5_6_LUNA, MODEL_GPT_5_5)
# Codex retires GPT-5.6 Sol and Terra on 2026-12-23
# (developers.openai.com/codex/models#gpt-56-sol-and-terra-retirement). Bello no
# longer offers them; a saved choice fails validation and is never switched.
# Removed id -> (OpenAI's name for the replacement, its Codex id).
REMOVED_CODEX_MODELS = {
    "gpt-5.6-sol": ("GPT-6.2 Sol", MODEL_GPT_6_2_SOL),
    "gpt-5.6-terra": ("GPT-6.1 Terra", MODEL_GPT_6_1_TERRA),
}
# New configurations use the newest Astra. A partial configuration that names
# no model for a role uses the newest Sol. The editor and preflight offer each
# model only when the signed-in catalog advertises it.
DEFAULT_MODEL = MODEL_GPT_6_3_ASTRA
LEGACY_DEFAULT_MODEL = MODEL_GPT_6_2_SOL
DEFAULT_INTELLIGENCE = "xhigh"
BASE_INTELLIGENCE_CHOICES = ("low", "medium", "high", "xhigh")
INTELLIGENCE_CHOICES = (*BASE_INTELLIGENCE_CHOICES, "max", "ultra")
SPEED_CHOICES = ("usual", "fast")
# The run map with each run: start it and open it in the browser, start it and only print its link, or none (default).
RUN_MAP_CHOICES = ("open", "link", "off")
DEFAULT_SUBAGENT_MODEL = MODEL_GPT_6_LUNA
DEFAULT_SUBAGENT_INTELLIGENCE = "high"
DEFAULT_SUBAGENT_MAX_CONCURRENT = 4


def _default_subagent_allowed() -> dict[str, tuple[str, ...]]:
    return {
        MODEL_GPT_6_LUNA: ("medium", "high", "xhigh"),
        MODEL_GPT_6_1_TERRA: ("medium", "high"),
    }


def removed_model_message(model: str) -> str | None:
    """Why a removed Codex model cannot run, naming OpenAI's replacement; None otherwise."""
    if not isinstance(model, str):
        return None
    name = model.removeprefix("openai-codex/")
    if name not in REMOVED_CODEX_MODELS:
        return None
    replacement, replacement_id = REMOVED_CODEX_MODELS[name]
    return (
        f"{model} is no longer offered: Codex retires it on December 23, 2026 and Bello removed it. "
        f"Choose {replacement} ({replacement_id}), OpenAI's replacement, or another listed model. "
        "Bello does not switch the saved model for you."
    )


@dataclass(frozen=True)
class SubagentDefaultConfig:
    model: str = DEFAULT_SUBAGENT_MODEL
    intelligence: str = DEFAULT_SUBAGENT_INTELLIGENCE

    def to_json_data(self) -> dict[str, str]:
        return {"model": self.model, "intelligence": self.intelligence}


@dataclass(frozen=True)
class MultiAgentConfig:
    enabled: bool = False
    max_concurrent: int = DEFAULT_SUBAGENT_MAX_CONCURRENT
    default: SubagentDefaultConfig = field(default_factory=SubagentDefaultConfig)
    allowed: dict[str, tuple[str, ...]] = field(default_factory=_default_subagent_allowed)

    def to_json_data(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "max_concurrent": self.max_concurrent,
            "default": self.default.to_json_data(),
            "allowed": {model: list(efforts) for model, efforts in self.allowed.items()},
        }

    def is_allowed(self, model: str, intelligence: str) -> bool:
        if intelligence in self.allowed.get(model, ()):
            return True
        from supervisor.runtime.models import ModelSelectionError, parse_model_selection
        try:
            selected = parse_model_selection(model)
            return any(parse_model_selection(candidate).qualified == selected.qualified and intelligence in efforts
                       for candidate, efforts in self.allowed.items())
        except ModelSelectionError:
            return False


RUNTIME_SYNC_FIELDS = (
    "task",
    "goal",
    "goal_adversary_after_returns",
    "goal_runtime",
    "coder_mod",
    "revision_coder_enabled",
    "revision_coder_mod",
    "runtime_mod",
    "completion_mod",
    "adversary_mod",
    "coder_intelligence",
    "revision_coder_intelligence",
    "runtime_intelligence",
    "completion_intelligence",
    "adversary_intelligence",
    "speed",
    "runtime_enabled",
    "async_tools",
    "no_need_for_context",
    "windows_native_root_read",
    "cheap_runtime",
    "log_distiller",
    "describer",
    "run_map",
    "start_over",
    "completion_review",
    "adversary",
    "adversary_runs",
    "completion_returns_before_adversary",
    "completion_returns_after_adversary",
    "clean",
    "protected_path",
    "multi_agent",
    "completion_multi_agent",
    "adversary_multi_agent",
    "api_fallback",
)


class ProjectConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class NoNeedForContextConfig:
    enabled: bool = False
    threshold_tokens: int = 244800
    # Keep the third positional argument compatible with older callers.
    retain_percent: float | None = None
    retain_tokens: int | None = None

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise ProjectConfigError("no_need_for_context.enabled must be a boolean")
        if type(self.threshold_tokens) is not int or self.threshold_tokens <= 0:
            raise ProjectConfigError("no_need_for_context.threshold_tokens must be a positive integer")
        if self.retain_percent is not None and self.retain_tokens is not None:
            raise ProjectConfigError("no_need_for_context must select only one of retain_tokens and retain_percent")
        if self.retain_percent is None and self.retain_tokens is None:
            object.__setattr__(self, "retain_tokens", 24800)
        if self.retain_tokens is not None and (type(self.retain_tokens) is not int or self.retain_tokens <= 0):
            raise ProjectConfigError("no_need_for_context.retain_tokens must be a positive integer")
        if self.enabled and self.retain_tokens is not None and self.retain_tokens * 2 > self.threshold_tokens:
            # Like retain_percent's 50% cap: a compaction must be able to
            # retire at least half of the threshold, or it never reduces.
            # A disabled policy is checked when it is enabled.
            raise ProjectConfigError(
                f"no_need_for_context.retain_tokens ({self.retain_tokens}) must be at most half of threshold_tokens "
                f"({self.threshold_tokens}); set a smaller retain_tokens (saved, or --context-retain-tokens "
                "for one run) or a larger threshold_tokens")
        if self.retain_percent is not None and (type(self.retain_percent) not in (int, float)
                or not 0 < self.retain_percent <= 50
                or not math.isfinite(self.retain_percent)):
            raise ProjectConfigError("no_need_for_context.retain_percent must be a finite number greater than 0 and at most 50")

    def to_json_data(self) -> dict[str, Any]:
        retention = ({"retain_tokens": self.retain_tokens} if self.retain_tokens is not None
                     else {"retain_percent": self.retain_percent})
        return {"enabled": self.enabled, "threshold_tokens": self.threshold_tokens, **retention}

    def to_backend_data(self) -> dict[str, Any]:
        retention = ({"retainTokens": self.retain_tokens} if self.retain_tokens is not None
                     else {"retainPercent": self.retain_percent})
        return {"enabled": self.enabled, "thresholdTokens": self.threshold_tokens, **retention}


def _no_need_for_context_config(value: Any, *, path: Path) -> NoNeedForContextConfig:
    if not isinstance(value, dict) or set(value) - {"enabled", "threshold_tokens", "retain_percent", "retain_tokens"}:
        raise ProjectConfigError(f"{path}: no_need_for_context must contain only enabled, threshold_tokens and one retention setting")
    if "retain_tokens" in value and ("retain_percent" in value or value["retain_tokens"] is None):
        raise ProjectConfigError(f"{path}: no_need_for_context must select only one valid retention setting")
    if "retain_percent" in value and value["retain_percent"] is None:
        raise ProjectConfigError(f"{path}: no_need_for_context.retain_percent must be a finite number greater than 0 and at most 50")
    try:
        return NoNeedForContextConfig(**value)
    except ProjectConfigError as exc:
        raise ProjectConfigError(f"{path}: {exc}") from exc


@dataclass(frozen=True)
class LogDistillerConfig:
    enabled: bool = False
    model_path: str | None = None

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise ProjectConfigError("log_distiller.enabled must be a boolean")
        if self.model_path is not None and (
            not isinstance(self.model_path, str)
            or not self.model_path.strip()
            or "\x00" in self.model_path
        ):
            raise ProjectConfigError("log_distiller.model_path must be a nonempty local folder path or null")

    def to_json_data(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "model_path": self.model_path}


def _log_distiller_config(value: Any, *, path: Path) -> LogDistillerConfig:
    if not isinstance(value, dict) or set(value) - {"enabled", "model_path"}:
        raise ProjectConfigError(f"{path}: log_distiller must contain only enabled and model_path")
    try:
        return LogDistillerConfig(enabled=value.get("enabled", False), model_path=value.get("model_path"))
    except ProjectConfigError as exc:
        raise ProjectConfigError(f"{path}: {exc}") from exc


DEFAULT_DESCRIBER_EFFORT = "medium"
# The describer's model when the project names none: with Claude Code, a model that keeps the concrete reasons
# of a review or of the supervisor's step in its descriptions; with another backend, the run's runtime model.
CLAUDE_CODE_DESCRIBER = "claude-code/claude-sonnet-5-5"


@dataclass(frozen=True)
class DescriberConfig:
    """The run map's describer: a cheap model that names the map's key steps in plain words.

    It runs only next to a run whose map is on (see ``run_map``), or on demand
    with ``bello describe``. ``model`` None means claude-sonnet-5-5 with Claude Code, else the run's runtime model. The describer
    picks the cheapest effort the model offers when ``effort`` is not offered.

    The section never changes or blocks a run: a saved section Bello cannot use is read
    as far as it is valid (an unusable ``enabled`` means off), and ``problem`` says what
    was ignored so ``bello config`` can show it. ``problem`` is never saved.
    """

    enabled: bool = True
    model: str | None = None
    effort: str = DEFAULT_DESCRIBER_EFFORT
    problem: str | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise ProjectConfigError("describer.enabled must be a boolean")
        if self.model is not None and (not isinstance(self.model, str) or not self.model.strip()
                                       or self.model != self.model.strip()):
            raise ProjectConfigError("describer.model must be a model id or null (the runtime model)")
        if not isinstance(self.effort, str) or self.effort not in DESCRIBER_EFFORTS:
            raise ProjectConfigError("describer.effort must be a reasoning effort name")

    def effective_model(self, runtime_mod: str) -> str:
        if self.model:
            return self.model
        return CLAUDE_CODE_DESCRIBER if str(runtime_mod).startswith("claude-code/") else runtime_mod

    def to_json_data(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "model": self.model, "effort": self.effort}


DESCRIBER_EFFORTS = ("off", "minimal", *INTELLIGENCE_CHOICES, "default")


def describer_from_data(value: Any) -> DescriberConfig:
    """Read a saved describer section without ever failing (see :class:`DescriberConfig`)."""

    problems: list[str] = []
    if not isinstance(value, dict):
        problems.append("the describer section is not an object")
        value = {}
    extra = sorted(str(key) for key in set(value) - {"enabled", "model", "effort"})
    if extra:
        problems.append(f"unknown keys {', '.join(extra)}")
    enabled = value.get("enabled", True)
    if type(enabled) is not bool:
        problems.append("enabled is not true or false, so the describer is off")
        enabled = False
    model = value.get("model")
    if model is not None:
        try:
            model = _configured_model(model, "model", path=Path("config.json"))
        except ProjectConfigError:
            problems.append(f"model {str(model)[:80]!r} is not a model id, so the runtime model is used")
            model = None
    effort = value.get("effort", DEFAULT_DESCRIBER_EFFORT)
    effort = effort.strip().lower() if isinstance(effort, str) else effort
    if effort not in DESCRIBER_EFFORTS:
        problems.append(f"effort {str(effort)[:20]!r} is not an effort, so {DEFAULT_DESCRIBER_EFFORT} is used")
        effort = DEFAULT_DESCRIBER_EFFORT
    return DescriberConfig(enabled=enabled, model=model, effort=effort, problem="; ".join(problems) or None)


def _describer_config(value: Any, *, path: Path, runtime_mod: str) -> DescriberConfig:
    # Never raises: the run map's describer must not keep a run (or `bello config`) from starting.
    return describer_from_data(value)


@dataclass(frozen=True)
class ProjectConfig:
    task: str | None = None
    # Opt-in: keep working toward the original task. While on, runtime supervision
    # and completion review are mandatory (see the effective_* properties) and
    # completion returns are unlimited. It changes nothing else: Smart Execution,
    # the revision coder, No Need For Context and the log distiller keep their own
    # switches.
    goal: bool = False
    # 0 preserves unlimited Goal completion review before the first adversary.
    # A positive checkpoint is dormant unless Goal and adversary are enabled.
    goal_adversary_after_returns: int = 0
    # Runtime supervision while Goal is on. False runs Goal with runtime off (the
    # same execution policy as runtime_enabled=false); ignored without Goal.
    goal_runtime: bool = True
    coder_mod: str = DEFAULT_MODEL
    revision_coder_enabled: bool = False
    revision_coder_mod: str = DEFAULT_MODEL
    runtime_mod: str = DEFAULT_MODEL
    completion_mod: str = DEFAULT_MODEL
    adversary_mod: str = DEFAULT_MODEL
    coder_intelligence: str = DEFAULT_INTELLIGENCE
    revision_coder_intelligence: str = DEFAULT_INTELLIGENCE
    runtime_intelligence: str = DEFAULT_INTELLIGENCE
    completion_intelligence: str = DEFAULT_INTELLIGENCE
    adversary_intelligence: str = DEFAULT_INTELLIGENCE
    speed: str = "usual"
    runtime_enabled: bool = True
    # Smart Execution defaults on for new configurations; a saved explicit false
    # is preserved when the file is loaded.
    async_tools: bool = True
    no_need_for_context: NoNeedForContextConfig = field(default_factory=NoNeedForContextConfig)
    # Explicit user consent for the native Windows read-root prerequisite.
    windows_native_root_read: bool = False
    cheap_runtime: bool = True
    log_distiller: LogDistillerConfig = field(default_factory=LogDistillerConfig)
    # The run map's describer (it runs only while the run's map is on).
    describer: DescriberConfig = field(default_factory=DescriberConfig)
    # The run map with each run (see RUN_MAP_CHOICES); --ui/--no-ui, --no-open and BELLO_UI decide for one run.
    run_map: str = "off"
    start_over: bool = False
    completion_review: bool = False
    adversary: bool = False
    adversary_runs: int = 1
    completion_returns_before_adversary: ReviewLimit = 1
    completion_returns_after_adversary: ReviewLimit = 0
    clean: bool = False
    protected_path: tuple[str, ...] = ()
    multi_agent: MultiAgentConfig = field(default_factory=MultiAgentConfig)
    completion_multi_agent: MultiAgentConfig = field(default_factory=MultiAgentConfig)
    adversary_multi_agent: MultiAgentConfig = field(default_factory=MultiAgentConfig)
    # Optional explicit API fallback per role (an explicit Pi provider/model id, billed to the API provider).
    # Used only when the role runs on an ACP harness subscription and that route reports a sign-in problem
    # or a subscription limit; every switch is logged and shown on the run map. Empty: the role stops instead.
    api_fallback: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        value = self.goal_adversary_after_returns
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ProjectConfigError("goal_adversary_after_returns must be a non-negative integer")

    @property
    def fast(self) -> bool:
        return self.speed == "fast"

    @property
    def effective_runtime_enabled(self) -> bool:
        """While Goal is on, goal_runtime decides, whatever runtime_enabled saved."""
        return self.goal_runtime if self.goal else self.runtime_enabled

    @property
    def effective_completion_review(self) -> bool:
        """Completion review is mandatory while Goal is on, whatever was saved."""
        return self.goal or self.completion_review

    @property
    def effective_cheap_runtime(self) -> bool:
        return self.effective_runtime_enabled and self.cheap_runtime

    def to_json_data(self) -> dict[str, Any]:
        return {
            REVIEW_LIMIT_FORMAT_FIELD: EXPLICIT_REVIEW_LIMIT_FORMAT,
            "task": self.task,
            "goal": self.goal,
            "goal_adversary_after_returns": self.goal_adversary_after_returns,
            "goal_runtime": self.goal_runtime,
            "coder_mod": self.coder_mod,
            "revision_coder_enabled": self.revision_coder_enabled,
            "revision_coder_mod": self.revision_coder_mod,
            "runtime_mod": self.runtime_mod,
            "completion_mod": self.completion_mod,
            "adversary_mod": self.adversary_mod,
            "coder_intelligence": self.coder_intelligence,
            "revision_coder_intelligence": self.revision_coder_intelligence,
            "runtime_intelligence": self.runtime_intelligence,
            "completion_intelligence": self.completion_intelligence,
            "adversary_intelligence": self.adversary_intelligence,
            "speed": self.speed,
            "runtime_enabled": self.runtime_enabled,
            "async_tools": self.async_tools,
            "no_need_for_context": self.no_need_for_context.to_json_data(),
            "windows_native_root_read": self.windows_native_root_read,
            "cheap_runtime": self.cheap_runtime,
            "log_distiller": self.log_distiller.to_json_data(),
            "describer": self.describer.to_json_data(),
            "start_over": self.start_over,
            "completion_review": self.completion_review,
            "adversary": self.adversary,
            "max_adversary_runs": self.adversary_runs,
            "max_completion_returns_before_adversary": self.completion_returns_before_adversary,
            "max_completion_returns_after_adversary": self.completion_returns_after_adversary,
            "clean": self.clean,
            "protected_path": list(self.protected_path),
            "multi_agent": self.multi_agent.to_json_data(),
            "completion_multi_agent": self.completion_multi_agent.to_json_data(),
            "adversary_multi_agent": self.adversary_multi_agent.to_json_data(),
            # Written only when set: existing configurations keep their exact shape.
            **({"api_fallback": dict(self.api_fallback)} if self.api_fallback else {}),
            **({"run_map": self.run_map} if self.run_map != "off" else {}),
        }


def default_project_config() -> ProjectConfig:
    return ProjectConfig()


def intelligence_choices_for_model(model: str) -> tuple[str, ...]:
    if "/" in model:
        from supervisor.runtime.models import NO_EFFORT, parse_model_selection
        parse_model_selection(model)
        # Exact model/provider support is checked against the runtime catalog
        # before execution. API catalogs also contain non-reasoning models;
        # applying the old Codex-only list would reject their valid `off` setting.
        # `default` (send no effort) keeps models that advertise no effort, such
        # as Claude Haiku 4.5, loadable. The editor must not silently clamp the saved effort.
        return ("off", "minimal", *INTELLIGENCE_CHOICES, NO_EFFORT)
    if model in {MODEL_GPT_6_3_ASTRA, MODEL_GPT_6_2_SOL, MODEL_GPT_6_1_TERRA}:
        return INTELLIGENCE_CHOICES
    if model == MODEL_GPT_6_LUNA:
        return (*BASE_INTELLIGENCE_CHOICES, "max")
    if model == MODEL_GPT_6_ASTRA:
        # Preserve existing unqualified Codex profile validation.
        return INTELLIGENCE_CHOICES
    if model == MODEL_GPT_5_6_LUNA:
        return (*BASE_INTELLIGENCE_CHOICES, "max")
    if model == MODEL_GPT_5_5:
        return BASE_INTELLIGENCE_CHOICES
    return INTELLIGENCE_CHOICES


def project_config_path(project_root: Path) -> Path:
    from supervisor.state import CONFIG, STATE_DIR_NAME

    return project_root.resolve() / STATE_DIR_NAME / CONFIG


def load_project_config(project_root: Path, *, create: bool = True) -> ProjectConfig:
    path = project_config_path(project_root)
    if not path.exists():
        config = default_project_config()
        if create:
            ensure_runtime_state_initialized(project_root, config)
        return config

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ProjectConfigError(f"invalid Bello config JSON at {path}: {exc}") from exc
    except OSError as exc:
        raise ProjectConfigError(f"could not read Bello config at {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ProjectConfigError(f"invalid Bello config at {path}: expected a JSON object")
    return parse_project_config(payload, path=path)


def parse_project_config(payload: dict[str, Any], *, path: Path) -> ProjectConfig:
    """Read saved settings exactly as `load_project_config` reads config.json (`path` names the source)."""
    normalized_payload = normalize_review_limit_payload(payload)
    if normalized_payload.get(REVIEW_LIMIT_FORMAT_FIELD) != EXPLICIT_REVIEW_LIMIT_FORMAT:
        raise ProjectConfigError(
            f"invalid Bello config at {path}: {REVIEW_LIMIT_FORMAT_FIELD} must be "
            f"'{EXPLICIT_REVIEW_LIMIT_FORMAT}'"
        )
    return _config_from_payload(normalized_payload, path=path)


def save_project_config(project_root: Path, config: ProjectConfig) -> None:
    ensure_runtime_state_initialized(project_root, config)
    sync_runtime_config_fields(project_root, config, RUNTIME_SYNC_FIELDS)


def ensure_runtime_state_initialized(project_root: Path, config: ProjectConfig) -> None:
    from supervisor.state import CONFIG, STATE_DIR_NAME, StateStore

    state_dir = project_root.resolve() / STATE_DIR_NAME
    if state_dir.exists():
        config_path = state_dir / CONFIG
        if not config_path.exists():
            StateStore(project_root).write_json_locked(CONFIG, _runtime_config_from_project_config(project_root, config))
        return
    store = StateStore(project_root)
    store.initialize_bello(_runtime_config_from_project_config(project_root, config), mode="fresh")


def sync_runtime_config_fields(project_root: Path, config: ProjectConfig, fields: Iterable[str]) -> None:
    selected_fields = tuple(dict.fromkeys(field for field in fields if field in RUNTIME_SYNC_FIELDS))
    if not selected_fields:
        return

    from pydantic import ValidationError

    from supervisor.schemas import BelloConfig
    from supervisor.state import CONFIG, StateStore

    store = StateStore(project_root)
    raw_config: Any
    try:
        raw_config = store.read_json(CONFIG, {})
    except (OSError, json.JSONDecodeError):
        raw_config = {}

    runtime_config: BelloConfig
    if isinstance(raw_config, dict) and raw_config:
        try:
            runtime_config = BelloConfig.model_validate(normalize_review_limit_payload(raw_config))
        except ValidationError:
            runtime_config = _runtime_config_from_project_config(project_root, config)
    else:
        runtime_config = _runtime_config_from_project_config(project_root, config)

    updates = _runtime_updates_for_fields(config, selected_fields)
    if updates:
        store.write_json_locked(CONFIG, runtime_config.model_copy(update=updates))


def changed_project_config_fields(before: ProjectConfig, after: ProjectConfig) -> tuple[str, ...]:
    return tuple(field for field in RUNTIME_SYNC_FIELDS if getattr(before, field) != getattr(after, field))


def _config_from_payload(payload: dict[str, Any], *, path: Path) -> ProjectConfig:
    # An existing partial/legacy file already had an effective model choice.
    # Updating defaults for newly created files must not silently migrate it.
    default = ProjectConfig(
        coder_mod=LEGACY_DEFAULT_MODEL,
        revision_coder_mod=LEGACY_DEFAULT_MODEL,
        runtime_mod=LEGACY_DEFAULT_MODEL,
        completion_mod=LEGACY_DEFAULT_MODEL,
        adversary_mod=LEGACY_DEFAULT_MODEL,
    )
    coder_mod = _required_string(
        _first_present(payload, ("coder_mod", "coder_model", "model"), default.coder_mod, skip_none=True),
        "coder_model",
        path=path,
    )
    coder_intelligence = _choice(
        _first_present(payload, ("coder_intelligence",), default.coder_intelligence, skip_none=True),
        "coder_intelligence",
        intelligence_choices_for_model(coder_mod),
        path=path,
    )
    revision_coder_mod = _required_string(
        _first_present(payload, ("revision_coder_mod",), coder_mod, skip_none=True),
        "revision_coder_mod",
        path=path,
    )
    legacy_super_mod = _required_string(
        _first_present(payload, ("super_mod", "supervisor_model", "model"), default.runtime_mod, skip_none=True),
        "supervisor_model",
        path=path,
    )
    runtime_mod = _required_string(
        _first_present(payload, ("runtime_mod", "runtime_model"), legacy_super_mod, skip_none=True),
        "runtime_model",
        path=path,
    )
    completion_mod = _required_string(
        _first_present(payload, ("completion_mod", "completion_model"), legacy_super_mod, skip_none=True),
        "completion_model",
        path=path,
    )
    adversary_mod = _required_string(
        _first_present(payload, ("adversary_mod", "adversary_model"), default.adversary_mod, skip_none=True),
        "adversary_model",
        path=path,
    )
    legacy_super_intelligence = _first_present(
        payload,
        ("super_intelligence", "supervisor_intelligence"),
        default.runtime_intelligence,
        skip_none=True,
    )
    return ProjectConfig(
        task=_optional_string(_first_present(payload, ("task", "task_path"), default.task, skip_none=True), "task_path", path=path),
        goal=_bool(payload.get("goal", default.goal), "goal", path=path),
        goal_adversary_after_returns=_non_negative_int(
            payload.get("goal_adversary_after_returns", default.goal_adversary_after_returns),
            "goal_adversary_after_returns",
            path=path,
        ),
        goal_runtime=_bool(payload.get("goal_runtime", default.goal_runtime), "goal_runtime", path=path),
        coder_mod=coder_mod,
        revision_coder_enabled=_bool(
            payload.get("revision_coder_enabled", default.revision_coder_enabled),
            "revision_coder_enabled",
            path=path,
        ),
        revision_coder_mod=revision_coder_mod,
        coder_intelligence=coder_intelligence,
        revision_coder_intelligence=_choice(
            _first_present(payload, ("revision_coder_intelligence",), coder_intelligence, skip_none=True),
            "revision_coder_intelligence",
            intelligence_choices_for_model(revision_coder_mod),
            path=path,
        ),
        runtime_mod=runtime_mod,
        completion_mod=completion_mod,
        adversary_mod=adversary_mod,
        runtime_intelligence=_choice(
            _first_present(payload, ("runtime_intelligence",), legacy_super_intelligence, skip_none=True),
            "runtime_intelligence",
            intelligence_choices_for_model(runtime_mod),
            path=path,
        ),
        completion_intelligence=_choice(
            _first_present(payload, ("completion_intelligence",), legacy_super_intelligence, skip_none=True),
            "completion_intelligence",
            intelligence_choices_for_model(completion_mod),
            path=path,
        ),
        adversary_intelligence=_choice(
            _first_present(
                payload,
                ("adversary_intelligence",),
                default.adversary_intelligence,
                skip_none=True,
            ),
            "adversary_intelligence",
            intelligence_choices_for_model(adversary_mod),
            path=path,
        ),
        speed=_speed_from_payload(payload, default.speed, path=path),
        runtime_enabled=_bool(payload.get("runtime_enabled", default.runtime_enabled), "runtime_enabled", path=path),
        async_tools=_bool(payload.get("async_tools", default.async_tools), "async_tools", path=path),
        no_need_for_context=_no_need_for_context_config(
            payload.get("no_need_for_context", default.no_need_for_context.to_json_data()), path=path),
        windows_native_root_read=_bool(payload.get("windows_native_root_read", default.windows_native_root_read), "windows_native_root_read", path=path),
        cheap_runtime=_bool(
            _first_present(payload, ("cheap_runtime", "cheap_runtime_enabled"), default.cheap_runtime),
            "cheap_runtime",
            path=path,
        ),
        log_distiller=_log_distiller_config(payload.get("log_distiller", default.log_distiller.to_json_data()), path=path),
        describer=_describer_config(payload.get("describer", default.describer.to_json_data()), path=path,
                                    runtime_mod=runtime_mod),
        run_map=(default.run_map if payload.get("run_map") is None
                 else _choice(payload["run_map"], "run_map", RUN_MAP_CHOICES, path=path)),
        start_over=_bool(payload.get("start_over", default.start_over), "start_over", path=path),
        completion_review=_bool(
            _first_present(
                payload,
                ("completion_review", "completion_review_enabled"),
                default.completion_review,
            ),
            "completion_review",
            path=path,
        ),
        adversary=_adversary_from_payload(payload, default.adversary, path=path),
        adversary_runs=_adversary_runs_from_payload(payload, default.adversary_runs, path=path),
        completion_returns_before_adversary=_review_limit(
            _first_present(
                payload,
                ("max_completion_returns_before_adversary", "max_completion_returns_per_generation"),
                default.completion_returns_before_adversary,
            ),
            "max_completion_returns_before_adversary",
            path=path,
        ),
        completion_returns_after_adversary=_review_limit(
            payload.get(
                "max_completion_returns_after_adversary",
                default.completion_returns_after_adversary,
            ),
            "max_completion_returns_after_adversary",
            path=path,
        ),
        clean=_bool(payload.get("clean", default.clean), "clean", path=path),
        protected_path=tuple(
            _string_list(
                _first_present(payload, ("protected_path", "protected_paths"), default.protected_path, skip_none=True),
                "protected_paths",
                path=path,
            )
        ),
        multi_agent=_multi_agent_config(
            payload.get("multi_agent", default.multi_agent.to_json_data()),
            path=path,
            field_name="multi_agent",
        ),
        completion_multi_agent=_multi_agent_config(
            payload.get(
                "completion_multi_agent",
                default.completion_multi_agent.to_json_data(),
            ),
            path=path,
            field_name="completion_multi_agent",
        ),
        adversary_multi_agent=_multi_agent_config(
            payload.get(
                "adversary_multi_agent",
                default.adversary_multi_agent.to_json_data(),
            ),
            path=path,
            field_name="adversary_multi_agent",
        ),
        api_fallback=_api_fallback_config(payload.get("api_fallback", {}), path=path),
    )


API_FALLBACK_ROLES = ("coder", "revision_coder", "runtime", "completion", "adversary", "describer")


def _api_fallback_config(value: Any, *, path: Path) -> dict[str, str]:
    """Role -> explicit Pi provider/model. Never a subscription route: a fallback is API billing by definition."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ProjectConfigError(f"{path}: api_fallback must map roles to provider/model ids")
    from supervisor.runtime.models import ModelSelectionError, parse_model_selection
    result: dict[str, str] = {}
    for role, model in value.items():
        if role not in API_FALLBACK_ROLES:
            raise ProjectConfigError(f"{path}: api_fallback.{role} is not a role; use "
                                     + ", ".join(API_FALLBACK_ROLES))
        if model is None:
            continue
        try:
            selection = parse_model_selection(model)
        except ModelSelectionError as exc:
            raise ProjectConfigError(f"{path}: api_fallback.{role}: {exc}") from exc
        if selection.engine != "pi" or selection.billing_route != "provider-api":
            raise ProjectConfigError(f"{path}: api_fallback.{role} must be an explicit API provider/model "
                                     "(for example anthropic/claude-haiku-4-5), not a subscription route")
        result[role] = model
    return result


def _first_present(payload: dict[str, Any], keys: tuple[str, ...], default: Any, *, skip_none: bool = False) -> Any:
    for key in keys:
        if key in payload and (not skip_none or payload[key] is not None):
            return payload[key]
    return default


def _optional_string(value: Any, field: str, *, path: Path) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    raise ProjectConfigError(f"invalid Bello config at {path}: {field} must be a string or null")


def _required_string(value: Any, field: str, *, path: Path) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise ProjectConfigError(f"invalid Bello config at {path}: {field} must be a non-empty string")


def _choice(value: Any, field: str, choices: tuple[str, ...], *, path: Path) -> str:
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in choices:
            return normalized
    expected = ", ".join(choices)
    raise ProjectConfigError(f"invalid Bello config at {path}: {field} must be one of: {expected}")


def _speed_from_payload(payload: dict[str, Any], default: str, *, path: Path) -> str:
    if payload.get("speed") is not None:
        return _choice(payload["speed"], "speed", SPEED_CHOICES, path=path)
    if "fast" in payload:
        return "fast" if _bool(payload["fast"], "fast", path=path) else "usual"
    return default


def _adversary_from_payload(payload: dict[str, Any], default: bool, *, path: Path) -> bool:
    if "max_adversary_runs" in payload and _adversary_runs_value(payload["max_adversary_runs"], path=path) == 0:
        return False
    if "adversary" in payload:
        return _bool(payload["adversary"], "adversary", path=path)
    if "max_adversary_runs" in payload:
        return _adversary_runs_value(payload["max_adversary_runs"], path=path) > 0
    return default


def _adversary_runs_from_payload(payload: dict[str, Any], default: int, *, path: Path) -> int:
    if "max_adversary_runs" in payload:
        return _adversary_runs_value(payload["max_adversary_runs"], path=path)
    return default


def _adversary_runs_value(value: Any, *, path: Path) -> int:
    return _non_negative_int(value, "max_adversary_runs", path=path)


def _review_limit(value: Any, field: str, *, path: Path) -> ReviewLimit:
    try:
        return normalize_review_limit(value)
    except ValueError as exc:
        raise ProjectConfigError(f"invalid Bello config at {path}: {field} {exc}") from exc


def _non_negative_int(value: Any, field: str, *, path: Path) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    raise ProjectConfigError(f"invalid Bello config at {path}: {field} must be a non-negative integer")


def _configured_model(value: Any, field: str, *, path: Path) -> str:
    value = _required_string(value, field, path=path)
    if value in SUPPORTED_MODEL_CHOICES or value in REMOVED_CODEX_MODELS:
        # A removed model still loads so `bello config` can show its validation error.
        return value
    if "/" in value:
        from supervisor.runtime.models import ModelSelectionError, parse_model_selection
        try:
            parse_model_selection(value)
            return value
        except ModelSelectionError as exc:
            raise ProjectConfigError(f"invalid Bello config at {path}: {field}: {exc}") from exc
    raise ProjectConfigError(f"invalid Bello config at {path}: {field} must use a supported model or explicit provider/model id")


def _positive_int(value: Any, field: str, *, path: Path) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    raise ProjectConfigError(f"invalid Bello config at {path}: {field} must be a positive integer")


def _bool(value: Any, field: str, *, path: Path) -> bool:
    if isinstance(value, bool):
        return value
    raise ProjectConfigError(f"invalid Bello config at {path}: {field} must be true or false")


def _string_list(value: Any, field: str, *, path: Path) -> list[str]:
    if not isinstance(value, list | tuple):
        raise ProjectConfigError(f"invalid Bello config at {path}: {field} must be a list of strings")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ProjectConfigError(f"invalid Bello config at {path}: {field} must be a list of strings")
        stripped = item.strip()
        if stripped:
            result.append(stripped)
    return result


def _multi_agent_config(
    value: Any,
    *,
    path: Path,
    field_name: str = "multi_agent",
) -> MultiAgentConfig:
    if not isinstance(value, dict):
        raise ProjectConfigError(
            f"invalid Bello config at {path}: {field_name} must be an object"
        )
    defaults = MultiAgentConfig()
    enabled = _bool(
        value.get("enabled", defaults.enabled),
        f"{field_name}.enabled",
        path=path,
    )
    max_concurrent = _positive_int(
        value.get("max_concurrent", defaults.max_concurrent),
        f"{field_name}.max_concurrent",
        path=path,
    )

    raw_default = value.get("default", defaults.default.to_json_data())
    if not isinstance(raw_default, dict):
        raise ProjectConfigError(
            f"invalid Bello config at {path}: {field_name}.default must be an object"
        )
    default_model = _configured_model(
        raw_default.get("model", defaults.default.model),
        f"{field_name}.default.model",
        path=path,
    )
    default_intelligence = _choice(
        raw_default.get("intelligence", defaults.default.intelligence),
        f"{field_name}.default.intelligence",
        intelligence_choices_for_model(default_model),
        path=path,
    )

    raw_allowed = value.get("allowed", defaults.to_json_data()["allowed"])
    if not isinstance(raw_allowed, dict):
        raise ProjectConfigError(
            f"invalid Bello config at {path}: {field_name}.allowed must be an object"
        )
    allowed: dict[str, tuple[str, ...]] = {}
    for raw_model, raw_efforts in raw_allowed.items():
        model = _configured_model(
            raw_model,
            f"{field_name}.allowed model",
            path=path,
        )
        if not isinstance(raw_efforts, list | tuple) or not raw_efforts:
            raise ProjectConfigError(
                f"invalid Bello config at {path}: {field_name}.allowed.{model} must be a non-empty list"
            )
        efforts: list[str] = []
        for raw_effort in raw_efforts:
            effort = _choice(
                raw_effort,
                f"{field_name}.allowed.{model}",
                intelligence_choices_for_model(model),
                path=path,
            )
            if effort not in efforts:
                efforts.append(effort)
        allowed[model] = tuple(efforts)
    if not allowed:
        raise ProjectConfigError(
            f"invalid Bello config at {path}: {field_name}.allowed must not be empty"
        )
    if default_intelligence not in allowed.get(default_model, ()):
        raise ProjectConfigError(
            f"invalid Bello config at {path}: {field_name}.default must be included in {field_name}.allowed"
        )
    return MultiAgentConfig(
        enabled=enabled,
        max_concurrent=max_concurrent,
        default=SubagentDefaultConfig(model=default_model, intelligence=default_intelligence),
        allowed=allowed,
    )


def _runtime_config_from_project_config(project_root: Path, config: ProjectConfig):
    from supervisor.schemas import BelloConfig

    return BelloConfig(
        project_root=str(project_root.resolve()),
        **_runtime_updates_for_fields(config, RUNTIME_SYNC_FIELDS),
    )


def _runtime_updates_for_fields(config: ProjectConfig, fields: Iterable[str]) -> dict[str, Any]:
    selected = set(fields)
    updates: dict[str, Any] = {}
    if "goal" in selected:
        updates["goal"] = config.goal
    if "goal_adversary_after_returns" in selected:
        updates["goal_adversary_after_returns"] = config.goal_adversary_after_returns
    if "goal_runtime" in selected:
        updates["goal_runtime"] = config.goal_runtime
    if "task" in selected:
        updates["task"] = config.task
        updates["task_path"] = config.task or ""
    model_fields = {"coder_mod", "runtime_mod", "completion_mod", "adversary_mod"}
    if "coder_mod" in selected:
        updates["coder_mod"] = config.coder_mod
        updates["coder_model"] = config.coder_mod
    if "revision_coder_enabled" in selected:
        updates["revision_coder_enabled"] = config.revision_coder_enabled
    if "revision_coder_mod" in selected:
        updates["revision_coder_mod"] = config.revision_coder_mod
    if "runtime_mod" in selected:
        updates["runtime_mod"] = config.runtime_mod
        updates["runtime_model"] = config.runtime_mod
        updates["super_mod"] = config.runtime_mod
        updates["supervisor_model"] = config.runtime_mod
    if "completion_mod" in selected:
        updates["completion_mod"] = config.completion_mod
        updates["completion_model"] = config.completion_mod
    if "adversary_mod" in selected:
        updates["adversary_mod"] = config.adversary_mod
        updates["adversary_model"] = config.adversary_mod
    if selected.intersection(model_fields):
        shared_models = {config.coder_mod, config.runtime_mod, config.completion_mod}
        updates["model"] = config.coder_mod if len(shared_models) == 1 else None
    if "coder_intelligence" in selected:
        updates["coder_intelligence"] = config.coder_intelligence
    if "revision_coder_intelligence" in selected:
        updates["revision_coder_intelligence"] = config.revision_coder_intelligence
    if "runtime_intelligence" in selected:
        updates["runtime_intelligence"] = config.runtime_intelligence
        updates["super_intelligence"] = config.runtime_intelligence
        updates["supervisor_intelligence"] = config.runtime_intelligence
    if "completion_intelligence" in selected:
        updates["completion_intelligence"] = config.completion_intelligence
    if "adversary_intelligence" in selected:
        updates["adversary_intelligence"] = config.adversary_intelligence
    if "speed" in selected:
        updates["speed"] = config.speed
        updates["fast"] = config.fast
    if "runtime_enabled" in selected:
        updates["runtime_enabled"] = config.runtime_enabled
    if "async_tools" in selected:
        updates["async_tools"] = config.async_tools
    if "no_need_for_context" in selected:
        updates["no_need_for_context"] = config.no_need_for_context.to_json_data()
    if "windows_native_root_read" in selected:
        updates["windows_native_root_read"] = config.windows_native_root_read
    if selected.intersection({"cheap_runtime", "runtime_enabled", "goal", "goal_runtime"}):
        updates["cheap_runtime"] = config.effective_cheap_runtime
    if "log_distiller" in selected:
        updates["log_distiller"] = config.log_distiller.to_json_data()
    if "describer" in selected:
        updates["describer"] = config.describer.to_json_data()
    if "run_map" in selected:
        updates["run_map"] = config.run_map
        updates[RUN_MAP_DEFAULT_FIELD] = "off"
    if "start_over" in selected:
        updates["start_over"] = config.start_over
    if "clean" in selected:
        updates["clean"] = config.clean
    if "protected_path" in selected:
        updates["protected_path"] = list(config.protected_path)
        updates["protected_paths"] = list(config.protected_path)
    if "multi_agent" in selected:
        updates["multi_agent"] = config.multi_agent.to_json_data()
    if "completion_multi_agent" in selected:
        updates["completion_multi_agent"] = config.completion_multi_agent.to_json_data()
    if "adversary_multi_agent" in selected:
        updates["adversary_multi_agent"] = config.adversary_multi_agent.to_json_data()
    if "api_fallback" in selected:
        updates["api_fallback"] = dict(config.api_fallback)
    if "completion_review" in selected:
        updates["completion_review_enabled"] = config.completion_review
    if selected.intersection({"adversary", "adversary_runs"}):
        updates["adversary"] = config.adversary
        updates["max_adversary_runs"] = config.adversary_runs if config.adversary else 0
    if "completion_returns_before_adversary" in selected:
        updates["max_completion_returns_before_adversary"] = config.completion_returns_before_adversary
    if "completion_returns_after_adversary" in selected:
        updates["max_completion_returns_after_adversary"] = config.completion_returns_after_adversary
    return updates
