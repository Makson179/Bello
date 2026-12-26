"""`bello doctor`: what is ready, which subscriptions are signed in, and the Bello plugin of the coding agents.

The sign-in lines ask the official CLIs that are already installed for their own status
(supervisor/runtime/subscriptions.py), side by side and each with a short timeout. Doctor downloads and
installs nothing for its checks (the update check reads only PyPI's version number), never signs in and
never sends a model request.

After the checks, in a terminal, it asks once whether to add the Bello plugin to the coding agents found that
do not have it (supervisor/plugin_install.py). Elsewhere it only names the command.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from supervisor.executables import resolve_trusted_executable
from supervisor import update_check

if TYPE_CHECKING:
    from supervisor.plugin_install import Agent
    from supervisor.runtime.subscriptions import SubscriptionStatus


APP_SERVER_REQUIRED_SCHEMA_FILES = (
    "ClientRequest.json",
    "ServerRequest.json",
    "TurnStartParams.json",
    "CommandExecutionRequestApprovalParams.json",
)


# "info": an optional route that is not set up, which is not a problem while another one Bello can use is.
DoctorLevel = Literal["ok", "info", "warn", "fail"]


@dataclass(frozen=True)
class DoctorResult:
    level: DoctorLevel
    message: str
    detail: str | None = None


def run_doctor() -> int:
    results = collect_doctor_results()
    print("Bello doctor")
    print()
    for result in results:
        _print_result(result)
    _plugin_step()
    return 1 if any(result.level == "fail" for result in results) else 0


def _print_result(result: DoctorResult) -> None:
    print(format_result(result))
    if result.detail:
        print(f"  {result.detail}")


_PLUGIN_COMMAND = "bello plugin install"


def _plugin_step() -> None:
    """The Bello plugin of the coding agents found: offered in a terminal, only reported elsewhere.

    The plugin is optional: whatever happens here, doctor goes on and keeps its exit code.
    """
    from supervisor.plugin_install import AGENTS, app_executable, has_plugin

    try:
        found = [agent for agent in AGENTS if _agent_executable(agent.command) or app_executable(agent)]
        missing = [agent for agent in found if not has_plugin(agent)]
        if missing and _can_ask():
            _offer_plugin(missing)
            return
        for agent in missing:
            _print_result(DoctorResult("info", f"{agent.name}: Bello plugin not installed, install it with: "
                                       f"{_PLUGIN_COMMAND}"))
        if not found:
            _print_result(DoctorResult("info", "Bello plugin: no codex or claude on PATH to add it to"))
        elif not missing:
            _print_result(DoctorResult("ok", f"Bello plugin: installed in {_names(found)}"))
    except Exception as exc:  # noqa: BLE001 - an optional step never breaks doctor
        _print_result(DoctorResult("warn", f"Bello plugin: status unknown ({type(exc).__name__})",
                                   f"Add it with: {_PLUGIN_COMMAND}"))


def _agent_executable(name: str) -> str | None:
    """A coding agent on PATH, never one that only lies in the current folder.

    Unlike `_doctor_executable` it may be below that folder: on Windows a new terminal opens in the user's
    home, where npm and Claude Code install their programs.
    """
    return resolve_trusted_executable(name)


def _can_ask() -> bool:
    """Whether somebody can answer a question here. CI, and Codex for its own commands, may offer a terminal too."""
    from supervisor.ui.cli import _truthy

    if any(_truthy(os.environ.get(name)) for name in ("CI", "CODEX_CI")):
        return False
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, OSError, ValueError):  # no stream at all, or a closed one
        return False


def _offer_plugin(agents: list[Agent]) -> None:
    import click

    from supervisor.plugin_install import install_plugins, report_lines

    print()
    try:
        wanted = click.confirm(f"Add the Bello plugin to {_names(agents)}?", default=True, prompt_suffix=" ")
    except click.Abort:  # Ctrl+C or the end of the input
        print()
        wanted = False
    if not wanted:
        print(f"Add it later with: {_PLUGIN_COMMAND}")
        return
    print("Adding the Bello plugin, this can take a minute...")
    try:
        lines = report_lines(install_plugins(agents=agents, which=_agent_executable))
    except KeyboardInterrupt:
        lines = ["", f"Stopped. Add it later with: {_PLUGIN_COMMAND}"]
    for line in lines:
        print(line)


def _names(agents: list[Agent]) -> str:
    return " and ".join(agent.name for agent in agents)


def collect_doctor_results() -> list[DoctorResult]:
    results: list[DoctorResult] = []
    results.append(_python_version_result())
    results.extend(_platform_results())

    git_path = _doctor_executable("git")
    results.append(
        DoctorResult("ok", f"Git found: {git_path}")
        if git_path
        else DoctorResult("fail", "Git not found on PATH", _missing_git_detail())
    )

    results.extend(_runtime_dependency_results())
    results.append(_run_map_result())
    results.extend(_subscription_results())

    info = update_check.read_install_info()
    if not info.metadata_available:
        results.append(DoctorResult("fail", "Bello package metadata could not be read", info.warning))
    else:
        results.append(DoctorResult("ok", f"Bello package: {info.package_name} {info.version}"))

    executable = _doctor_executable("bello")
    if executable:
        results.append(DoctorResult("ok", f"Bello executable: {executable}"))
    else:
        detail = "Close and reopen the terminal after installation so PATH changes take effect." if _is_windows() else None
        results.append(DoctorResult("warn", "bello command not found on PATH", detail))
    results.append(DoctorResult("ok", f"Bello install mode: {info.install_mode}"))

    if update_check.skip_update_check_enabled():
        results.append(
            DoctorResult(
                "ok",
                "Bello update check skipped",
                f"{update_check.SKIP_UPDATE_CHECK_ENV}=1",
            )
        )
    else:
        status = update_check.check_for_update(info)
        if status.state == update_check.UpdateState.CURRENT:
            results.append(DoctorResult("ok", "Bello is up to date"))
        elif status.state == update_check.UpdateState.OUTDATED:
            results.append(
                DoctorResult(
                    "warn",
                    f"Update available: {status.latest_version}",
                    "Run: bello update",
                )
            )
        else:
            results.append(DoctorResult("warn", "Could not check for Bello updates", status.warning))

    return results


def _runtime_dependency_results() -> list[DoctorResult]:
    from supervisor.appserver import AppServerError
    from supervisor.runtime.claude import ClaudeBackend
    from supervisor.runtime.install import node_executable, worker_command

    results: list[DoctorResult] = [_codex_executable_result()]
    try:
        node = node_executable()
        results.append(DoctorResult("ok", f"Node.js supported: {node}"))
        worker_command()
        results.append(DoctorResult("ok", "Pinned Pi runtime installed"))
    except Exception as exc:
        results.append(DoctorResult("warn", "Pi runtime dependency check failed",
                                    f"{str(exc).rstrip('.')}. Required only for Pi providers; native Codex does "
                                    "not need Pi."))
    results.append(_sandbox_dependency_result())
    results.append(_claude_dependency_result(ClaudeBackend, AppServerError))
    results.append(_distiller_result())
    return results


def _codex_executable_result() -> DoctorResult:
    """The Codex a run starts, in the detector's order: BELLO_CODEX_BINARY, Bello's pinned helper, codex on PATH."""
    from supervisor.runtime import subscriptions

    override = os.environ.get("BELLO_CODEX_BINARY", "").strip()
    if override:
        found = _doctor_executable(override)
        if found:
            return DoctorResult("ok", f"Codex executable (BELLO_CODEX_BINARY): {found}")
        return DoctorResult("warn", f"Codex executable named by BELLO_CODEX_BINARY not found: {override}",
                            "It replaces Bello's pinned helper and the codex on PATH: point it at a Codex "
                            "executable or unset it. Needed only for Codex (openai-codex) roles.")
    helper = subscriptions.installed_codex_helper()
    if helper is not None:
        return DoctorResult("ok", f"Codex executable (Bello's pinned helper): {helper}")
    codex = _doctor_executable("codex")
    if subscriptions.codex_helper_pinned():
        from supervisor.runtime.native_codex_archives import megabytes, pinned_helper_download
        download = pinned_helper_download()
        size = f" (about {megabytes(download[0])}, {download[1]})" if download else ""
        return DoctorResult("ok", f"Codex executable: Bello's pinned helper will be fetched automatically on first use"
                            f"{size}", f"Also found on PATH: {codex}" if codex else None)
    if codex:
        return DoctorResult("ok", f"Codex executable (on PATH): {codex}")
    return DoctorResult("warn", "Codex executable not found", _missing_codex_detail())


def _run_map_result() -> DoctorResult:
    """Whether a run in this folder starts its map and opens it in the browser (nothing is started here)."""
    from supervisor.ui.cli import browser_unavailable, run_map_switches, saved_run_map

    start, open_map = run_map_switches(Path.cwd(), ui=None, no_open=False)
    saved = saved_run_map(Path.cwd())
    if not start:
        why = "" if saved == "off" else " (BELLO_UI turns it off)"
        return DoctorResult("info", f"Run map: off{why}; `bello ui` opens a run's map, --ui turns it on for one run")
    if not open_map:
        return DoctorResult("ok", "Run map: starts with every run and prints its link (this folder's saved run_map "
                            "is link)")
    reason = browser_unavailable()
    if reason:
        return DoctorResult("ok", "Run map: starts with every run and prints its link; no browser is opened here "
                            f"({reason})")
    return DoctorResult("ok", "Run map: starts with every run, prints its link and opens it once in the browser",
                        "--no-ui runs without it, --no-open only prints the link; `bello config` saves either.")


def _subscription_results() -> list[DoctorResult]:
    """One line per subscription, as its own official CLI reports it: Codex, Claude Code, then each ACP harness.

    The checks run side by side, so the slowest one's timeout bounds them all.
    """
    from supervisor.runtime import subscriptions

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="bello-doctor") as pool:
        found = pool.submit(subscriptions.detect)
        harnesses = pool.submit(subscriptions.acp_statuses)
        core, acp = list(found.result().values()), harnesses.result()
    # Bello starts a task once Codex or Claude Code is signed in; the other one and every ACP harness are
    # optional then. With neither signed in, the lines that can change that are warnings.
    needed = not any(status.signed_in for status in core)
    results = [_subscription_result(status, needed=needed) for status in core]
    if needed:
        last = max((index for index, status in enumerate(core) if status.state != "unknown"), default=None)
        if last is not None:
            note = "Bello needs Codex or Claude Code signed in to start a task; either one is enough."
            detail = results[last].detail
            results[last] = replace(results[last], detail=f"{detail} {note}" if detail else note)
    results.extend(_subscription_result(status, needed=False) for status in acp)
    return results


def _subscription_result(status: SubscriptionStatus, *, needed: bool) -> DoctorResult:
    """[OK] signed in; [WARN] unknown (with no sign-in command) or a needed route; otherwise neutral."""
    label = status.label
    if status.signed_in:
        return DoctorResult("ok", f"{label}: signed in" + (f" ({status.plan})" if status.plan else ""))
    if status.state == "unknown":
        return DoctorResult("warn", f"{label}: sign-in status unknown ({status.detail or 'no answer'})")
    level: DoctorLevel = "warn" if needed else "info"
    if status.state == "not-installed":
        return DoctorResult(level, f"{label}: not installed, {_not_installed_text(status)}")
    if status.detail.startswith("the environment sets "):
        # The variables move Claude Code off the subscription: a sign-in would not change that.
        return DoctorResult(level, f"{label}: {status.detail}",
                            "Unset them for Bello (signing in again does not change this); use an explicit "
                            "anthropic/<model> Pi route for API billing.")
    if status.detail in ("", "not signed in"):
        return DoctorResult(level, f"{label}: not signed in, sign in with: {status.login_command}")
    return DoctorResult(level, f"{label}: {status.detail}; sign in with: {status.login_command}")


def _not_installed_text(status: SubscriptionStatus) -> str:
    from supervisor.runtime import subscriptions

    if status.provider == subscriptions.CODEX:
        if status.fetched_on_first_use:
            # `bello runtime login openai-codex` prepares that helper to sign in with, as a run would.
            return ("Bello fetches its pinned Codex helper automatically on first use; "
                    f"sign in with: {status.login_command}")
        return "install the Codex CLI"
    if status.provider == subscriptions.CLAUDE_CODE:
        if status.fetched_on_first_use:
            # `bello runtime login claude-code` installs what is missing, then opens Claude Code's own sign-in.
            return f"Bello fetches its official CLI automatically on first use; sign in with: {status.login_command}"
        return "install Bello's optional claude extra, which bundles its official CLI"
    return status.detail or "see its install instructions"


def _claude_dependency_result(backend: type, error_type: type[Exception]) -> DoctorResult:
    """File-level readiness only: the same official-CLI contract as backend startup.

    Nothing is run or downloaded here; the sign-in lines ask an installed CLI for its status.
    """
    from supervisor.runtime.claude_cli import (
        ClaudeCliError, INSTALL_COMMAND, download_size, download_source, managed_release,
    )

    try:
        cli = backend._official_cli()
    except ClaudeCliError as exc:
        if exc.kind == "missing-sdk":
            return _claude_sdk_missing_result(exc)
        release = managed_release()
        if exc.kind == "not-prepared" and release is not None:
            return DoctorResult(
                "ok", f"Official Claude Code CLI {release.cli_version} will be fetched automatically on first use "
                f"(about {download_size(release) // 1_000_000} MB, {download_source(release)})",
                "Bello downloads the official build paired with its pinned claude-agent-sdk from Anthropic and checks "
                "its pinned SHA-256. Optional subscription backend.",
            )
        if exc.kind in {"not-prepared", "invalid-cache", "sdk-mismatch"}:
            return DoctorResult(
                "warn", "Claude Code subscription backend is installed but its official CLI is not ready",
                f"{exc}. A standalone claude on PATH does not replace Bello's verified CLI. "
                "Not required for Pi/API providers.",
            )
        return DoctorResult(
            "warn", "Claude Code subscription backend is not installed or is incomplete",
            f"{exc}. Install Bello with the optional `claude` extra to use this backend, then run "
            f"`{INSTALL_COMMAND}`. A standalone claude on PATH does not replace the SDK bundle. "
            "Not required for Pi/API providers.",
        )
    except (error_type, OSError) as exc:
        return DoctorResult(
            "warn", "Claude Code subscription backend is not installed or is incomplete",
            f"{exc}. Install Bello with the optional `claude` extra to use this backend. "
            "A standalone claude on PATH does not replace the SDK bundle. Not required for Pi/API providers.",
        )
    if cli.source == "sdk-bundle":
        return DoctorResult("ok", f"Official Claude Code SDK bundle found: {cli.path}",
                            "Optional subscription backend.")
    return DoctorResult(
        "ok", f"Official Claude Code CLI {cli.cli_version} found (Bello-verified download): {cli.path}",
        "Bello uses the official build explicitly paired with its pinned claude-agent-sdk, from Anthropic and "
        "checked against its pinned SHA-256. Optional subscription backend.",
    )


def _claude_sdk_missing_result(error: Exception) -> DoctorResult:
    """Claude Code's claude-agent-sdk is not installed: the first use installs it, unless this Python cannot."""
    from supervisor.runtime import dependency_install

    refusal = dependency_install.install_refusal(dependency_install.CLAUDE_EXTRA)
    if refusal:
        return DoctorResult("warn", "Claude Code dependency not installed: claude-agent-sdk",
                            f"{refusal}. Not required for Pi/API providers.")
    plan = dependency_install.claude_sdk_plan() or dependency_install.SDK_DISTRIBUTION
    return DoctorResult(
        "ok", f"Claude Code support ({plan}) will be fetched automatically on first use",
        "A run that uses Claude Code, `bello runtime login claude-code` or `bello runtime install claude-code` "
        "installs it into Bello's environment. Optional subscription backend.",
    )


