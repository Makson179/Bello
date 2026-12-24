"""Per-harness configuration for the ACP engine.

The engine itself (``acp.py``) is generic.  Everything that differs between
harnesses lives here as data plus a few small functions: how the harness is
started in ACP mode, which environment variables would switch it from the
user's subscription to API billing (they are removed from its environment),
how its built-in tools and its own context compaction are switched off, how
its sign-in is checked without reading any credential, and how it is signed in.

Model selection ids are ``acp-<harness>/<harness model id>``.  The ``acp-``
prefix is reserved for this engine: such an id can never reach a Pi API
provider (Pi's ``opencode`` and ``opencode-go`` providers bill an API key).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Callable


PROVIDER_PREFIX = "acp-"

# Names only; values are never read or logged.  Each one can switch a harness
# from the user's subscription sign-in to API-key or cloud billing.
_ANTHROPIC_ROUTE_ENV = frozenset({
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR", "ANTHROPIC_BASE_URL", "ANTHROPIC_FEDERATION_RULE_ID",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_MANTLE",
    "CLAUDE_CODE_USE_ANTHROPIC_AWS", "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD",
})
_GOOGLE_ROUTE_ENV = frozenset({
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY", "AGY_ADC_AUTH",
    "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_GENAI_USE_VERTEXAI",
})
# OpenCode detects a provider from any variable in its catalog's env lists; these are
# the ones that matter for billing.  OpenCode's own config/auth injection variables are
# removed too, so the user's environment cannot replace Bello's isolated configuration.
_OPENCODE_ROUTE_ENV = _ANTHROPIC_ROUTE_ENV | _GOOGLE_ROUTE_ENV | frozenset({
    "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENROUTER_API_KEY", "GROQ_API_KEY", "XAI_API_KEY", "DEEPSEEK_API_KEY",
    "MISTRAL_API_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_BEARER_TOKEN_BEDROCK",
    "AWS_PROFILE", "AZURE_API_KEY", "AZURE_RESOURCE_NAME", "GITHUB_TOKEN", "OPENCODE_API_KEY", "GITLAB_TOKEN",
    "AI_GATEWAY_API_KEY", "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_API_KEY", "CLOUDFLARE_ACCOUNT_ID", "TOGETHER_API_KEY",
    "FIREWORKS_API_KEY", "CEREBRAS_API_KEY", "PERPLEXITY_API_KEY", "HF_TOKEN", "HUGGINGFACE_API_KEY",
    "MOONSHOT_API_KEY", "ZHIPU_API_KEY", "DASHSCOPE_API_KEY", "VERCEL_API_KEY", "VENICE_API_KEY",
    "OPENCODE_AUTH_CONTENT", "OPENCODE_CONFIG", "OPENCODE_CONFIG_CONTENT", "OPENCODE_CONFIG_DIR", "OPENCODE_PERMISSION",
    "OPENCODE_EXPERIMENTAL", "OPENCODE_EXPERIMENTAL_CODE_MODE", "OPENCODE_ENABLE_EXA", "OPENCODE_ENABLE_PARALLEL",
    "OPENCODE_ENABLE_QUESTION_TOOL", "OPENCODE_DISABLE_DEFAULT_PLUGINS",
})


@dataclass(frozen=True)
class AuthStatus:
    signed_in: bool
    subscription: str | None = None
    detail: str = ""
    # Provider ids (OpenCode) whose stored sign-in is a subscription (OAuth) login.
    subscription_providers: frozenset[str] = frozenset()
    # False when the status itself could not be read (timeout, failed start, unreadable answer).
    known: bool = True


@dataclass(frozen=True)
class HarnessSpec:
    id: str
    provider: str
    label: str
    executable: str
    acp_args: tuple[str, ...]
    login_args: tuple[str, ...]
    install_hint: str
    route_env: frozenset[str]
    # Always set in the harness environment.
    env: Mapping[str, str] = field(default_factory=dict)
    # Set when the harness's own automatic compaction must stay off.
    compaction_off_env: Mapping[str, str] = field(default_factory=dict)
    # "turn": PromptResponse.usage covers the whole turn; "unknown": it does not (or is
    # unverified), so Bello records the turn's usage as unknown and never estimates it.
    prompt_usage: str = "unknown"
    # How the harness names Bello's MCP tools in tool_call updates.
    mcp_tool_names: tuple[str, ...] = ()
    # Whether a session's MCP servers belong to that session alone. Where they do not (OpenCode registers
    # them per directory instance), a call that uses tools gets its own process, so no thread can reach
    # another thread's tools; only tool-less short calls share the warm process.
    mcp_per_session: bool = True
    # Whether sessions run in a Bello-private workspace directory that carries Bello's documented
    # workspace configuration (Antigravity: a PreToolUse hook), instead of the role's own workspace.
    private_workspace: bool = False
    # Whether the harness writes into the Git repository around a directory it opens (OpenCode records its
    # project id in <repository>/.git/opencode for its process directory and for each session's directory).
    # Its processes then start in a Bello-private folder outside every project, and a session whose workspace
    # is the user's own project runs in that folder too.
    marks_repository: bool = False
    # The harness's own subscription-limit notice when it arrives as the reply of a finished prompt instead of as an
    # error (a regular expression for the whole reply): such a prompt is a subscription limit, not an answer.
    limit_notice: str = ""
    # What Bello does to switch built-in tools off, and what can still bypass Bello.
    builtin_tools: str = ""
    bypasses: tuple[str, ...] = ()
    compaction: str = ""

    def command(self, env: Mapping[str, str] | None = None) -> list[str] | None:
        found = find_executable(self.executable, env)
        return [found, *self.acp_args] if found else None

    def login_command(self, env: Mapping[str, str] | None = None) -> list[str] | None:
        found = find_executable(self.executable, env)
        return [found, *self.login_args] if found else None


def find_executable(name: str, env: Mapping[str, str] | None = None) -> str | None:
    values = os.environ if env is None else env
    return shutil.which(name, path=values.get("PATH"))


HARNESSES: dict[str, HarnessSpec] = {
    "claude": HarnessSpec(
        id="claude",
        provider="acp-claude",
        label="Claude Agent (ACP)",
        executable="claude-agent-acp",
        acp_args=(),
        login_args=("--cli", "auth", "login", "--claudeai"),
        install_hint="npm install -g @agentclientprotocol/claude-agent-acp",
        route_env=_ANTHROPIC_ROUTE_ENV,
        env={"CLAUDE_AGENT_ACP_PROTOCOL": "v1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"},
        compaction_off_env={"DISABLE_AUTO_COMPACT": "1"},
        prompt_usage="turn",
        mcp_tool_names=("mcp__bello__",),
        builtin_tools="session/new _meta.claudeCode.options.tools = [] (no built-in tool is declared to the model)",
        bypasses=(),
        compaction="DISABLE_AUTO_COMPACT=1 (Claude Code's auto-compact and the adapter's idle compaction)",
    ),
    "opencode": HarnessSpec(
        id="opencode",
        provider="acp-opencode",
        label="OpenCode (ACP)",
        executable="opencode",
        acp_args=("acp",),
        login_args=("auth", "login"),
        install_hint="npm install -g opencode-ai  (or: curl -fsSL https://opencode.ai/install | bash)",
        route_env=_OPENCODE_ROUTE_ENV,
        env={"OPENCODE_DISABLE_PROJECT_CONFIG": "1", "OPENCODE_PURE": "1", "OPENCODE_DISABLE_CLAUDE_CODE": "1",
             "OPENCODE_DISABLE_EXTERNAL_SKILLS": "1", "OPENCODE_CLIENT": "acp", "OPENCODE_DISABLE_AUTOUPDATE": "1"},
        compaction_off_env={"OPENCODE_DISABLE_AUTOCOMPACT": "1", "OPENCODE_DISABLE_PRUNE": "1"},
        prompt_usage="unknown",
        mcp_tool_names=("bello_",),
        mcp_per_session=False,
        marks_repository=True,
        builtin_tools=("a Bello primary agent with permission {'*': 'deny', 'bello_*': 'allow'} "
                       "(denied tools are removed from the model's tool list)"),
        bypasses=("OpenCode's system prompt still carries its environment block",),
        compaction="OPENCODE_DISABLE_AUTOCOMPACT=1 and OPENCODE_DISABLE_PRUNE=1",
    ),
    "antigravity": HarnessSpec(
        id="antigravity",
        provider="acp-antigravity",
        label="Antigravity (ACP)",
        executable="agy",
        acp_args=("acp",),
        login_args=("login",),
        install_hint="curl -fsSL https://antigravity.google/cli/install.sh | bash",
        route_env=_GOOGLE_ROUTE_ENV,
        env={"AGY_CLI_DISABLE_AUTO_UPDATE": "true"},
        compaction_off_env={"AGY_CLI_AUTO_COMPACT_OVERRIDE": "100%"},
        prompt_usage="unknown",
        mcp_tool_names=("mcp_bello_",),
        mcp_per_session=False,
        private_workspace=True,
        # Seen on 2026-12-16: "⚠ Individual quota reached. Please upgrade your subscription to increase your
        # limits. Resets in 157h48m42s." as the whole reply, with stop reason end_turn.
        limit_notice=r"\W*Individual quota reached\..{0,300}",
        builtin_tools=("agy acp --settings with Bello's permission rules (every built-in action denied, deny wins "
                       "over the user's allow rules; only mcp(bello/*) allowed) and a PreToolUse hook in Bello's "
                       "private session workspace that denies every tool but Bello's; permission requests for "
                       "anything else are rejected. Antigravity and its system prompt are not modified"),
        bypasses=("Antigravity's built-in tools stay declared to the model (it offers no documented way to hide "
                  "them); each call is denied, and one that still runs is written to the run log",),
        compaction="AGY_CLI_AUTO_COMPACT_OVERRIDE=100% moves compaction to the context window's edge "
                   "(Antigravity documents no off switch)",
    ),
}


def is_acp_provider(provider: str) -> bool:
    return isinstance(provider, str) and provider.startswith(PROVIDER_PREFIX)


def harness_for_provider(provider: str) -> HarnessSpec:
    for spec in HARNESSES.values():
        if spec.provider == provider:
            return spec
    raise KeyError(f"unknown ACP harness provider {provider!r}; known: "
                   + ", ".join(sorted(spec.provider for spec in HARNESSES.values())))


def harness_environment(spec: HarnessSpec, base: Mapping[str, str], *, compaction_off: bool,
                        extra: Mapping[str, str] | None = None) -> tuple[dict[str, str], list[str]]:
    """The harness's environment and the names of billing-route variables removed from it."""
    env = dict(base)
    removed = sorted(name for name in spec.route_env if env.pop(name, None) not in (None,))
    env.update(spec.env)
    if compaction_off:
        env.update(spec.compaction_off_env)
    if extra:
        env.update(extra)
    return env, removed


