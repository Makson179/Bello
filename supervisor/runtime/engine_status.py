"""Sanitized, actionable reasons for an execution engine that could not list models.

Discovery errors can contain provider payloads, paths or other external text.
Nothing from the original message is shown except environment-variable *names*
from Bello's own fixed list. Every other word is Bello-authored, chosen by
matching Bello's own error messages. Unknown failures say only that details are
hidden and point to ``bello doctor``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re
from typing import Literal


FailureKind = Literal["login", "dependency", "unsupported-setting", "unavailable"]

ENGINE_LABELS = {"claude-code": "Claude Code", "codex": "Codex", "pi": "Pi", "acp": "ACP harnesses"}
# Names only; values are never read here. Mirrors the Claude backend's refusal list.
_CLAUDE_ENVIRONMENT_NAMES = frozenset({
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR", "ANTHROPIC_BASE_URL", "ANTHROPIC_FEDERATION_RULE_ID",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_MANTLE",
    "CLAUDE_CODE_USE_ANTHROPIC_AWS", "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD",
})


@dataclass(frozen=True)
class EngineFailure:
    engine: str
    kind: FailureKind
    summary: str
    action: str | None = None

    @property
    def label(self) -> str:
        return ENGINE_LABELS.get(self.engine, self.engine)

    def text(self) -> str:
        suffix = f" Next: {self.action}." if self.action else ""
        return f"{self.label}: {self.summary}.{suffix}"

    def to_json_data(self) -> dict[str, str | None]:
        return {"kind": self.kind, "summary": self.summary, "action": self.action, "text": self.text()}


def _rule(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


def _missing_codex() -> str:
    """How to get Codex, without a sign-in command: nothing can be signed in to before Codex is there."""
    from supervisor.runtime.subscriptions import codex_helper_pinned
    if codex_helper_pinned():
        return ("with Smart Execution on, Bello fetches its pinned Codex helper by itself "
                "(now: bello runtime install codex); otherwise install the Codex CLI")
    return "install the Codex CLI"


# (engine or "*", pattern over Bello's own message, kind, summary, action). A sign-in command is the
# action only where the message is a verdict that the subscription is not signed in (the engine's own
# account check, which asks the same official CLI as `bello doctor`).
_RULES: tuple[tuple[str, re.Pattern[str], FailureKind, str, str | Callable[[], str] | None], ...] = (
    ("claude-code", _rule(r"not signed in"), "login", "not signed in",
     "bello runtime login claude-code"),
    ("claude-code", _rule(r"no paid Claude subscription"), "login",
     "signed in, but the official CLI reported no paid Claude subscription",
     "sign in with a paid Claude account: bello runtime login claude-code"),
    ("claude-code", _rule(r"requires an existing first-party claude\.ai login|non-subscription provider"),
     "unsupported-setting", "signed in through an API key or cloud provider, not a claude.ai subscription",
     "bello runtime login claude-code"),
    ("claude-code", _rule(r"managed policy exposed MCP servers"), "unsupported-setting",
     "a managed Claude Code policy adds MCP servers outside Bello, so Bello refuses to use it",
     "remove those managed MCP servers for this account, then reopen bello config"),
    ("claude-code", _rule(r"requires the pinned claude-agent-sdk package"), "dependency",
     "Claude Code support (claude-agent-sdk) is not installed yet",
     "bello runtime install claude-code, or the first run that uses Claude Code installs it"),
    ("claude-code", _rule(r"is not prepared yet"), "dependency",
     "the official Claude Code CLI for this platform is not prepared", "bello runtime install claude-code"),
    ("claude-code", _rule(r"bundled with claude-agent-sdk is missing"), "dependency",
     "the claude-agent-sdk installation has no bundled CLI", "bello update"),
    ("claude-code", _rule(r"is not the release Bello pairs"), "dependency",
     "the installed claude-agent-sdk does not match this Bello release", "bello update"),
    ("claude-code", _rule(r"cached Claude Code CLI failed verification"), "dependency",
     "Bello's cached Claude Code CLI failed verification", "bello doctor"),
    ("claude-code", _rule(r"download|downloads\.claude\.ai"), "dependency",
     "the official Claude Code CLI could not be downloaded", "bello runtime install claude-code"),
    ("claude-code", _rule(r"auth status"), "unavailable",
     "the official CLI did not report its login status", "bello doctor"),
    ("codex", _rule(r"pinned Codex helper is not installed"), "dependency",
     "Bello's pinned Codex helper is not installed yet",
     "bello runtime install codex, or the first run that uses Codex installs it"),
    ("codex", _rule(r"executable not found|No such file|cannot find|not recognized"), "dependency",
     "the native Codex CLI was not found", _missing_codex),
    # CodexBackend's account check, the legacy preflight, and Codex's own words for an expired sign-in
    # (a refresh token that merely failed to refresh, over a network say, is no verdict).
    ("codex", _rule(r"not signed in|not logged in|requires a ChatGPT subscription login|Codex auth missing|"
                    r"sign in again|log in again|log out and sign in|"
                    r"refresh token (?:has expired|expired|was already used|was revoked|is invalid)"),
     "login", "not signed in", "bello runtime login openai-codex"),
    # Any other authentication failure is no verdict on the sign-in; doctor asks Codex itself.
    ("codex", _rule(r"\blogin\b|auth"), "unavailable", "an authentication error was reported (details hidden)",
     "bello doctor"),
    ("codex", _rule(r"bello_async_tools|Async tools requires"), "unsupported-setting",
     "this Codex build does not support Smart Execution (async tools)",
     "turn async-tools off or use a compatible Codex build"),
    ("pi", _rule(r"Node\.js|node executable|\bnode\b"), "dependency",
     "Node.js 22.19 or newer is required for Pi providers", "install Node.js, then bello runtime install pi"),
    ("pi", _rule(r"Pi dependencies are not installed|Pi installation|Pi runtime"), "dependency",
     "the pinned Pi runtime is not installed", "bello runtime install pi"),
    ("acp", _rule(r"is not installed"), "dependency", "an ACP harness is not installed",
     "install it, then bello runtime models --engine acp"),
    ("acp", _rule(r"as far as Bello can tell|sign-in status could not be read"), "unavailable",
     "an ACP harness's sign-in status could not be read", "bello doctor"),
    ("acp", _rule(r"not signed in|no subscription sign-in"), "login",
     "an ACP harness is not signed in to its subscription", "bello runtime login acp-<harness>"),
    ("acp", _rule(r"did not offer a model|protocol version"), "unavailable",
     "an ACP harness did not answer as expected", "bello doctor"),
    ("*", _rule(r"not signed in|not authenticated"), "login", "not signed in", None),
)
_ENVIRONMENT_REFUSAL = _rule(r"refuses environment-based API/provider auth")


def classify_engine_failure(engine: str, message: object) -> EngineFailure:
    """Map one discovery error to Bello-authored text without echoing it."""
    text = message if isinstance(message, str) else ""
    if engine == "claude-code" and _ENVIRONMENT_REFUSAL.search(text):
        names = sorted({name for name in re.findall(r"[A-Z][A-Z0-9_]{2,63}", text)
                        if name in _CLAUDE_ENVIRONMENT_NAMES})
        listed = ", ".join(names) if names else "provider variables"
        return EngineFailure(
            engine, "unsupported-setting",
            f"environment variables would switch it away from the subscription route ({listed})",
            "unset them for Bello; use an explicit anthropic/<model> Pi route for API billing",
        )
    for rule_engine, pattern, kind, summary, action in _RULES:
        if rule_engine in {engine, "*"} and pattern.search(text):
            if callable(action):
                action = action()
            return EngineFailure(engine, kind, summary, action or _default_login(engine))
    return EngineFailure(engine, "unavailable", "unavailable (details hidden)", "bello doctor")


def _default_login(engine: str) -> str | None:
    return {"claude-code": "bello runtime login claude-code",
            "codex": "bello runtime login openai-codex"}.get(engine)


def sanitized_unavailable_engines(unavailable: dict[str, object]) -> tuple[dict[str, str], dict[str, dict]]:
    """Return (engine -> sanitized text, engine -> structured reason)."""
    texts: dict[str, str] = {}
    reasons: dict[str, dict] = {}
    for engine, message in unavailable.items():
        failure = classify_engine_failure(engine, message)
        texts[engine] = failure.text()
        reasons[engine] = failure.to_json_data()
    return texts, reasons