# The published log-distiller model's download size (distiller_download announces "~599 MB").
_DISTILLER_MODEL_MB = 599


def _distiller_result() -> DoctorResult:
    """The optional log distiller, off unless turned on: is its model in the local cache? Nothing is downloaded."""
    from supervisor.runtime import distiller, distiller_download

    try:
        distiller.require_dependencies()
    except RuntimeError as exc:
        return _distiller_packages_missing_result(exc)
    try:
        model = distiller_download.default_bundle_path()
        present = all((model / name).is_file() for name in distiller_download.MODEL_FILES)
    except Exception as exc:  # noqa: BLE001 - only a report; a run checks the cache itself
        return DoctorResult("warn", "Log distiller (optional, off unless turned on): its model cache could not be "
                            f"checked ({type(exc).__name__})")
    if present:
        return DoctorResult("ok", f"Log distiller (optional, off unless turned on): model downloaded: {model}")
    return DoctorResult("ok", "Log distiller (optional, off unless turned on): its model will be fetched "
                        f"automatically on first use ({_DISTILLER_MODEL_MB} MB)")


def _distiller_packages_missing_result(error: Exception) -> DoctorResult:
    """The log distiller's Python packages are missing: the first run with it on installs them, unless this
    Python cannot."""
    from supervisor.runtime import dependency_install

    refusal = dependency_install.install_refusal(dependency_install.DISTILLER_EXTRA)
    if refusal:
        return DoctorResult("info", "Log distiller (optional, off unless turned on): its Python packages are not "
                            "installed", refusal)
    plan = dependency_install.distiller_plan() or "its packages"
    return DoctorResult("info", "Log distiller (optional, off unless turned on): its Python packages "
                        f"({plan}) will be fetched automatically on first use",
                        "The first run with the distiller on installs them into Bello's environment, then fetches "
                        "its model "
                        f"({_DISTILLER_MODEL_MB} MB).")


