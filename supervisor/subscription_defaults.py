"""Role models for a project that names none, from the subscriptions that are already signed in.

With no saved configuration, or a saved one that names no model for a role, a run asks the official CLIs
which subscriptions are signed in (supervisor/runtime/subscriptions.py) before it creates anything:

* Codex signed in, or its sign-in cannot be told: Bello's Codex defaults, exactly as before.
* Codex not signed in and Claude Code signed in: Claude Code models for every role with no model, chosen
  as the configuration advisor chooses with no stated priority (SELECTION_POLICY.md) from setups Bello's
  end-to-end checks ran: Sonnet 5.5 at medium writes the code, Haiku 5.5 supervises at low and reviews at
  medium. Cheap triage and the run map's describer follow the runtime supervisor to Claude Code by
  themselves (approval_triage.default_triage_model, DescriberConfig.effective_model).
* Neither signed in: the run stops before it creates any state, naming both sign-in commands.

The models chosen are saved with the project's first configuration, so a resumed or later run keeps
them. A model the user set (saved, or a flag for this run) is never replaced, and an API provider is
never chosen: it is used only when the user names it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
from typing import Any, Literal

from supervisor.project_config import (
    MultiAgentConfig,
    ProjectConfig,
    SubagentDefaultConfig,
    project_config_path,
)
from supervisor.runtime import subscriptions
from supervisor.runtime.subscriptions import CLAUDE_CODE, CODEX, SubscriptionStatus

CLAUDE_SONNET = "claude-code/claude-sonnet-5-5"
CLAUDE_HAIKU = "claude-code/claude-haiku-5-5"
# Role -> (model, effort) on a Claude Code subscription. With no stated priority the advisor takes the
# cheapest model still strong for the central reasoning for the coder at medium, an inexpensive one for
# the runtime supervisor at low and a cheaper one sufficient for the judgment for reviews at medium.
# Each profile ran in Bello's end-to-end checks of 2026-12-16 (coder, revision coder and adversary in
# run B, the runtime supervisor at low in the advisor's own run, the completion review in M06).
CLAUDE_CODE_PROFILES: Mapping[str, tuple[str, str]] = {
    "coder": (CLAUDE_SONNET, "medium"),
    "revision_coder": (CLAUDE_SONNET, "medium"),
    "runtime": (CLAUDE_HAIKU, "low"),
    "completion": (CLAUDE_HAIKU, "medium"),
    "adversary": (CLAUDE_HAIKU, "medium"),
}
# Sub-agent pools (off unless turned on): run B's pool.
CLAUDE_CODE_SUBAGENT_DEFAULT = SubagentDefaultConfig(model=CLAUDE_HAIKU, intelligence="medium")
CLAUDE_CODE_SUBAGENT_ALLOWED: Mapping[str, tuple[str, ...]] = {CLAUDE_HAIKU: ("low", "medium"),
                                                                CLAUDE_SONNET: ("medium",)}
ROLE_NAMES = {"coder": "coder", "revision_coder": "revision coder", "runtime": "runtime supervisor",
              "completion": "completion review", "adversary": "adversary"}

# The saved keys that name each role's model and effort, legacy names included, as project_config reads them.
_MODEL_KEYS = {
    "coder": ("coder_mod", "coder_model", "model"),
    "revision_coder": ("revision_coder_mod",),
    "runtime": ("runtime_mod", "runtime_model", "super_mod", "supervisor_model", "model"),
    "completion": ("completion_mod", "completion_model", "super_mod", "supervisor_model", "model"),
    "adversary": ("adversary_mod", "adversary_model"),
}
_EFFORT_KEYS = {
    "coder": ("coder_intelligence",),
    "revision_coder": ("revision_coder_intelligence",),
    "runtime": ("runtime_intelligence", "super_intelligence", "supervisor_intelligence"),
    "completion": ("completion_intelligence", "super_intelligence", "supervisor_intelligence"),
    "adversary": ("adversary_intelligence",),
}
_FIELDS = {role: (f"{role}_mod", f"{role}_intelligence") for role in _MODEL_KEYS}
POOLS = ("multi_agent", "completion_multi_agent", "adversary_multi_agent")
# The outer `bello` process decides once and hands the decision to its watchdog worker.
DECISION_ENV = "BELLO_SUBSCRIPTION_DEFAULTS"

Source = Literal["codex", "claude-code", "unknown"]


class NoSubscriptionSignedIn(RuntimeError):
    """Neither Codex nor Claude Code is signed in, and a role this run needs names no model."""


@dataclass(frozen=True)
class UnsetSettings:
    """What the project leaves to Bello: roles with no model, roles with no effort, sub-agent pool parts."""

    models: frozenset[str] = frozenset()
    efforts: frozenset[str] = frozenset()
    pools: Mapping[str, frozenset[str]] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.models or self.pools)


@dataclass(frozen=True)
class Decision:
    source: Source
    statuses: Mapping[str, SubscriptionStatus]

    def to_env(self) -> str:
        return json.dumps({"source": self.source, "statuses": {
            provider: {"state": status.state, "plan": status.plan, "detail": status.detail}
            for provider, status in self.statuses.items()}}, separators=(",", ":"))

    @classmethod
    def from_env(cls, value: str) -> Decision | None:
        try:
            data = json.loads(value)
            source = data["source"]
            if source not in ("codex", "claude-code", "unknown"):
                return None
            statuses = {provider: SubscriptionStatus(provider, item["state"], plan=item.get("plan"),
                                                     detail=item.get("detail") or "")
                        for provider, item in data.get("statuses", {}).items()}
        except (ValueError, KeyError, TypeError, AttributeError):
            return None
        return cls(source, statuses)


def unset_settings(project_root: Path, *, models: Mapping[str, str | None] | None = None,
                   efforts: Mapping[str, str | None] | None = None) -> UnsetSettings:
    """The roles and sub-agent pool parts neither the saved configuration nor this run's flags set.

    ``models``/``efforts``: this run's flags by role (coder, runtime, completion, adversary).
    """
    payload = _saved_payload(project_root)
    flags, effort_flags = dict(models or {}), dict(efforts or {})

    def saved(keys: tuple[str, ...]) -> bool:
        return any(payload.get(key) is not None for key in keys)

    unset_models = {role for role, keys in _MODEL_KEYS.items() if not saved(keys) and not flags.get(role)}
    unset_efforts = {role for role, keys in _EFFORT_KEYS.items() if not saved(keys) and not effort_flags.get(role)}
    # The revision coder follows a saved coder model and effort, as the saved configuration is read.
    if saved(_MODEL_KEYS["coder"]):
        unset_models.discard("revision_coder")
    if saved(_EFFORT_KEYS["coder"]):
        unset_efforts.discard("revision_coder")
    pools: dict[str, frozenset[str]] = {}
    for pool in POOLS:
        section = payload.get(pool)
        if not isinstance(section, dict):
            pools[pool] = frozenset({"default", "allowed"})
            continue
        default = section.get("default")
        parts = set()
        if not isinstance(default, dict) or default.get("model") is None:
            parts.add("default")
        if section.get("allowed") is None:
            parts.add("allowed")
        if parts:
            pools[pool] = frozenset(parts)
    return UnsetSettings(frozenset(unset_models), frozenset(unset_efforts), pools)


def _saved_payload(project_root: Path) -> dict[str, Any]:
    path = project_config_path(project_root)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # Missing, or unreadable (load_project_config has refused that already).
        return {}
    return payload if isinstance(payload, dict) else {}


def needs_models(unset: UnsetSettings, config: ProjectConfig, *, runtime: bool | None = None,
                 completion: bool | None = None, adversary: bool | None = None) -> bool:
    """Whether a role this run starts has no model (the coder always; the others when they are on)."""
    runtime_on = config.effective_runtime_enabled if runtime is None else runtime
    completion_on = config.effective_completion_review if completion is None else completion
    adversary_on = config.adversary if adversary is None else adversary
    active = {"coder", *(["runtime"] if runtime_on else []), *(["completion"] if completion_on else []),
              *(["adversary"] if adversary_on else []),
              *(["revision_coder"] if config.revision_coder_enabled and (completion_on or adversary_on) else [])}
    pools_on = {"multi_agent": config.multi_agent.enabled,
                "completion_multi_agent": config.completion_multi_agent.enabled and completion_on,
                "adversary_multi_agent": config.adversary_multi_agent.enabled and adversary_on}
    return bool(active & unset.models) or any(pools_on[pool] for pool in unset.pools)


def choose(statuses: Mapping[str, SubscriptionStatus]) -> Source | None:
    """Which subscription the defaults come from; None when neither Codex nor Claude Code is signed in."""
    codex = statuses.get(CODEX) or SubscriptionStatus(CODEX, "unknown")
    claude = statuses.get(CLAUDE_CODE) or SubscriptionStatus(CLAUDE_CODE, "unknown")
    if codex.state == "signed-in":
        return "codex"
    if codex.state == "unknown":
        return "unknown"
    if claude.state == "signed-in":
        return "claude-code"
    if claude.state == "unknown":
        return "unknown"
    return None


def decide(*, prepare_codex: Callable[[], object] | None = None,
           detect: Callable[..., dict[str, SubscriptionStatus]] = subscriptions.detect,
           codex_status: Callable[[], SubscriptionStatus] = subscriptions.codex_status) -> Decision:
    """Ask the official CLIs; raise NoSubscriptionSignedIn when neither Codex nor Claude Code is signed in.

    Codex cannot be asked before its pinned helper is downloaded where no codex is installed. When Claude
    Code is not signed in either, Codex is the only way left to run, so ``prepare_codex`` downloads the
    helper as such a run would, and Codex is asked again.
    """
    statuses = dict(detect((CODEX, CLAUDE_CODE)))
    source = choose(statuses)
    codex = statuses.get(CODEX)
    if source is None and prepare_codex is not None and codex is not None and codex.fetched_on_first_use:
        try:
            prepare_codex()
            statuses[CODEX] = codex_status()
        except Exception:  # noqa: BLE001 - a failed download is "unknown": the run reports the real error
            statuses[CODEX] = SubscriptionStatus(CODEX, "unknown", detail="Bello's pinned Codex helper could not "
                                                 "be prepared")
        source = choose(statuses)
    if source is None:
        raise NoSubscriptionSignedIn(no_subscription_message(statuses))
    return Decision(source, statuses)


def no_subscription_message(statuses: Mapping[str, SubscriptionStatus]) -> str:
    lines = ["Bello found no signed-in subscription to run this task with:"]
    for provider in (CODEX, CLAUDE_CODE):
        status = statuses.get(provider) or SubscriptionStatus(provider, "not-signed-in")
        if status.state == "not-installed":
            said = "not installed yet"
        elif status.detail and status.detail != "not signed in":
            said = status.detail
        else:
            said = "not signed in"
        lines.append(f"  {status.label}: {said}. Sign in with: {status.login_command}")
    lines.append("Either one is enough: Bello then picks the models itself. An API provider is used only when "
                 "you choose its models yourself (bello config, or --coder-mod and --runtime-mod).")
    return "\n".join(lines)


def with_defaults(config: ProjectConfig, unset: UnsetSettings, source: Source | None) -> ProjectConfig:
    """``config`` with the subscription's models for what the project leaves to Bello (Codex: unchanged)."""
    if source != "claude-code" or not unset:
        return config
    changes: dict[str, Any] = {}
    for role in unset.models:
        model_field, effort_field = _FIELDS[role]
        model, effort = CLAUDE_CODE_PROFILES[role]
        changes[model_field] = model
        if role in unset.efforts:
            changes[effort_field] = effort
    for pool, parts in unset.pools.items():
        current: MultiAgentConfig = getattr(config, pool)
        changes[pool] = replace(
            current,
            **({"default": CLAUDE_CODE_SUBAGENT_DEFAULT} if "default" in parts else {}),
            **({"allowed": dict(CLAUDE_CODE_SUBAGENT_ALLOWED)} if "allowed" in parts else {}),
        )
    return replace(config, **changes)


