"""Install an optional feature's pinned packages into Bello's own environment on first use.

The ``claude`` extra still installs its packages up front. Otherwise a run whose roles use Claude Code,
``bello runtime install claude-code`` and ``bello runtime login claude-code`` install what is
missing, with the requirement specifiers of this installed release's own metadata (the pins
live in pyproject only).

The installer is this environment's own: pip when this Python can import it (pipx
environments import pip from pipx's shared libraries), else uv (uv tool environments have no
pip). Bello never changes a Python that is not a pipx or virtual environment; it names the
command to run instead.

A run installs before its controller starts: crash recovery binds the installed
distributions (``controller_recovery.implementation_fingerprint``), so nothing is installed
once a run has begun.
"""

from __future__ import annotations

from dataclasses import dataclass
import importlib
import importlib.metadata as metadata
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Callable

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from supervisor.executables import resolve_trusted_executable


DISTRIBUTION_NAME = "bello"
CLAUDE_EXTRA = "claude"
SDK_DISTRIBUTION = "claude-agent-sdk"
_OUTPUT_TAIL_LINES = 20

# Download sizes in MB, measured on PyPI for this release's pin (cp311-cp314). The SDK's wheels
# (141-151 MB) bundle a Claude Code CLI that Bello never runs where it pairs the SDK with its own
# managed CLI (claude_cli.MANAGED_RELEASES), so there it builds the 0.4 MB source package: pure
# Python, no compiler. Dependencies are those a base Bello environment lacks (mcp and its HTTP
# stack, cryptography; pywin32 on Windows).
_SDK_MEASURED_VERSION = "0.2.193"
_SDK_SOURCE_MB = 0.4
_SDK_DEPENDENCIES_MB = {("Darwin", "arm64"): 6, ("Darwin", "x86_64"): 10, ("Linux", "arm64"): 6,
                        ("Linux", "x86_64"): 6, ("Windows", "x86_64"): 12}


class DependencyInstallError(RuntimeError):
    """A missing optional package Bello could not install; the message names what to run."""


@dataclass(frozen=True)
class _Plan:
    extra: str
    label: str
    purpose: str
    size: str | None
    requirements: tuple[Requirement, ...]
    # (installer options, requirements) per installer run, in order.
    steps: tuple[tuple[tuple[str, ...], tuple[Requirement, ...]], ...]

    def describe(self) -> str:
        return f"{self.label} ({self.size})" if self.size else self.label


def claude_sdk_plan() -> str | None:
    """What Claude Code support installs into Bello's environment, with its size; None when installed."""
    try:
        plan = _claude_plan()
    except DependencyInstallError:
        return SDK_DISTRIBUTION
    return None if plan is None else plan.describe()


def ensure_claude_sdk(echo: Callable[[str], None]) -> bool:
    """Install the pinned claude-agent-sdk when it is missing; True when this call installed it."""
    return _ensure(_claude_plan, echo)


def install_refusal(extra: str) -> str | None:
    """Why Bello cannot install an extra's missing packages itself, naming the command to run; else None."""
    plan = {CLAUDE_EXTRA: _claude_plan}[extra]()
    if plan is None:
        return None
    try:
        _installer(plan)
    except DependencyInstallError as exc:
        return str(exc)
    return None


def _claude_plan() -> _Plan | None:
    try:
        metadata.version(SDK_DISTRIBUTION)
    except metadata.PackageNotFoundError:
        pass
    else:
        return None
    requirements = _extra_requirements(CLAUDE_EXTRA)
    if len(requirements) != 1 or canonicalize_name(requirements[0].name) != SDK_DISTRIBUTION:
        raise DependencyInstallError("Installed Bello metadata does not specify its Claude SDK dependency")
    requirement = requirements[0]
    pinned = [spec.version for spec in requirement.specifier if spec.operator == "=="]
    label = f"{requirement.name} {pinned[0]}" if len(pinned) == 1 else _requirement_text(requirement)
    from supervisor.runtime import claude_cli
    options: tuple[str, ...] = ()
    size = None
    if claude_cli.managed_release() is not None:
        # The wheels' bundled CLI copy is never run here: Bello runs its own managed CLI.
        options = ("--no-binary", requirement.name)
        dependencies = _SDK_DEPENDENCIES_MB.get(_platform())
        if pinned == [_SDK_MEASURED_VERSION] and dependencies is not None:
            size = f"source package {_SDK_SOURCE_MB} MB plus about {dependencies} MB of dependencies"
    return _Plan(CLAUDE_EXTRA, label, "for Claude Code", size, (requirement,), ((options, (requirement,)),))


def _extra_requirements(extra: str) -> tuple[Requirement, ...]:
    """This installed release's requirements for one extra, read the way `bello update` reads them."""
    try:
        dist = metadata.distribution(DISTRIBUTION_NAME)
    except metadata.PackageNotFoundError as exc:
        raise DependencyInstallError(
            f"Bello's package metadata was not found, so it cannot tell which packages its {extra} extra installs"
        ) from exc
    found = []
    for raw in dist.requires or []:
        requirement = Requirement(raw)
        marker = requirement.marker
        # Only this extra's own entries: not base requirements, nor another extra's copy of the pin.
        if marker is not None and marker.evaluate({"extra": extra}) and not marker.evaluate({"extra": ""}):
            found.append(requirement)
    if not found or any(not requirement.specifier or requirement.url for requirement in found):
        raise DependencyInstallError(f"Installed Bello metadata does not list the packages of its {extra} extra")
    return tuple(found)