def _sandbox_dependency_result() -> DoctorResult:
    from supervisor.runtime import sandbox, windows_sandbox

    system = platform.system()
    try:
        if system == "Linux":
            backend = sandbox._linux_launcher()
        elif system == "Darwin":
            backend = sandbox._trusted_launcher(Path("/usr/bin/sandbox-exec"), "macOS sandbox-exec")
        elif system == "Windows":
            # Check the installed helper without executing it or changing ACLs.
            # The actual run preflight checks the writable workspace authority.
            backend = windows_sandbox._helper_path(Path.cwd(), "read-only")
        else:
            raise sandbox.SandboxUnavailableError(f"Unsupported sandbox platform: {system}")
    except (sandbox.SandboxUnavailableError, windows_sandbox.WindowsSandboxUnavailableError, OSError) as exc:
        detail = str(exc)
        if system == "Linux":
            detail += f". {_bubblewrap_install_hint()}"
        detail += ". Bello will not silently run outside its configured sandbox."
        return DoctorResult("fail", "No supported OS sandbox is available", detail)
    detail = "The run preflight also checks whether the sandbox can actually start with the requested workspace permissions."
    if system == "Windows":
        detail += (
            " Check one-time host preparation with `bello runtime windows-sandbox status`. "
            "If needed, run `bello runtime windows-sandbox prepare` in an administrator terminal; "
            "normal tasks do not require elevation. Check NUL device access separately with "
            "`bello runtime windows-sandbox status --null-device`; if missing, explicitly run "
            "`bello runtime windows-sandbox prepare --null-device` as administrator. "
            "Windows resets the NUL permission on reboot. Offline runs additionally require "
            "`bello runtime windows-sandbox prepare --network` once as administrator; "
            "inspect that fixed service with `bello runtime windows-sandbox status --network`."
        )
    return DoctorResult("ok", f"OS sandbox executable found: {backend}", detail)


