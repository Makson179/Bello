"""Offline configuration checks shared by ``bello config`` and run preflight.

Pure functions only: no login, model request, or engine start. They read a
ProjectConfig and a model catalog the editor already obtained through normal
engine discovery. They mirror the deterministic parts of run preflight:

* which role and subagent profiles are active (``preflight_profiles`` is the one
  enumeration used by both the editor and ``BelloController._runtime_preflight``);
* model availability for the signed-in accounts;
* the advertised efforts of each exact profile, including models that advertise
  none (known-empty) as opposed to a missing catalog (unknown);
* Bello Fast: the OpenAI/Codex ``priority`` service tier that preflight requests
  for every active profile.

A green result means only "these offline checks pass"; login, sandbox and
structured-output checks still run when a task starts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import re
from typing import Any, Iterable, Literal, Mapping

from supervisor.project_config import MultiAgentConfig, NoNeedForContextConfig, ProjectConfig, removed_model_message
from supervisor.runtime.engine_status import ENGINE_LABELS, EngineFailure, classify_engine_failure
from supervisor.runtime.models import NO_EFFORT, ModelSelectionError, parse_model_selection


# Bello's effort order, lowest to highest. Unsupported values are clamped toward
# the nearest supported level that does not exceed the previous choice.
EFFORT_ORDER = ("off", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
# The Claude Code backend's engine contract (supervisor.runtime.claude.SUPPORTED_EFFORTS).
CLAUDE_CODE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
FAST_SERVICE_TIER = "priority"
FAST_HELP = (
    "fast requests Bello Fast: the OpenAI/Codex priority service tier (billed at that tier's rates) for coder, "
    "revision-coder, runtime and completion-review turns and the subagents they start. It is not Smart Execution "
    "(async-tools) and not Claude Code's differently named fast mode. Preflight requires the tier for every active "
    "role and allowed subagent profile; Claude Code subscription models do not offer it. usual leaves the tier unset."
)

# Official Codex notice checked 2026-12-14 (developers.openai.com/codex/models).
# This is guidance, not an API deprecation or permission to replace the user's
# saved subscription profile. Models Bello removed fail validation instead
# (project_config.removed_model_message).
GPT_55_CODEX_RETIREMENT_DATE = "2026-10-14"
GPT_55_CODEX_RETIREMENT_URL = "https://developers.openai.com/codex/models#gpt-55-retirement"


def model_retirement_notice(model: str) -> str | None:
    try:
        selection = parse_model_selection(model)
    except ModelSelectionError:
        return None
    if selection.provider != "openai-codex":
        return None
    if selection.model == "gpt-5.5":
        return (
            "GPT-5.5 retired from Codex with ChatGPT sign-in on October 14, 2026. "
            "The OpenAI API is unaffected. OpenAI names GPT-6.2 Sol (gpt-6.2-sol) as the replacement on Plus, "
            "Pro, Business, Enterprise and Edu, and GPT-6 Luna (gpt-6-luna) on Free and Go; choose one advertised "
            "for your account and client. The saved model and subscription billing route are kept. "
            + GPT_55_CODEX_RETIREMENT_URL
        )
    return None


# --- Active profiles ---------------------------------------------------------------------


@dataclass(frozen=True)
class ProfileUse:
    """One (model, effort) profile that a run validates before model work."""

    role: str
    model: str
    effort: str
    model_setting: str
    effort_setting: str


def preflight_profiles(
    *,
    coder: tuple[str, str],
    completion: tuple[str, str] | None = None,
    revision_coder: tuple[str, str] | None = None,
    adversary: tuple[str, str] | None = None,
    runtime: tuple[str, str] | None = None,
    policies: Iterable[tuple[str, Any]] = (),
) -> tuple[ProfileUse, ...]:
    """The exact profiles run preflight validates, in preflight order.

    ``policies`` are (config field, MultiAgentConfig) pairs for active roles;
    disabled policies contribute nothing.
    """
    uses = [ProfileUse("coder", coder[0], coder[1], "coder_mod", "coder_intelligence")]
    if completion is not None:
        uses.append(ProfileUse("completion", *completion, "completion_mod", "completion_intelligence"))
    if revision_coder is not None:
        uses.append(ProfileUse("revision-coder", *revision_coder, "revision_coder_mod", "revision_coder_intelligence"))
    if adversary is not None:
        uses.append(ProfileUse("adversary", *adversary, "adversary_mod", "adversary_intelligence"))
    for field_name, policy in policies:
        if not getattr(policy, "enabled", False):
            continue
        for model, efforts in policy.allowed.items():
            key = f"{field_name}_allowed:{model}"
            uses.extend(ProfileUse("subagent", model, effort, key, key) for effort in efforts)
    if runtime is not None:
        uses.append(ProfileUse("runtime", *runtime, "runtime_mod", "runtime_intelligence"))
    return tuple(uses)


def adversary_active(config: ProjectConfig) -> bool:
    return bool(config.adversary and config.adversary_runs > 0)


def project_profiles(config: ProjectConfig) -> tuple[ProfileUse, ...]:
    """Active profiles of a saved configuration, as a run would check them."""
    adversary = adversary_active(config)
    # Goal makes completion review mandatory; goal_runtime decides its runtime supervision.
    completion_review = config.effective_completion_review
    review = completion_review or adversary
    policies: list[tuple[str, MultiAgentConfig]] = [("multi_agent", config.multi_agent)]
    if completion_review:
        policies.append(("completion_multi_agent", config.completion_multi_agent))
    if adversary:
        policies.append(("adversary_multi_agent", config.adversary_multi_agent))
    return preflight_profiles(
        coder=(config.coder_mod, config.coder_intelligence),
        completion=(config.completion_mod, config.completion_intelligence) if completion_review else None,
        revision_coder=((config.revision_coder_mod, config.revision_coder_intelligence)
                        if config.revision_coder_enabled and review else None),
        adversary=(config.adversary_mod, config.adversary_intelligence) if adversary else None,
        runtime=(config.runtime_mod, config.runtime_intelligence) if config.effective_runtime_enabled else None,
        policies=policies,
    )


# --- Catalog -----------------------------------------------------------------------------


@dataclass(frozen=True)
class CatalogModel:
    qualified_id: str
    engine: str
    efforts: tuple[str, ...] | None  # None: not advertised (unknown); (): advertises none
    default_effort: str | None = None
    supports_service_tier: bool | None = None
    service_tiers: tuple[str, ...] | None = None
    display_name: str | None = None
    description: str | None = None
    resolved_model: str | None = None
    alias: bool = False
    hidden: bool = False  # the engine keeps it out of its own list: usable, never offered as a new choice


@dataclass(frozen=True)
class ModelCatalog:
    """What discovery established, keeping unknown distinct from empty."""

    models: Mapping[str, CatalogModel] = field(default_factory=dict)
    failures: Mapping[str, EngineFailure] = field(default_factory=dict)
    discovered: bool = False
    discovery_error: str | None = None

    def get(self, model: str) -> CatalogModel | None:
        entry = self.models.get(model)
        if entry is None and "/" not in model:
            try:
                entry = self.models.get(parse_model_selection(model).qualified)
            except ModelSelectionError:
                return None
        return entry

    def available(self, model: str) -> bool:
        return self.get(model) is not None


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _clean_text(value: Any, limit: int = 160) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(_CONTROL.sub(" ", value).split())
    if not text:
        return None
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _string_tuple(value: Any) -> tuple[str, ...] | None:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return None
    return tuple(dict.fromkeys(value))


def catalog_entry(descriptor: Mapping[str, Any]) -> CatalogModel | None:
    """Normalize one model/list descriptor; unavailable descriptors are ignored."""
    if descriptor.get("configured") is False or descriptor.get("available") is False:
        return None
    qualified = descriptor.get("qualifiedId")
    if not isinstance(qualified, str):
        return None
    try:
        selection = parse_model_selection(qualified)
    except ModelSelectionError:
        return None
    default = descriptor.get("defaultEffort", descriptor.get("defaultReasoningEffort"))
    supports_tier = descriptor.get("supportsServiceTier")
    resolved = descriptor.get("resolvedModel")
    return CatalogModel(
        qualified_id=selection.qualified,
        engine=selection.engine,
        efforts=_string_tuple(descriptor.get("supportedEfforts")),
        default_effort=default if isinstance(default, str) else None,
        supports_service_tier=supports_tier if isinstance(supports_tier, bool) else None,
        service_tiers=_string_tuple(descriptor.get("supportedServiceTiers")),
        display_name=_clean_text(descriptor.get("displayName") or descriptor.get("name"), 60),
        description=_clean_text(descriptor.get("description")),
        resolved_model=resolved if isinstance(resolved, str) and resolved else None,
        alias=descriptor.get("alias") is True or (
            selection.engine == "claude-code" and isinstance(resolved, str) and bool(resolved)
            and resolved != selection.model
        ),
        hidden=descriptor.get("hidden") is True or descriptor.get("visibility") == "hidden",
    )


def catalog_from_model_list(response: Mapping[str, Any] | None, *, error: str | None = None) -> ModelCatalog:
    """Build the editor catalog from a RuntimeClient model/list response."""
    if response is None:
        # Discovery did not run or failed as a whole: every model is unknown.
        return ModelCatalog(discovered=False, discovery_error=error)
    models: dict[str, CatalogModel] = {}
    for descriptor in response.get("data", []) if isinstance(response.get("data"), list) else []:
        if not isinstance(descriptor, dict):
            continue
        entry = catalog_entry(descriptor)
        if entry is not None:
            models.setdefault(entry.qualified_id, entry)
    failures: dict[str, EngineFailure] = {}
    reasons = response.get("unavailableReasons")
    raw = response.get("unavailableEngines")
    for engine, message in (raw.items() if isinstance(raw, dict) else ()):
        reason = reasons.get(engine) if isinstance(reasons, dict) else None
        if isinstance(reason, dict) and reason.get("kind") in {"login", "dependency", "unsupported-setting", "unavailable"} \
                and isinstance(reason.get("summary"), str):
            failures[engine] = EngineFailure(engine, reason["kind"], reason["summary"],
                                             reason.get("action") if isinstance(reason.get("action"), str) else None)
        else:
            failures[engine] = classify_engine_failure(engine, message)
    return ModelCatalog(models=models, failures=failures, discovered=True)


# --- Human-readable model identity -------------------------------------------------------


_CLAUDE_ID = re.compile(
    r"claude-(?P<family>[a-z]+)-(?P<major>\d{1,2})(?:-(?P<minor>\d{1,2}))?(?:-(?P<date>\d{8}))?(?P<suffix>\[[a-z0-9]+\])?\Z"
)


def claude_model_name(model_id: str) -> str | None:
    """`claude-sonnet-5-5` -> `Sonnet 5.5`; `claude-opus-5-5[1m]` -> `Opus 5.5 [1m]`."""
    match = _CLAUDE_ID.fullmatch(model_id)
    if match is None:
        return None
    version = match["major"] + (f".{match['minor']}" if match["minor"] else "")
    suffix = f" {match['suffix']}" if match["suffix"] else ""
    return f"{match['family'].title()} {version}{suffix}"


def model_label(model: str, catalog: ModelCatalog | None) -> str:
    """Exact identity first; floating aliases show what they resolve to now."""
    try:
        selection = parse_model_selection(model)
    except ModelSelectionError:
        return model
    if selection.engine == "acp":
        # The harness's own model name, as it reported it over ACP ("Haiku 5.5 (Claude Agent (ACP))").
        entry = catalog.get(model) if catalog is not None else None
        return f"{entry.display_name} - {model}" if entry is not None and entry.display_name else model
    if selection.engine != "claude-code":
        return model
    entry = catalog.get(model) if catalog is not None else None
    if entry is not None and entry.alias and entry.resolved_model:
        name = claude_model_name(entry.resolved_model)
        target = f"{name} ({entry.resolved_model})" if name else entry.resolved_model
        return f"{model} - alias, now {target}"
    name = claude_model_name(selection.model)
    return f"{name} - {model}" if name else model


def model_detail(model: str, catalog: ModelCatalog | None) -> str:
    """One sentence for the focused model row's help text."""
    entry = catalog.get(model) if catalog is not None else None
    try:
        selection = parse_model_selection(model)
    except ModelSelectionError:
        return ""
    parts: list[str] = []
    if selection.engine == "acp":
        from supervisor.runtime.acp_harness import harness_for_provider
        try:
            label = harness_for_provider(selection.provider).label
        except KeyError:
            label = "an unknown ACP harness"
        parts.append(f"{model} runs on {label} with your subscription in that harness; an acp-* id never reaches an "
                     "API provider. An API fallback is used only if you set api_fallback for the role.")
    if selection.engine == "claude-code":
        parts.append(f"{model} uses your Claude subscription through the official Claude Code CLI "
                     "(anthropic/<model> would be API billing through Pi).")
        if entry is not None and entry.alias and entry.resolved_model:
            parts.append(f"It is a floating alias: Claude Code currently resolves it to {entry.resolved_model}; "
                         "a future CLI may resolve it to a newer model. Choose the exact id to pin it.")
    if entry is not None and entry.description:
        parts.append(f"Catalog note: {entry.description}.")
    if entry is not None and entry.hidden:
        parts.append("Its engine hides it from its own model list; Bello lists it because this project uses it.")
    if entry is not None and entry.efforts == ():
        parts.append(f"It advertises no effort setting; use effort '{NO_EFFORT}' (Bello sends none).")
    return " ".join(parts)