def _requirement_text(requirement: Requirement) -> str:
    """The requirement without its marker: `extra == ...` would make the installer skip it."""
    extras = f"[{','.join(sorted(requirement.extras))}]" if requirement.extras else ""
    return f"{requirement.name}{extras}{requirement.specifier}"


def _satisfied(requirement: Requirement) -> bool:
    try:
        version = metadata.version(requirement.name)
    except metadata.PackageNotFoundError:
        return False
    return requirement.specifier.contains(version, prereleases=True)


def _platform() -> tuple[str, str]:
    from supervisor.runtime.native_codex_install import _platform_key

    return _platform_key()


def _ensure(make_plan: Callable[[], _Plan | None], echo: Callable[[str], None]) -> bool:
    plan = make_plan()
    if plan is None:
        return False
    installer = _installer(plan)
    from supervisor.state import FileLock

    lock = FileLock(Path(sys.prefix) / ".bello-dependency-install.lock")
    try:
        lock.__enter__()
    except OSError as exc:
        raise DependencyInstallError(
            f"Could not lock Bello's environment {sys.prefix} to install {plan.label}: {exc}"
        ) from exc
    try:
        # Another Bello may have installed it while this one waited for the lock.
        importlib.invalidate_caches()
        plan = make_plan()
        if plan is None:
            return False
        size = f"{plan.size}; once" if plan.size else "once"
        echo(f"Installing {plan.label} {plan.purpose} into Bello's environment ({size})...")
        for options, requirements in plan.steps:
            _run_installer([*installer, *options, *(_requirement_text(item) for item in requirements)], plan)
        importlib.invalidate_caches()
        unmatched = [_requirement_text(item) for item in plan.requirements if not _satisfied(item)]
        if unmatched or make_plan() is not None:
            raise DependencyInstallError(
                f"The installer finished, but {', '.join(unmatched) or plan.label} "
                f"{'are' if len(unmatched) > 1 else 'is'} still not installed {plan.purpose}. "
                f"Install it yourself with: {_manual_command(plan.extra)}"
            )
    finally:
        lock.__exit__(None, None, None)
    echo(f"Installed {plan.label}.")
    return True


def _installer(plan: _Plan) -> list[str]:
    """This environment's own installer command, or the one command the user can run instead."""
    from supervisor.update_check import detect_install_mode

    if detect_install_mode() == "system":
        raise DependencyInstallError(_refusal(plan, "this Python is not a pipx or virtual environment"))
    if importlib.util.find_spec("pip") is not None:
        # Isolated mode: never import a `pip` from the project folder. No prompt can wait unseen
        # behind the captured output; prefer wheels so no dependency needs a compiler.
        return [sys.executable, "-I", "-m", "pip", "install", "--no-input", "--prefer-binary"]
    uv = resolve_trusted_executable("uv", cwd=Path.cwd(), windows=sys.platform == "win32")
    if uv:
        return [uv, "pip", "install", "--python", sys.executable]
    raise DependencyInstallError(_refusal(plan, "its environment has neither pip nor uv"))


def _refusal(plan: _Plan, reason: str) -> str:
    many = len(plan.requirements) > 1
    return (f"{plan.label} {plan.purpose} {'are' if many else 'is'} not installed, and Bello cannot install "
            f"{'them' if many else 'it'} itself: {reason}. Run: {_manual_command(plan.extra)}")


def _manual_command(extra: str) -> str:
    """The single command that installs an extra the way this Bello was installed."""
    from supervisor.update_check import detect_install_mode

    package = f"'bello[{extra}]'"
    python = f'"{sys.executable}"' if any(character.isspace() for character in sys.executable) else sys.executable
    mode = detect_install_mode()
    prefix = Path(sys.prefix)
    if mode == "pipx":
        return f"pipx install {package} --force"
    if mode == "venv" and (prefix / "uv-receipt.toml").is_file():
        return f"uv tool install {package} --force"
    if mode == "venv" and _created_by_uv(prefix):
        return f"uv pip install --python {python} {package}"
    return f"{python} -m pip install {package}"


def _created_by_uv(prefix: Path) -> bool:
    try:
        lines = (prefix / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    return any(line.partition("=")[0].strip() == "uv" for line in lines if "=" in line)


def _run_installer(command: list[str], plan: _Plan) -> None:
    try:
        # Outside the project: uv reads index settings from a pyproject.toml or uv.toml in the
        # folder it starts in. No timeout: the installers have their own network timeouts, and
        # a killed installer can leave a package half installed.
        completed = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace",
                                   check=False, cwd=tempfile.gettempdir())
    except OSError as exc:
        raise DependencyInstallError(f"Could not start the installer for {plan.label}: {exc}") from exc
    if completed.returncode != 0:
        output = ((completed.stdout or "") + (completed.stderr or "")).strip().splitlines()
        tail = "\n".join(output[-_OUTPUT_TAIL_LINES:])
        raise DependencyInstallError(
            f"Installing {plan.label} {plan.purpose} failed (exit code {completed.returncode}). "
            f"Install it yourself with: {_manual_command(plan.extra)}" + (f"\n\n{tail}" if tail else "")
        )
