"""Which subscriptions are signed in, as their own official CLIs report it.

One read-only check per subscription, the way a run checks before its first turn: Codex through the
executable a run starts (BELLO_CODEX_BINARY, Bello's pinned helper once it is installed, else the codex on
PATH) and its app-server's account check; Claude Code through Bello's managed official CLI once it is
installed, else the user's own claude on PATH (the same official CLI, so the same configuration folder and
the same keychain item), with ``auth status --json``; ACP harnesses through their own status commands.

Nothing is downloaded and no model request is sent. Bello reads, copies, prints or stores no token file or
keychain item: only the CLI's own answer is parsed, and only the signed-in state and the plan are kept.
Every check has a short timeout; a failure or a timeout reads as "unknown", which never stops anything.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from supervisor.runtime.acp_harness import HarnessSpec

CODEX = "openai-codex"
CLAUDE_CODE = "claude-code"
CHECK_TIMEOUT_SECONDS = 10.0

State = Literal["signed-in", "not-signed-in", "not-installed", "unknown"]
LABELS = {CODEX: "Codex", CLAUDE_CODE: "Claude Code"}


@dataclass(frozen=True)
class SubscriptionStatus:
    provider: str
    state: State
    plan: str | None = None
    # Bello's own words; never the CLI's output, an account name or a credential.
    detail: str = ""
    # The executable that answered (or would answer), for `bello doctor`.
    source: str | None = None
    # Bello fetches what this subscription needs by itself on first use (Codex's pinned helper,
    # the managed Claude Code CLI), so "not-installed" needs no separate install step.
    fetched_on_first_use: bool = False

    @property
    def label(self) -> str:
        if self.provider in LABELS:
            return LABELS[self.provider]
        from supervisor.runtime.acp_harness import harness_for_provider
        try:
            return harness_for_provider(self.provider).label
        except KeyError:
            return self.provider

    @property
    def signed_in(self) -> bool:
        return self.state == "signed-in"

    @property
    def login_command(self) -> str:
        return f"bello runtime login {self.provider}"


def _which(name: str) -> str | None:
    if sys.platform != "win32":
        return shutil.which(name)
    from supervisor.executables import resolve_trusted_executable
    return resolve_trusted_executable(name, cwd=Path.cwd(), windows=True)


# --- Codex ---

def installed_codex_helper() -> Path | None:
    """Bello's pinned Codex helper for this platform when it is installed (no lock, hash or download)."""
    from supervisor.runtime import native_codex_install as install
    key = install._platform_key()
    bundle = install.ASYNC_BUNDLES.get(key) or install.BUNDLES.get(key)
    if bundle is None:
        return None
    executable = (install._runtime_root() / "native-codex" / bundle.archive_sha256 / "bin"
                  / ("codex.exe" if key[0] == "Windows" else "codex"))
    return executable if executable.is_file() else None


def codex_helper_pinned() -> bool:
    """Whether Bello pins a Codex helper for this platform, which a run downloads by itself."""
    from supervisor.runtime import native_codex_install as install
    key = install._platform_key()
    return key in install.ASYNC_BUNDLES or key in install.BUNDLES


def codex_status_executable() -> tuple[str | None, bool]:
    """(the Codex executable a status check asks, whether the pinned helper is fetched on first use instead)."""
    override = os.environ.get("BELLO_CODEX_BINARY", "").strip()
    if override:
        return _which(override), False
    helper = installed_codex_helper()
    if helper is not None:
        return str(helper), False
    return _which("codex"), codex_helper_pinned()


def codex_status(*, timeout: float = CHECK_TIMEOUT_SECONDS) -> SubscriptionStatus:
    executable, fetched = codex_status_executable()
    if executable is None:
        detail = ("Bello's pinned Codex helper is not downloaded yet and no codex is on PATH" if fetched
                  else "no codex executable on PATH")
        return SubscriptionStatus(CODEX, "not-installed", detail=detail, fetched_on_first_use=fetched)
    try:
        if sys.platform == "win32":
            # The app-server's account check would run in a copy of the Codex home, tokens included.
            return _codex_login_status(executable, timeout)
        account = asyncio.run(_codex_account(executable, timeout))
    except Exception as exc:  # noqa: BLE001 - any failure is "unknown", never a stop
        return SubscriptionStatus(CODEX, "unknown", detail=_unknown_detail(exc), source=executable)
    return _codex_account_status(account, executable)