def _bubblewrap_install_hint() -> str:
    try:
        release = platform.freedesktop_os_release()
    except OSError:
        release = {}
    families = [release.get("ID", ""), *release.get("ID_LIKE", "").split()]
    commands = {
        "debian": "sudo apt install bubblewrap",
        "ubuntu": "sudo apt install bubblewrap",
        "fedora": "sudo dnf install bubblewrap",
        "rhel": "sudo dnf install bubblewrap",
        "arch": "sudo pacman -S bubblewrap",
        "opensuse": "sudo zypper install bubblewrap",
        "alpine": "sudo apk add bubblewrap",
    }
    command = next((commands[family] for family in families if family in commands), None)
    action = f"Install the system package with: {command}" if command else (
        "Install the bubblewrap system package using your distribution's package manager"
    )
    return f"{action}. This is a suggestion only; Bello does not install system packages automatically"


def format_result(result: DoctorResult) -> str:
    marker = {"ok": "[OK]", "info": "[--]", "warn": "[WARN]", "fail": "[FAIL]"}[result.level]
    return f"{marker} {result.message}"


def _python_version_result() -> DoctorResult:
    version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info >= (3, 11):
        return DoctorResult("ok", f"Python {version}")
    detail = "Install Python 3.11 or newer from python.org and reopen the terminal." if _is_windows() else "Python 3.11 or newer is required"
    return DoctorResult("fail", f"Python {version}", detail)