def header_line(decision: Decision, config: ProjectConfig, unset: UnsetSettings) -> str | None:
    """The run header's line saying where the models of the roles the project left to Bello come from."""
    if not unset.models:
        return None
    codex = decision.statuses.get(CODEX) or SubscriptionStatus(CODEX, "unknown")
    claude = decision.statuses.get(CLAUDE_CODE) or SubscriptionStatus(CLAUDE_CODE, "unknown")
    if decision.source == "codex":
        return f"models: Bello's Codex defaults, from your Codex sign-in{_plan(codex)}"
    if decision.source == "unknown":
        unknown = codex if codex.state == "unknown" else claude
        return (f"models: Bello's Codex defaults; {unknown.label}'s sign-in could not be checked "
                f"({unknown.detail or 'no answer'})")
    roles = [role for role in ("coder", "runtime", "completion", "adversary") if role in unset.models]
    picked = ", ".join(f"{ROLE_NAMES[role]} {getattr(config, _FIELDS[role][0])} "
                       f"({getattr(config, _FIELDS[role][1])})" for role in roles)
    return (f"models: Claude Code, from your Claude Code sign-in{_plan(claude)}, because Codex is not signed in: "
            f"{picked}; saved for this project, change them with `bello config`")


def _plan(status: SubscriptionStatus) -> str:
    return f" ({status.plan})" if status.plan else ""


def decision_from_env(environ: Mapping[str, str] | None = None) -> Decision | None:
    value = (os.environ if environ is None else environ).get(DECISION_ENV, "")
    return Decision.from_env(value) if value else None


def initial_project_config(project_root: Path, config: ProjectConfig) -> ProjectConfig:
    """A project's first configuration for `bello config`: the signed-in subscription's models, never a stop.

    Without a saved file every role is left to Bello. Nothing is downloaded here; with neither subscription
    signed in, or no answer, the configuration keeps Bello's Codex defaults as before.
    """
    if project_config_path(project_root).exists():
        return config
    try:
        decision = decide()
    except NoSubscriptionSignedIn:
        return config
    return with_defaults(config, unset_settings(project_root), decision.source)
