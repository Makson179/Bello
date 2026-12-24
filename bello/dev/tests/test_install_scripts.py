"""The one-line installers: valid scripts whose dry run prints every step and changes nothing.

The real installs (Astral's uv installer, `uv tool install` of a freshly built wheel, `bello doctor`)
run in the install-scripts workflow on Linux, macOS and Windows.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
INSTALL_SH = ROOT / "dev" / "scripts" / "install.sh"
INSTALL_PS1 = ROOT / "dev" / "scripts" / "install.ps1"
PYTHONS = ">=3.11,<3.15"
posix = pytest.mark.skipif(os.name == "nt" or not Path("/bin/sh").exists(), reason="install.sh is for macOS and Linux")


def _stub(directory: Path, name: str, body: str) -> Path:
    path = directory / name
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _install_sh(tmp_path: Path, *args: str, system: str = "Darwin", stubs: dict[str, str] | None = None,
                **env: str) -> subprocess.CompletedProcess[str]:
    """Dry run with a PATH that holds only the given stubs (so no real uv, curl or bwrap)."""
    bin_dir = tmp_path / "stub-bin"
    bin_dir.mkdir(exist_ok=True)
    called = tmp_path / "called"
    _stub(bin_dir, "uname", f'echo "{system}"')
    for name, body in {"curl": f'echo curl >> "{called}"; exit 97', "sudo": f'echo sudo >> "{called}"; exit 97',
                       **(stubs or {})}.items():
        _stub(bin_dir, name, body)
    environment = {"HOME": os.environ["HOME"], "PATH": str(bin_dir), "BELLO_INSTALL_DRY_RUN": "1",
                   "UV_INSTALL_DIR": str(tmp_path / "uv-not-installed"), **env}
    result = subprocess.run(["/bin/sh", str(INSTALL_SH), *args], env=environment, capture_output=True, text=True,
                            timeout=60, check=False)
    assert not called.exists(), "a dry run must not run curl, sudo or any other command"
    return result


@posix
def test_install_sh_is_valid_posix_shell():
    assert subprocess.run(["/bin/sh", "-n", str(INSTALL_SH)], check=False).returncode == 0
    assert os.access(INSTALL_SH, os.X_OK)


@posix
@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck is not installed")
def test_install_sh_is_shellcheck_clean():
    # --norc: the same checks on every machine, whatever .shellcheckrc it has.
    result = subprocess.run([shutil.which("shellcheck"), "--norc", str(INSTALL_SH)], capture_output=True, text=True,
                            check=False)
    assert result.returncode == 0, result.stdout


@posix
def test_without_uv_the_dry_run_installs_uv_with_astrals_installer_then_bello(tmp_path):
    wheel = "/made-up/wheels/bello-0.0.0-py3-none-any.whl"
    result = _install_sh(tmp_path, BELLO_INSTALL_SPEC=wheel)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert "  would run: sh -c curl -LsSf https://astral.sh/uv/install.sh | sh" in lines
    assert f"  would run: uv tool install --upgrade --python {PYTHONS} {wheel}" in lines
    assert lines[-2:] == ["Dry run: nothing was installed.", 'Next, in your project\'s folder:  bello "your task"']
    assert not (tmp_path / "uv-not-installed").exists()


@posix
def test_an_installed_uv_is_used_and_bello_is_the_default(tmp_path):
    result = _install_sh(tmp_path, stubs={"uv": 'echo "uv must not run in a dry run" >&2; exit 97'})
    uv = tmp_path / "stub-bin" / "uv"
    assert result.returncode == 0, result.stderr
    assert f"Using uv: {uv}" in result.stdout
    assert f"  would run: {uv} tool install --upgrade --python {PYTHONS} bello" in result.stdout
    assert "astral.sh" not in result.stdout


@posix
def test_uv_from_its_install_folder_is_found_without_path(tmp_path):
    folder = tmp_path / "uv-folder"
    folder.mkdir()
    uv = _stub(folder, "uv", "exit 97")
    result = _install_sh(tmp_path, "--dry-run", UV_INSTALL_DIR=str(folder))
    assert result.returncode == 0 and f"Using uv: {uv}" in result.stdout


@posix
def test_linux_without_bubblewrap_prints_the_install_command_and_never_runs_sudo(tmp_path):
    result = _install_sh(tmp_path, system="Linux")
    assert result.returncode == 0, result.stderr
    assert "Bello runs agents in a sandbox, which on Linux needs bubblewrap; it is not installed." in result.stdout
    assert ("Install it with:  sudo " in result.stdout
            or "Install the bubblewrap package with your distribution's package manager." in result.stdout)
    assert "bubblewrap" not in _install_sh(tmp_path, system="Darwin").stdout


@posix
@pytest.mark.parametrize("args,system,code,message", [
    (["--bogus"], "Darwin", 2, "unknown option --bogus"),
    ([], "FreeBSD", 1, "on Windows run install.ps1"),
])
def test_unknown_options_and_systems_stop_before_any_step(tmp_path, args, system, code, message):
    result = _install_sh(tmp_path, *args, system=system)
    assert result.returncode == code and message in result.stderr and "would run" not in result.stdout


def _powershell() -> str | None:
    return shutil.which("pwsh") or shutil.which("powershell")


@pytest.mark.skipif(_powershell() is None, reason="PowerShell is not installed")
def test_install_ps1_parses_and_its_dry_run_prints_every_step(tmp_path):
    shell = _powershell()
    parse = (f"$t=$null; $e=$null; [void][System.Management.Automation.Language.Parser]::ParseFile("
             f"'{INSTALL_PS1}', [ref]$t, [ref]$e); if ($e) {{ $e | ForEach-Object {{ $_.ToString() }}; exit 1 }}")
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", parse],
                            capture_output=True, text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    # None of this machine's own: no BELLO_INSTALL_SPEC, and no folder with a uv that install.ps1 would find on PATH
    # (Windows finds uv.exe, uv.cmd and the rest through PATHEXT).
    names = ["uv"] if os.name != "nt" else [
        "uv" + extension for extension in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if extension]
    path = os.pathsep.join(entry for entry in os.environ.get("PATH", "").split(os.pathsep)
                           if entry and not any((Path(entry) / name).exists() for name in names))
    environment = {**{name: value for name, value in os.environ.items() if name != "BELLO_INSTALL_SPEC"},
                   "BELLO_INSTALL_DRY_RUN": "1", "UV_INSTALL_DIR": str(tmp_path / "uv-not-installed"), "PATH": path}
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                             str(INSTALL_PS1)], env=environment, capture_output=True, text=True, timeout=120,
                            check=False)
    if os.name != "nt":
        assert result.returncode != 0 and "install.ps1 is for Windows" in result.stdout + result.stderr
        return
    assert result.returncode == 0, result.stdout + result.stderr
    assert "-Command irm https://astral.sh/uv/install.ps1 | iex" in result.stdout
    assert f"  would run: uv tool install --upgrade --python {PYTHONS} bello" in result.stdout
    assert "Dry run: nothing was installed." in result.stdout
    assert not (tmp_path / "uv-not-installed").exists()