def _is_windows() -> bool:
    return sys.platform == "win32" or platform.system().casefold() == "windows"


def _doctor_executable(name: str) -> str | None:
    # Test doubles can emulate Windows reporting on another host, but strict
    # CreateProcess resolution is required only on a real native-Windows
    # interpreter.
    if sys.platform != "win32":
        return shutil.which(name)
    return resolve_trusted_executable(name, cwd=Path.cwd(), windows=True)


def _platform_results() -> list[DoctorResult]:
    system = platform.system() or "unknown"
    release = platform.release() or "unknown release"
    version = platform.version()
    if not _is_windows():
        return [DoctorResult("ok", f"Platform: {system} {release}")]
    return [
        _windows_version_result(release, version),
        _windows_architecture_result(),
        _windows_shell_result(),
    ]


def _windows_version_result(release: str, version: str) -> DoctorResult:
    build = _windows_build_number(version)
    product_type: int | None = None
    getwindowsversion = getattr(sys, "getwindowsversion", None)
    if callable(getwindowsversion):
        try:
            native_version = getwindowsversion()
            build = int(native_version.build)
            product_type = int(native_version.product_type)
        except (AttributeError, OSError, TypeError, ValueError):
            pass

    release_key = release.casefold().replace(" ", "")
    server_release = "server" in release_key
    is_server = (product_type is not None and product_type != 1) or server_release
    if is_server:
        supported = build is not None and build >= 20348
        if build is None:
            supported = release_key in {"2022server", "server2022", "2025server", "server2025"}
    else:
        supported = release_key == "11" or (build is not None and build >= 22000)

    detail = f"build {version}" if version else None
    if supported:
        return DoctorResult("ok", f"Native Windows detected: {release}", detail)
    detected = f"; detected build {build}" if build is not None else ""
    return DoctorResult(
        "fail",
        f"Unsupported native Windows version: {release}",
        "Bello supports Windows 11 or Windows Server 2022/2025"
        f"{detected}. Upgrade Windows or use the WSL installation path.",
    )