# --- Effort policy ----------------------------------------------------------------------


def choose_effort(current: str, supported: tuple[str, ...], *, advertised_default: str | None = None) -> str:
    """Pick the effort kept after a model change.

    Keep a supported effort. A model with no effort levels uses ``default``.
    Otherwise take the nearest supported level that does not exceed the previous
    one (the lowest level if none is lower), so a change never raises cost to
    the maximum. Coming from ``default`` (no effort), use the model's advertised
    default, else ``high`` (Bello's subagent default), else the middle level.
    """
    if not supported:
        return NO_EFFORT
    if current in supported:
        return current
    if current not in EFFORT_ORDER:
        if advertised_default in supported:
            return advertised_default
        if "high" in supported:
            return "high"
        return supported[len(supported) // 2]
    rank = EFFORT_ORDER.index(current)
    ranked = [effort for effort in supported if effort in EFFORT_ORDER]
    lower = [effort for effort in ranked if EFFORT_ORDER.index(effort) <= rank]
    if lower:
        return max(lower, key=EFFORT_ORDER.index)
    if ranked:
        return min(ranked, key=EFFORT_ORDER.index)
    return supported[0]


# --- Validation --------------------------------------------------------------------------


IssueLevel = Literal["error", "warning"]
IssueCategory = Literal["availability", "effort", "fast", "triage", "dependency", "retirement", "describer",
                        "fallback", "context", "workspace", "run"]


@dataclass(frozen=True)
class ConfigIssue:
    level: IssueLevel
    category: IssueCategory
    title: str
    message: str
    settings: tuple[str, ...]


@dataclass(frozen=True)
class ConfigReport:
    issues: tuple[ConfigIssue, ...]
    verified: bool
    failures: tuple[EngineFailure, ...] = ()
    discovery_error: str | None = None

    @property
    def errors(self) -> tuple[ConfigIssue, ...]:
        return tuple(issue for issue in self.issues if issue.level == "error")

    @property
    def warnings(self) -> tuple[ConfigIssue, ...]:
        return tuple(issue for issue in self.issues if issue.level == "warning")

    def for_setting(self, key: str) -> tuple[ConfigIssue, ...]:
        found = [issue for issue in self.issues if key in issue.settings]
        return tuple(sorted(found, key=lambda issue: issue.level != "error"))


def fast_support(model: str, entry: CatalogModel | None) -> Literal["supported", "unsupported", "unknown"]:
    """Whether preflight's ``serviceTier: priority`` is accepted for this profile."""
    try:
        engine = parse_model_selection(model).engine
    except ModelSelectionError:
        return "unknown"
    if entry is not None and entry.supports_service_tier is False:
        return "unsupported"
    if entry is not None and entry.supports_service_tier is True:
        if entry.service_tiers is None or FAST_SERVICE_TIER in entry.service_tiers:
            return "supported"
        return "unsupported"
    if engine == "claude-code":
        return "unsupported"  # the backend rejects any service tier
    if engine == "codex":
        return "supported"  # the native Codex backend accepts priority for exact subscription models
    return "unknown"


def _engine_label(model: str) -> str:
    try:
        return ENGINE_LABELS.get(parse_model_selection(model).engine, "its engine")
    except ModelSelectionError:
        return "its engine"


def validate_project_config(
    config: ProjectConfig,
    catalog: ModelCatalog | None,
    *,
    triage_model: str | None = None,
) -> ConfigReport:
    """Offline checks that a run's preflight would fail deterministically."""
    catalog = catalog or ModelCatalog()
    issues: list[ConfigIssue] = []
    uses = project_profiles(config)
    by_model: dict[str, list[ProfileUse]] = {}
    for use in uses:
        by_model.setdefault(use.model, []).append(use)

    for model, model_uses in by_model.items():
        settings = tuple(dict.fromkeys(use.model_setting for use in model_uses))
        try:
            selection = parse_model_selection(model)
        except ModelSelectionError as exc:
            issues.append(ConfigIssue("error", "availability", "Invalid model id", f"{model}: {exc}", settings))
            continue
        if removed := removed_model_message(model):
            issues.append(ConfigIssue("error", "retirement", "Model removed from Bello", removed, settings))
            continue
        if notice := model_retirement_notice(model):
            issues.append(ConfigIssue("warning", "retirement", "Codex model retirement", notice, settings))
        entry = catalog.get(model)
        if entry is None and catalog.discovered:
            failure = catalog.failures.get(selection.engine)
            if failure is not None:
                message = f"{model} is unavailable because {failure.text()}"
            else:
                message = (f"{model} is not advertised by {ENGINE_LABELS.get(selection.engine, selection.engine)} "
                           "for the signed-in account.")
                if selection.engine == "claude-code" and selection.model.endswith("[1m]"):
                    message += (" The current Claude Code catalog does not list this 1M-context id. Bello keeps "
                                "the saved value and does not infer a smaller context window from its absence; "
                                "choose a listed model explicitly if you want to change it.")
            issues.append(ConfigIssue(
                "error", "availability", "Saved model unavailable",
                message + " The saved value is kept; nothing is replaced automatically.", settings,
            ))
        issues.extend(_effort_issues(model, selection.engine, entry, model_uses))

    if config.fast:
        unsupported: list[ProfileUse] = []
        unknown: list[ProfileUse] = []
        for model, model_uses in by_model.items():
            support = fast_support(model, catalog.get(model))
            if support == "unsupported":
                unsupported.extend(model_uses)
            elif support == "unknown":
                unknown.extend(model_uses)
        if unsupported:
            models = list(dict.fromkeys(use.model for use in unsupported))
            issues.append(ConfigIssue(
                "error", "fast", "Fast not available",
                "speed=fast requests the OpenAI/Codex priority service tier for every active profile, but "
                + ", ".join(f"{model} ({_engine_label(model)})" for model in models)
                + " does not offer it. Choose speed usual, or use models that advertise the tier. Bello does "
                "not substitute another provider, model or speed.",
                ("speed", *dict.fromkeys(use.model_setting for use in unsupported)),
            ))
        if unknown and catalog.discovered:
            models = list(dict.fromkeys(use.model for use in unknown))
            issues.append(ConfigIssue(
                "warning", "fast", "Fast not verified",
                "The catalog does not state whether " + ", ".join(models) + " offers the priority service tier; "
                "preflight will check it before any model work.",
                ("speed", *dict.fromkeys(use.model_setting for use in unknown)),
            ))

    if config.log_distiller.enabled:
        # Run start installs the missing optional packages before any model work; it stops only
        # where Bello cannot install into its environment.
        from supervisor.runtime.dependency_install import DISTILLER_EXTRA, distiller_plan, install_refusal

        plan = distiller_plan()
        refusal = install_refusal(DISTILLER_EXTRA) if plan is not None else None
        if refusal is not None:
            issues.append(ConfigIssue("error", "dependency", "Distiller dependencies missing", refusal,
                                      ("log_distiller_enabled",)))
        elif plan is not None:
            issues.append(ConfigIssue("warning", "dependency", "Distiller packages install on first use",
                                      f"The first run with the log distiller installs {plan} into Bello's "
                                      "environment.", ("log_distiller_enabled",)))

    if config.effective_cheap_runtime and catalog.discovered:
        model = triage_model or _default_triage_model(config.runtime_mod, [use.model for use in uses])
        if model and not catalog.available(model):
            issues.append(ConfigIssue(
                "warning", "triage", "Cheap triage route not connected",
                f"cheap-runtime triage uses {model} ({_engine_label(model)}), which is not connected. The run "
                "continues with the full runtime supervisor for every check (slower and costlier). Set "
                "cheap-runtime false to make that explicit, or connect the triage route.",
                ("cheap_runtime",),
            ))
    issues.extend(context_threshold_issues(config.no_need_for_context, uses))
    issues.extend(_fallback_issues(config, catalog))
    issues.extend(_describer_issues(config, catalog))
    failures = tuple(catalog.failures[name] for name in sorted(catalog.failures))
    return ConfigReport(issues=tuple(issues), verified=catalog.discovered, failures=failures,
                        discovery_error=catalog.discovery_error)


# The smallest No Need For Context threshold per engine. A fresh session of a role with No Need For Context (every
# role but the runtime supervisor) already holds the engine's own prompt, Bello's instructions and the role's first
# request. The largest first request measured on 2026-12-16 (e2e-1216 runs): Claude Code 19,822 tokens, native Codex
# 25,410 and Pi 9,665 (each a completion review's), ACP 20,915 (a Claude Agent completion review's first turn;
# OpenCode and Antigravity report no usage). The minimum is twice that, rounded up to 5,000 tokens, so a fresh
# session fills at most about half of the threshold. Below it a compaction leaves no room and the next one follows
# at once (2026-12-16 run N3: a Claude Code coder at 6,000 compacted 15 times in a row).
CONTEXT_THRESHOLD_MINIMUM = {"claude-code": 40_000, "codex": 55_000, "pi": 20_000, "acp": 45_000}
_CONTEXT_ROLE_NAMES = {"coder": "coder", "completion": "completion review", "revision-coder": "revision coder",
                       "adversary": "adversary", "subagent": "subagents"}


def context_threshold_issues(context: NoNeedForContextConfig, uses: Iterable[ProfileUse]) -> list[ConfigIssue]:
    """An error when No Need For Context is on with a threshold below the minimum of a role's engine.

    The run refuses such a threshold at start the same way (main._resolve_run_settings).
    """
    if not context.enabled:
        return []
    low: dict[str, list[str]] = {}
    for use in uses:
        if use.role not in _CONTEXT_ROLE_NAMES:
            continue  # the runtime supervisor never compacts
        try:
            engine = parse_model_selection(use.model).engine
        except ModelSelectionError:
            continue
        minimum = CONTEXT_THRESHOLD_MINIMUM.get(engine)
        if minimum is not None and context.threshold_tokens < minimum:
            role = f"{_CONTEXT_ROLE_NAMES[use.role]} ({use.model})"
            if role not in low.setdefault(engine, []):
                low[engine].append(role)
    if not low:
        return []
    needed = max(CONTEXT_THRESHOLD_MINIMUM[engine] for engine in low)
    engines = "; ".join(f"{ENGINE_LABELS.get(engine, engine)} needs at least {CONTEXT_THRESHOLD_MINIMUM[engine]:,} "
                        f"tokens for the {', '.join(roles)}" for engine, roles in low.items())
    return [ConfigIssue(
        "error", "context", "No Need For Context threshold too low",
        f"no_need_for_context.threshold_tokens is {context.threshold_tokens:,}, below the minimum of {needed:,} "
        f"tokens for this configuration: {engines}. A fresh session of these roles already fills about half of "
        "that minimum (the engine's own prompt, Bello's instructions and the first request), so a compaction would "
        f"free no room and repeat. Set threshold_tokens to at least {needed:,} (saved, or --context-threshold-tokens "
        "for one run), or turn No Need For Context off.",
        ("no_need_for_context_threshold_tokens",),
    )]


_FALLBACK_ROLE_MODELS = {"coder": "coder_mod", "revision_coder": "revision_coder_mod", "runtime": "runtime_mod",
                         "completion": "completion_mod", "adversary": "adversary_mod"}
_FALLBACK_ROLE_NAMES = {"coder": "coder", "revision_coder": "revision coder", "runtime": "runtime supervisor",
                        "completion": "completion review", "adversary": "adversary", "describer": "describer"}


def _fallback_issues(config: ProjectConfig, catalog: ModelCatalog) -> list[ConfigIssue]:
    """An API fallback is checked only when it would be used, except where it is set on a role not on ACP.

    The run refuses to start with a fallback on a run role that is not on an ACP harness, so that is an
    error here; the describer's is only ignored (the map starts it on its own), so that stays a warning.
    """
    issues: list[ConfigIssue] = []
    for role, fallback in sorted(getattr(config, "api_fallback", {}).items()):
        field = _FALLBACK_ROLE_MODELS.get(role)
        model = (config.describer.model or config.runtime_mod) if role == "describer" else getattr(config, field)
        try:
            on_acp = parse_model_selection(model).engine == "acp"
        except ModelSelectionError:
            on_acp = False
        if not on_acp:
            name = _FALLBACK_ROLE_NAMES.get(role, role)
            refused = role != "describer"
            issues.append(ConfigIssue(
                "error" if refused else "warning", "fallback", "API fallback on a role not on ACP",
                f"api_fallback.{role} ({fallback}) is set for the {name}, which runs on {model}, not on an ACP "
                "harness. An API fallback applies only to roles on ACP harnesses, so "
                + ("a run with this config does not start. Remove the fallback or put the role on an ACP harness."
                   if refused else "this one has no effect."),
                ("api_fallback",),
            ))
        elif catalog.discovered and not catalog.available(fallback):
            issues.append(ConfigIssue(
                "warning", "fallback", "API fallback route not connected",
                f"api_fallback.{role} uses {fallback} ({_engine_label(fallback)}), which is not connected. If the "
                "subscription route stops, the role stops with both reasons. Connect it or remove the fallback.",
                ("api_fallback",),
            ))
    return issues


def _describer_issues(config: ProjectConfig, catalog: ModelCatalog) -> list[ConfigIssue]:
    """The run map's describer never blocks a run: what would make it fail is a warning.

    It runs only next to a run whose map is on and is not part of the run's preflight
    (nor of speed=fast: it never asks for a service tier).
    """
    describer = config.describer
    issues: list[ConfigIssue] = []
    if describer.problem:
        issues.append(ConfigIssue("warning", "describer", "Describer settings partly ignored",
                                  f"The saved describer section could not be used as it is: {describer.problem}. "
                                  "Saving it again writes the values Bello uses.", ("describer_enabled",)))
    if not describer.enabled:
        return issues
    model = describer.effective_model(config.runtime_mod)
    use = ProfileUse("describer", model, describer.effort, "describer_mod", "describer_intelligence")
    try:
        selection = parse_model_selection(model)
    except ModelSelectionError as exc:
        return [*issues, ConfigIssue("warning", "describer", "Describer model id invalid",
                                     f"{model}: {exc}. The run goes on; the map keeps Bello's own titles.", ("describer_mod",))]
    entry = catalog.get(model)
    if entry is None and catalog.discovered:
        return [*issues, ConfigIssue("warning", "describer", "Describer model unavailable",
                                     f"{model} is not advertised for the signed-in account, so the describer would make no "
                                     "description. The run goes on; the map keeps Bello's own titles.", ("describer_mod",))]
    # An effort the model does not offer is not fatal: the describer uses the cheapest one it offers.
    return [*issues, *(ConfigIssue("warning", "describer", issue.title,
                                   issue.message.replace(" Bello will not substitute an effort.", "")
                                   + " The describer uses the cheapest effort the model offers instead.",
                                   issue.settings)
                       for issue in _effort_issues(model, selection.engine, entry, [use]))]


def _effort_issues(model: str, engine: str, entry: CatalogModel | None,
                   uses: list[ProfileUse]) -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []
    for effort in dict.fromkeys(use.effort for use in uses):
        settings = tuple(dict.fromkeys(use.effort_setting for use in uses if use.effort == effort))
        if entry is not None and entry.efforts is not None:
            if not entry.efforts:
                if effort != NO_EFFORT:
                    issues.append(ConfigIssue(
                        "error", "effort", "Effort not advertised",
                        f"{model} advertises no effort setting, so '{effort}' would fail preflight. Choose "
                        f"'{NO_EFFORT}' (Bello sends no effort).", settings,
                    ))
                continue
            if effort == NO_EFFORT:
                if engine == "pi" and entry.default_effort is None:
                    issues.append(ConfigIssue(
                        "error", "effort", "Effort required",
                        f"{model} has no default effort; choose one of: {', '.join(entry.efforts)}.", settings,
                    ))
                continue
            if effort not in entry.efforts:
                issues.append(ConfigIssue(
                    "error", "effort", "Effort not advertised",
                    f"'{effort}' is not advertised for {model}; available: {', '.join(entry.efforts)}. "
                    "Bello will not substitute an effort.", settings,
                ))
        elif engine == "claude-code" and effort != NO_EFFORT and effort not in CLAUDE_CODE_EFFORTS:
            issues.append(ConfigIssue(
                "error", "effort", "Effort not supported",
                f"Claude Code accepts only {', '.join(CLAUDE_CODE_EFFORTS)} (or '{NO_EFFORT}'); '{effort}' would "
                f"fail preflight for {model}.", settings,
            ))
    return issues


def _default_triage_model(runtime_model: str | None = None, run_models: Iterable[str] = ()) -> str | None:
    from supervisor.approval_triage import RUNTIME_TRIAGE_MODEL_ENV, default_triage_model

    value = os.environ.get(RUNTIME_TRIAGE_MODEL_ENV, "").strip()
    return value or default_triage_model(runtime_model, run_models)
