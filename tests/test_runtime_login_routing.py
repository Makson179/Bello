import os
import sys
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from supervisor.main import cli
from supervisor.runtime import native_codex_install
from supervisor.runtime.claude_cli import OfficialCli


@pytest.mark.parametrize("provider", ["openai-codex", "claude-code", "openai"])
def test_login_keeps_native_and_api_auth_routes_separate(monkeypatch, tmp_path, provider):
    calls = []
    readiness = []
    monkeypatch.setenv("BELLO_CODEX_BINARY", "/explicit/codex")
    monkeypatch.setattr("subprocess.run", lambda command, **kw: calls.append(command) or SimpleNamespace(returncode=0))
    def official_cli(*, prepare=False):
        readiness.append(prepare)
        return OfficialCli(tmp_path / "claude", "managed-download", "2.1.347")

    monkeypatch.setattr("supervisor.runtime.claude.ClaudeBackend._official_cli", staticmethod(official_cli))
    worker = tmp_path / "worker.mjs"
    worker.with_name("auth.mjs").write_text("fixture")
    monkeypatch.setattr("supervisor.runtime.install.worker_command", lambda: ["/trusted/node", str(worker)])
    result = CliRunner().invoke(cli, ["runtime", "login", provider])
    assert result.exit_code == 0, result.output
    expected = {
        "openai-codex": ["/explicit/codex", "login"],
        "claude-code": [str(tmp_path / "claude"), "auth", "login"],
        "openai": ["/trusted/node", str(worker.with_name("auth.mjs")), "openai"],
    }
    assert calls == [expected[provider]]
    assert readiness == ([True] if provider == "claude-code" else [])


@pytest.fixture
def codex_login(monkeypatch, tmp_path):
    """No Codex anywhere unless a test puts one there; the helper installer and the login are recorded, not run."""
    state = SimpleNamespace(bin=tmp_path / "bin", calls=[], installs=[], codex_home=str(tmp_path / "usual-codex-home"),
                            helper=str(tmp_path / "runtime" / "native-codex" / "fixture" / "bin" / "codex"))
    state.bin.mkdir()
    monkeypatch.setenv("PATH", str(state.bin))
    monkeypatch.setenv("CODEX_HOME", state.codex_home)  # the person's own Codex home
    monkeypatch.setenv("BELLO_RUNTIME_DIR", str(tmp_path / "runtime"))
    for name in ("BELLO_CODEX_BINARY", "BELLO_CODEX_SELECTION_MANIFEST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(native_codex_install, "_platform_key", lambda: ("Darwin", "arm64"))

    def install_pinned_helpers():
        state.installs.append(True)
        return [state.helper]

    def run(command, **kwargs):
        state.calls.append((command, kwargs, dict(os.environ)))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(native_codex_install, "install_pinned_helpers", install_pinned_helpers)
    monkeypatch.setattr("subprocess.run", run)
    return state


def put_codex_on_path(directory):
    codex = directory / ("codex.exe" if sys.platform == "win32" else "codex")
    codex.write_text("#!/bin/sh\n")
    codex.chmod(0o755)
    return codex


def test_codex_login_uses_the_codex_on_path(codex_login):
    codex = put_codex_on_path(codex_login.bin)
    result = CliRunner().invoke(cli, ["runtime", "login", "openai-codex"])
    assert result.exit_code == 0, result.output
    assert [command for command, _kwargs, _env in codex_login.calls] == [[str(codex), "login"]]
    assert codex_login.installs == []


def test_codex_login_without_a_codex_cli_prepares_bellos_pinned_helper(codex_login):
    from supervisor.runtime.native_codex_archives import megabytes, pinned_helper_download
    result = CliRunner().invoke(cli, ["runtime", "login", "openai-codex"])
    assert result.exit_code == 0, result.output
    size, kind = pinned_helper_download()
    assert result.output == (f"Preparing Bello's pinned Codex helper (downloaded once if needed, ~{megabytes(size)} "
                             f"as {kind})... ready.\n")
    assert codex_login.installs == [True]
    [(command, kwargs, environment)] = codex_login.calls
    assert command == [codex_login.helper, "login"]
    # The person's own environment: the sign-in lands in their usual Codex home, not an isolated one.
    assert "env" not in kwargs and environment["CODEX_HOME"] == codex_login.codex_home


def test_codex_login_without_a_helper_or_a_codex_cli_says_to_install_the_codex_cli(codex_login, monkeypatch):
    monkeypatch.setattr(native_codex_install, "_platform_key", lambda: ("Linux", "riscv64"))
    result = CliRunner().invoke(cli, ["runtime", "login", "openai-codex"])
    assert result.exit_code == 1
    assert result.output == ("Error: No Codex CLI was found and Bello pins no Codex helper for this platform: "
                             "install the Codex CLI, then sign in with: bello runtime login openai-codex\n")
    assert codex_login.calls == [] and codex_login.installs == []


def test_codex_login_override_binary_wins(codex_login, monkeypatch):
    put_codex_on_path(codex_login.bin)
    monkeypatch.setenv("BELLO_CODEX_BINARY", "/opt/codex-build/codex")
    result = CliRunner().invoke(cli, ["runtime", "login", "openai-codex"])
    assert result.exit_code == 0, result.output
    assert [command for command, _kwargs, _env in codex_login.calls] == [["/opt/codex-build/codex", "login"]]
    assert codex_login.installs == []