def _windows_build_number(version: str) -> int | None:
    numbers = [int(value) for value in version.split(".") if value.isdigit()]
    return numbers[-1] if numbers else None


def _windows_architecture_result() -> DoctorResult:
    machine = (platform.machine() or "unknown").strip()
    machine_key = machine.casefold()
    bits = struct.calcsize("P") * 8
    supported_machine = machine_key in {"amd64", "x64", "x86_64"}
    if bits == 64 and supported_machine:
        return DoctorResult("ok", f"Windows architecture: {machine} ({bits}-bit Python)")
    return DoctorResult(
        "fail",
        f"Unsupported Windows architecture: {machine} ({bits}-bit Python)",
        "Install 64-bit x86 Windows and a 64-bit Python build. Windows on ARM and 32-bit Python are not supported.",
    )


def _windows_shell_result() -> DoctorResult:
    for executable in ("pwsh", "powershell", "cmd"):
        path = _doctor_executable(executable)
        if path:
            return DoctorResult("ok", f"Windows shell found: {path}")
    return DoctorResult(
        "fail",
        "No supported Windows shell found on PATH",
        "Install PowerShell 7 (pwsh) or restore Windows PowerShell/cmd.exe, then reopen the terminal.",
    )


def _missing_git_detail() -> str:
    if _is_windows():
        return "Install Git for Windows, select the option to add Git to PATH, then reopen the terminal."
    return "Install Git and ensure the git executable is on PATH."