# --- sign-in checks (the harness's own status command; no credential is read) ---

def check_sign_in(spec: HarnessSpec, env: Mapping[str, str], *, timeout: float = 30,
                  run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> AuthStatus:
    executable = find_executable(spec.executable, env)
    if executable is None:
        return AuthStatus(False, detail=f"{spec.label} is not installed ({spec.executable} not found)")
    try:
        if spec.id == "claude":
            completed = run([executable, "--cli", "auth", "status", "--json"], env=dict(env), capture_output=True,
                            text=True, timeout=timeout, check=False)
            return _claude_status(completed.stdout)
        if spec.id == "opencode":
            with outside_repositories(spec) as cwd:
                completed = run([executable, "auth", "list"], env=dict(env), capture_output=True, text=True,
                                timeout=timeout, check=False, cwd=cwd)
            return opencode_status(completed.stdout)
        completed = run([executable, "login", "--status"], env=dict(env), capture_output=True, text=True,
                        timeout=timeout, check=False)
        return AuthStatus(completed.returncode == 0, "Google AI subscription" if completed.returncode == 0 else None,
                          detail="" if completed.returncode == 0 else "not signed in")
    except (OSError, subprocess.SubprocessError) as exc:
        return AuthStatus(False, detail=f"the sign-in status could not be read ({type(exc).__name__})", known=False)


def _claude_status(stdout: str) -> AuthStatus:
    try:
        data = json.loads(stdout)
    except (TypeError, json.JSONDecodeError):
        return AuthStatus(False, detail="the sign-in status could not be read", known=False)
    return claude_auth_status(data)


def claude_auth_status(data: object) -> AuthStatus:
    """Claude Code's `auth status --json` answer read the way Bello's Claude routes require it."""
    if not isinstance(data, dict) or data.get("loggedIn") is not True:
        return AuthStatus(False, detail="not signed in")
    if data.get("apiProvider") != "firstParty" or data.get("authMethod") != "claude.ai":
        return AuthStatus(False, detail="signed in through an API key or cloud provider, not a claude.ai subscription")
    subscription = data.get("subscriptionType")
    if not isinstance(subscription, str) or not subscription.strip() or subscription.lower() == "free":
        return AuthStatus(False, detail="signed in, but no paid Claude subscription was reported")
    return AuthStatus(True, subscription)


_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# OpenCode prints models.dev display names; map the subscription (OAuth) ones back to ids.
_OPENCODE_PROVIDER_NAMES = {
    "openai": "openai", "github copilot": "github-copilot", "github copilot enterprise": "github-copilot-enterprise",
    "xai": "xai", "gitlab": "gitlab", "opencode go": "opencode-go", "anthropic": "anthropic", "google": "google",
    "opencode zen": "opencode", "opencode": "opencode", "openrouter": "openrouter",
}
# Providers whose stored credential is billed as a subscription even though OpenCode stores it as a key.
OPENCODE_SUBSCRIPTION_KEY_PROVIDERS = frozenset({"opencode-go"})


def opencode_status(stdout: str) -> AuthStatus:
    """Parse ``opencode auth list``: provider display names and credential types, never secrets."""
    subscription: set[str] = set()
    for raw in (stdout or "").splitlines():
        line = _ANSI.sub("", raw).strip(" \t│●◇◆┌└┐┘─")
        match = re.match(r"(?P<name>.+?)\s+(?P<kind>oauth|api|wellknown)\s*$", line, re.IGNORECASE)
        if not match:
            continue
        provider = _OPENCODE_PROVIDER_NAMES.get(match.group("name").strip().lower())
        if provider is None:
            continue
        kind = match.group("kind").lower()
        if kind == "oauth" or (kind == "api" and provider in OPENCODE_SUBSCRIPTION_KEY_PROVIDERS):
            subscription.add(provider)
    if not subscription:
        return AuthStatus(False, detail="no subscription sign-in is stored in OpenCode")
    return AuthStatus(True, ", ".join(sorted(subscription)), subscription_providers=frozenset(subscription))


def opencode_config(model: str | None, *, providers: list[str] | tuple[str, ...] = (),
                    mcp_tool_prefix: str = "bello_") -> dict[str, Any]:
    """OpenCode configuration for one Bello process (passed in OPENCODE_CONFIG_CONTENT).

    Only the providers Bello may use are enabled: the model's own provider for a thread's process, the
    signed-in subscription providers for the warm short-call process.  Nothing else can be reached, so a
    title, summary or default model can never fall back to another (API-key or free) provider.
    """
    enabled = [model.split("/", 1)[0]] if model else sorted(set(providers))
    model_keys = {"model": model, "small_model": model} if model else {}
    return {
        "$schema": "https://opencode.ai/config.json",
        **model_keys,
        "enabled_providers": enabled,
        "default_agent": "bello",
        "snapshot": False,
        "share": "disabled",
        "autoupdate": False,
        "compaction": {"auto": False, "prune": False},
        "agent": {
            "bello": {
                "mode": "primary",
                "description": "Bello session: only Bello's tools",
                "permission": {"*": "deny", f"{mcp_tool_prefix}*": "allow", "invalid": "allow", "doom_loop": "allow"},
            },
            "build": {"disable": True}, "plan": {"disable": True}, "general": {"disable": True},
            "explore": {"disable": True}, "title": {"disable": True},
        },
    }


# --- Antigravity: Bello's documented permission configuration (never the user's own settings) ---

# Every built-in action of Antigravity's permission rules (action(target); "*" matches every target).
ANTIGRAVITY_DENY = ("read_file(*)", "write_file(*)", "read_url(*)", "execute_url(*)", "command(*)", "unsandboxed(*)")
AGY_HOOK_SCRIPT = Path(__file__).with_name("acp_agy_hook.py")


def antigravity_settings() -> dict[str, Any]:
    """Per-process settings for `agy acp --settings`: deny every built-in action, allow only Bello's MCP tools.

    Deny takes precedence over allow, and these keys override the user's settings for this process only
    (never saved), so the user's own allow rules cannot let a built-in tool through. Prompting stays on, so
    anything not covered asks, and Bello refuses it.
    """
    return {
        "toolPermission": "request-review",
        "agentMode": "",
        "permissions": {"allow": ["mcp(bello/*)"], "ask": [], "deny": list(ANTIGRAVITY_DENY)},
    }


def antigravity_hooks(python: str) -> dict[str, Any]:
    """Workspace `.agents/hooks.json`: a PreToolUse hook that denies every tool except Bello's MCP tools.

    It also covers the built-ins that no permission action governs (search_web, generate_image,
    invoke_subagent, ...).
    """
    import shlex
    command = f"{shlex.quote(python)} -I {shlex.quote(str(AGY_HOOK_SCRIPT))}"
    return {"bello-tools-only": {"enabled": True, "PreToolUse": [
        {"matcher": "*", "hooks": [{"type": "command", "command": command, "timeout": 10}]}]}}


def prepare_antigravity(home: Path, python: str) -> tuple[Path, list[str]]:
    """Write Bello's private agy workspace and settings; return (session workspace, extra `agy acp` arguments)."""
    workspace = home / "workspace"
    (workspace / ".agents").mkdir(parents=True, exist_ok=True, mode=0o700)
    _write_private(workspace / ".agents" / "hooks.json", antigravity_hooks(python))
    settings = home / "bello-settings.json"
    _write_private(settings, antigravity_settings())
    return workspace, ["--settings", str(settings)]


def _write_private(path: Path, data: dict[str, Any]) -> None:
    text = json.dumps(data, indent=2, sort_keys=True) + "\n"
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    if os.name != "nt":
        os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def known_bypasses() -> dict[str, tuple[str, ...]]:
    return {spec.id: spec.bypasses for spec in HARNESSES.values()}


@contextmanager
def outside_repositories(spec: HarnessSpec) -> Iterator[str | None]:
    """A working directory for a one-off harness command: a fresh private folder outside every project when
    the harness marks the repository around its directory, else None (the caller's own directory)."""
    if not spec.marks_repository:
        yield None
        return
    with tempfile.TemporaryDirectory(prefix=f"bello-acp-{spec.id}-") as folder:
        yield folder


def private_config_home(state_dir: Path, spec: HarnessSpec) -> Path:
    path = Path(state_dir) / "harness-config" / spec.id
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path