async def _codex_account(executable: str, timeout: float) -> dict:
    """The app-server's own account check (account/read, no token refresh), as runs and doctor read it."""
    from supervisor.appserver import AppServerClient, CODEX_NO_WEB_SEARCH_CONFIG_FLAGS
    with tempfile.TemporaryDirectory(prefix="bello-sign-in-") as folder:
        client = AppServerClient(
            command=[executable, "app-server", *CODEX_NO_WEB_SEARCH_CONFIG_FLAGS,
                     "-c", 'forced_login_method="chatgpt"', "--listen", "stdio://"],
            cwd=Path(folder),
            # As for a run: an API key in the environment is not a subscription sign-in.
            environment_overrides={"OPENAI_API_KEY": None, "CODEX_API_KEY": None, "OPENAI_BASE_URL": None},
        )
        try:
            async with asyncio.timeout(timeout):
                await client.start()
                await client.initialize(timeout=timeout)
                return await client.account_read(timeout=timeout)
        finally:
            await client.stop()


def _codex_account_status(response: object, executable: str) -> SubscriptionStatus:
    if not isinstance(response, dict):
        return SubscriptionStatus(CODEX, "unknown", detail="the account check returned no account data",
                                  source=executable)
    account = response.get("account")
    if isinstance(account, dict) and account.get("type") == "chatgpt":
        plan = account.get("planType")
        return SubscriptionStatus(CODEX, "signed-in", plan=plan if isinstance(plan, str) and plan else None,
                                  source=executable)
    if isinstance(account, dict):
        return SubscriptionStatus(CODEX, "not-signed-in", source=executable,
                                  detail="signed in with an API key, not a ChatGPT subscription")
    return SubscriptionStatus(CODEX, "not-signed-in", detail="not signed in", source=executable)


def _codex_login_status(executable: str, timeout: float) -> SubscriptionStatus:
    environment = {key: value for key, value in os.environ.items()
                   if key not in {"OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"}}
    completed = subprocess.run([executable, "login", "status"], capture_output=True, text=True, timeout=timeout,
                               check=False, env=environment, stdin=subprocess.DEVNULL)
    answer = f"{completed.stdout}\n{completed.stderr}"
    if re.search(r"logged in using chatgpt", answer, re.IGNORECASE):
        return SubscriptionStatus(CODEX, "signed-in", source=executable)
    if re.search(r"logged in using an api key", answer, re.IGNORECASE):
        return SubscriptionStatus(CODEX, "not-signed-in", source=executable,
                                  detail="signed in with an API key, not a ChatGPT subscription")
    if re.search(r"not logged in", answer, re.IGNORECASE):
        return SubscriptionStatus(CODEX, "not-signed-in", detail="not signed in", source=executable)
    return SubscriptionStatus(CODEX, "unknown", detail="the login status was not recognized", source=executable)


# --- Claude Code ---

def claude_status_executable() -> tuple[str | None, bool]:
    """(the official Claude Code CLI a status check asks, whether Bello fetches its own on first use)."""
    from supervisor.runtime.claude import ClaudeBackend
    from supervisor.runtime.claude_cli import managed_release
    try:
        # Verified local files only: never a download.
        return str(ClaudeBackend._official_cli().path), False
    except Exception:  # noqa: BLE001 - not prepared yet, or the SDK is missing: ask the user's own CLI
        pass
    return _which("claude"), managed_release() is not None