def _missing_codex_detail() -> str:
    if _is_windows():
        where = "install the native Codex CLI and make sure codex.exe or codex.cmd is on PATH"
    else:
        where = "install the Codex CLI and make sure codex is on PATH"
    return f"Bello pins no Codex helper for this platform: {where}. Needed only for Codex (openai-codex) roles."


def _probe_result(args: list[str], ok_message: str, fail_message: str, *, timeout: float = 10.0) -> DoctorResult:
    try:
        completed = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except OSError as exc:
        return DoctorResult("fail", fail_message, str(exc))
    except subprocess.TimeoutExpired:
        return DoctorResult("fail", fail_message, f"{args[0]} timed out")
    output = (completed.stdout + completed.stderr).strip()
    if completed.returncode == 0:
        detail = output.splitlines()[0] if output else None
        return DoctorResult("ok", ok_message, detail)
    return DoctorResult("fail", fail_message, output or f"exit code {completed.returncode}")


def _schema_generation_result(codex_executable: str | None = None) -> DoctorResult:
    with tempfile.TemporaryDirectory(prefix="bello-doctor-schema-") as tmp_dir:
        out_dir = Path(tmp_dir)
        try:
            codex_executable = codex_executable or _doctor_executable("codex")
            if codex_executable is None:
                return DoctorResult(
                    "fail",
                    "app-server schema generation failed",
                    "trusted Codex executable not found on PATH",
                )
            completed = subprocess.run(
                [codex_executable, "app-server", "generate-json-schema", "--experimental", "--out", str(out_dir)],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return DoctorResult("fail", "app-server schema generation failed", str(exc))
        if completed.returncode != 0:
            return DoctorResult("fail", "app-server schema generation failed", (completed.stdout + completed.stderr).strip())

        for name in APP_SERVER_REQUIRED_SCHEMA_FILES:
            path = _schema_file(out_dir, name)
            if path is None:
                return DoctorResult("fail", f"app-server schema missing required file: {name}")
            try:
                json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:
                return DoctorResult("fail", f"app-server schema file unreadable: {name}", str(exc))
    return DoctorResult("ok", "app-server schema generation OK")


def _schema_file(out_dir: Path, name: str) -> Path | None:
    direct = out_dir / name
    if direct.exists():
        return direct
    nested = out_dir / "v2" / name
    if nested.exists():
        return nested
    return None