def claude_code_status(*, timeout: float = CHECK_TIMEOUT_SECONDS) -> SubscriptionStatus:
    from supervisor.runtime.acp_harness import claude_auth_status
    from supervisor.runtime.claude import official_auth_status, subscription_environment_blocks
    executable, fetched = claude_status_executable()
    blocked = subscription_environment_blocks(os.environ)
    if blocked:
        return SubscriptionStatus(
            CLAUDE_CODE, "not-signed-in", source=executable, fetched_on_first_use=fetched,
            detail=(f"the environment sets {', '.join(sorted(blocked))}, which moves Claude Code off the "
                    "subscription sign-in; Bello's Claude Code route refuses it"))
    if executable is None:
        return SubscriptionStatus(CLAUDE_CODE, "not-installed", fetched_on_first_use=fetched,
                                  detail="no official Claude Code CLI is installed yet")
    try:
        answer = asyncio.run(official_auth_status(executable, os.environ, timeout=timeout))
    except Exception as exc:  # noqa: BLE001 - any failure is "unknown", never a stop
        return SubscriptionStatus(CLAUDE_CODE, "unknown", detail=_unknown_detail(exc), source=executable)
    status = claude_auth_status(answer)
    if status.signed_in:
        return SubscriptionStatus(CLAUDE_CODE, "signed-in", plan=status.subscription, source=executable)
    return SubscriptionStatus(CLAUDE_CODE, "not-signed-in", detail=status.detail, source=executable)


# --- ACP harnesses ---

def acp_statuses(*, timeout: float = CHECK_TIMEOUT_SECONDS,
                 run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> list[SubscriptionStatus]:
    """Every ACP harness's sign-in through its own status command; not-installed ones are named, not run.

    The harnesses are asked side by side, so several slow ones take about one ``timeout``, not their sum.
    """
    from supervisor.runtime.acp_harness import HARNESSES
    specs = list(HARNESSES.values())
    with ThreadPoolExecutor(max_workers=len(specs), thread_name_prefix="bello-sign-in") as pool:
        return list(pool.map(lambda spec: _acp_status(spec, timeout, run), specs))


def _acp_status(spec: HarnessSpec, timeout: float,
                run: Callable[..., subprocess.CompletedProcess]) -> SubscriptionStatus:
    from supervisor.runtime.acp_harness import check_sign_in, find_executable, harness_environment
    try:
        env, _removed = harness_environment(spec, os.environ, compaction_off=False)
        executable = find_executable(spec.executable, env)
        if executable is None:
            return SubscriptionStatus(spec.provider, "not-installed", detail=f"install it with: {spec.install_hint}")
        status = check_sign_in(spec, env, timeout=timeout, run=run)
    except Exception as exc:  # noqa: BLE001 - a broken check is "unknown", never a stop
        return SubscriptionStatus(spec.provider, "unknown", detail=_unknown_detail(exc))
    if not status.known:
        state: State = "unknown"
    else:
        state = "signed-in" if status.signed_in else "not-signed-in"
    return SubscriptionStatus(spec.provider, state, plan=status.subscription if status.signed_in else None,
                              detail="" if status.signed_in else status.detail, source=executable)


# --- all at once ---

CHECKS: Mapping[str, Callable[..., SubscriptionStatus]] = {CODEX: codex_status, CLAUDE_CODE: claude_code_status}


def detect(providers: Iterable[str] = (CODEX, CLAUDE_CODE), *,
           timeout: float = CHECK_TIMEOUT_SECONDS) -> dict[str, SubscriptionStatus]:
    """Check several subscriptions at once (each in its own thread, each bounded by ``timeout``)."""
    wanted = [provider for provider in dict.fromkeys(providers) if provider in CHECKS]
    if not wanted:
        return {}
    with ThreadPoolExecutor(max_workers=len(wanted), thread_name_prefix="bello-sign-in") as pool:
        futures = {provider: pool.submit(_checked, provider, timeout) for provider in wanted}
        return {provider: future.result() for provider, future in futures.items()}


def _checked(provider: str, timeout: float) -> SubscriptionStatus:
    try:
        return CHECKS[provider](timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - a broken check is "unknown", never a stop
        return SubscriptionStatus(provider, "unknown", detail=_unknown_detail(exc))


def _unknown_detail(exc: BaseException) -> str:
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, subprocess.TimeoutExpired)) or "timed out" in str(exc):
        return "the status check timed out"
    return f"the status check failed ({type(exc).__name__})"
