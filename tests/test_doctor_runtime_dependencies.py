from __future__ import annotations

import asyncio
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from supervisor import doctor
from supervisor.appserver import AppServerError
from supervisor.runtime import (claude_cli, distiller, distiller_download, install, native_codex_install, sandbox,
                                subscriptions, windows_sandbox)
from supervisor.runtime.claude import ClaudeBackend


@pytest.fixture(autouse=True)
def isolated_dependencies(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """Exercise doctor at the shared readiness boundary, without executing tools.

    Pairing, cache verification and legacy bundle fallback have dedicated
    resolver tests. Doctor consumes their OfficialCli result or typed failure;
    it must never ask that boundary to prepare/download an executable.
    """
    monkeypatch.setattr(install, "node_executable", lambda: "/trusted/node")
    monkeypatch.setattr(install, "worker_command", lambda: ["/trusted/node", "worker.mjs"])
    monkeypatch.setattr(doctor.platform, "system", lambda: "Linux")
    monkeypatch.setattr(sandbox, "_linux_launcher", lambda: Path("/usr/bin/bwrap"))
    monkeypatch.setattr(doctor.platform, "freedesktop_os_release", lambda: {"ID": "ubuntu"})
    # Bello's private runtime folder and the log distiller's cache stay inside the test.
    monkeypatch.setenv("BELLO_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.delenv("BELLO_CODEX_BINARY", raising=False)

    def packages_missing() -> None:
        raise RuntimeError("Log distiller dependencies are missing: torch")

    monkeypatch.setattr(distiller, "require_dependencies", packages_missing)
    monkeypatch.setattr(distiller_download, "default_bundle_path", lambda: tmp_path / "hub" / "snapshot")
    monkeypatch.setattr(distiller_download, "ensure_default_bundle",
                        lambda: pytest.fail("doctor must never download the log-distiller model"))

    readiness = SimpleNamespace(
        cli=claude_cli.OfficialCli(tmp_path / "verified-managed" / "claude", "managed-download", "2.1.347"),
        error=None,
    )

    def official_cli(*, prepare=False):
        assert prepare is False, "doctor must never prepare or download a CLI"
        if readiness.error is not None:
            raise readiness.error
        return readiness.cli

    monkeypatch.setattr(ClaudeBackend, "_official_cli", staticmethod(official_cli))

    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Dependency diagnostics must not start subprocesses or query models")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", forbidden)
    monkeypatch.setattr(asyncio, "create_subprocess_shell", forbidden)
    return readiness


def sandbox_result() -> doctor.DoctorResult:
    return next(result for result in doctor._runtime_dependency_results() if "OS sandbox" in result.message)


def claude_result() -> doctor.DoctorResult:
    return next(result for result in doctor._runtime_dependency_results() if "Claude Code" in result.message)


def test_trusted_linux_bubblewrap_does_not_require_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    result = sandbox_result()
    assert result.level == "ok"
    assert str(Path("/usr/bin/bwrap")) in result.message
    assert "preflight" in result.detail


def test_untrusted_path_bubblewrap_does_not_count_as_available(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "_doctor_executable", lambda _name: "/untrusted/bin/bwrap")

    def unavailable() -> Path:
        raise sandbox.SandboxUnavailableError("No trusted system bubblewrap installation")

    monkeypatch.setattr(sandbox, "_linux_launcher", unavailable)
    result = sandbox_result()
    assert result.level == "fail"
    assert "No trusted system bubblewrap" in result.detail
    assert "sudo apt install bubblewrap" in result.detail
    assert "does not install system packages automatically" in result.detail
    assert "will not silently run outside" in result.detail


@pytest.mark.parametrize(
    ("release", "command"),
    [
        ({"ID": "ubuntu"}, "sudo apt install bubblewrap"),
        ({"ID": "debian"}, "sudo apt install bubblewrap"),
        ({"ID": "fedora"}, "sudo dnf install bubblewrap"),
        ({"ID": "rhel"}, "sudo dnf install bubblewrap"),
        ({"ID": "arch"}, "sudo pacman -S bubblewrap"),
        ({"ID": "opensuse"}, "sudo zypper install bubblewrap"),
        ({"ID": "alpine"}, "sudo apk add bubblewrap"),
        ({"ID": "linuxmint", "ID_LIKE": "ubuntu debian"}, "sudo apt install bubblewrap"),
        ({"ID": "opensuse-tumbleweed", "ID_LIKE": "opensuse suse"}, "sudo zypper install bubblewrap"),
        ({"ID": "fedora", "ID_LIKE": "debian"}, "sudo dnf install bubblewrap"),
    ],
)
def test_bubblewrap_hint_uses_distribution_family(
    monkeypatch: pytest.MonkeyPatch, release: dict[str, str], command: str
) -> None:
    monkeypatch.setattr(doctor.platform, "freedesktop_os_release", lambda: release)
    hint = doctor._bubblewrap_install_hint()
    assert command in hint
    assert "suggestion only" in hint


@pytest.mark.parametrize("release", [{}, {"ID": "unknown", "ID_LIKE": "unknown-family"}])
def test_bubblewrap_hint_for_unknown_distribution(
    monkeypatch: pytest.MonkeyPatch, release: dict[str, str]
) -> None:
    monkeypatch.setattr(doctor.platform, "freedesktop_os_release", lambda: release)
    hint = doctor._bubblewrap_install_hint()
    assert "distribution's package manager" in hint
    assert "sudo" not in hint


def test_bubblewrap_hint_when_os_release_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable() -> dict[str, str]:
        raise OSError("os-release unavailable")

    monkeypatch.setattr(doctor.platform, "freedesktop_os_release", unavailable)
    assert "distribution's package manager" in doctor._bubblewrap_install_hint()


def prepare_windows_package(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(doctor.platform, "system", lambda: "Windows")
    module = tmp_path / "runtime" / "windows_sandbox.py"
    helper = module.parent / "bin" / "bello-windows-sandbox.exe"
    helper.parent.mkdir(parents=True)
    monkeypatch.setattr(windows_sandbox, "__file__", str(module))
    return helper


def test_packaged_windows_helper_is_detected_without_execution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    helper = prepare_windows_package(monkeypatch, tmp_path)
    helper.write_text("not an executable; detection must not launch it")
    # Installation detection does not reject an otherwise valid helper merely
    # because doctor was invoked from the source tree containing the package.
    monkeypatch.chdir(tmp_path)
    result = sandbox_result()
    assert result.level == "ok"
    assert str(helper.resolve()) in result.message
    assert "requested workspace permissions" in result.detail


def test_missing_windows_helper_fails_with_packaged_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    helper = prepare_windows_package(monkeypatch, tmp_path)
    result = sandbox_result()
    assert result.level == "fail"
    assert str(helper) in result.detail
    assert "bubblewrap" not in result.detail


def test_windows_helper_directory_is_rejected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    helper = prepare_windows_package(monkeypatch, tmp_path)
    helper.mkdir()
    result = sandbox_result()
    assert result.level == "fail"
    assert "non-reparse regular file" in result.detail


def test_windows_helper_symlink_is_rejected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    helper = prepare_windows_package(monkeypatch, tmp_path)
    target = tmp_path / "target.exe"
    target.write_text("fixture")
    try:
        helper.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"This account cannot create symlinks: {exc}")
    result = sandbox_result()
    assert result.level == "fail"
    assert "non-reparse regular file" in result.detail


@pytest.mark.parametrize("source", ["managed-download", "sdk-bundle"])
def test_official_claude_is_detected_without_path(monkeypatch: pytest.MonkeyPatch, isolated_dependencies, source) -> None:
    monkeypatch.setenv("PATH", "")
    if source == "sdk-bundle":
        # Retain presentation coverage for legacy releases without an override.
        isolated_dependencies.cli = claude_cli.OfficialCli(
            Path("sdk/_bundled/claude"), "sdk-bundle", "2.1.284")
    result = claude_result()
    assert result.level == "ok"
    if source == "sdk-bundle":
        assert "SDK bundle" in result.message
        assert "_bundled" in result.message
    else:
        assert "CLI 2.1.347" in result.message
        assert "Bello-verified download" in result.message
        assert str(isolated_dependencies.cli.path) in result.message
    # Whether Claude Code is signed in is its own line, from the official CLI's answer.
    assert "runtime login" not in result.detail


def test_missing_sdk_is_fetched_automatically_on_first_use(monkeypatch: pytest.MonkeyPatch, isolated_dependencies) -> None:
    from supervisor.runtime import dependency_install
    monkeypatch.setattr(doctor, "_doctor_executable", lambda _name: "/standalone/claude")
    monkeypatch.setattr(dependency_install, "install_refusal", lambda _extra: None)
    monkeypatch.setattr(dependency_install, "claude_sdk_plan",
                        lambda: "claude-agent-sdk 0.2.193 (source package 0.4 MB plus about 6 MB of dependencies)")
    isolated_dependencies.error = claude_cli.ClaudeCliError(
        "Claude Code support requires the pinned claude-agent-sdk package", kind="missing-sdk")
    result = claude_result()
    assert result.level == "ok"
    assert result.message == ("Claude Code support (claude-agent-sdk 0.2.193 (source package 0.4 MB plus about 6 MB "
                              "of dependencies)) will be fetched automatically on first use")
    assert "runtime login" not in result.message


def test_missing_sdk_this_python_cannot_install_names_the_command(monkeypatch: pytest.MonkeyPatch,
                                                                  isolated_dependencies) -> None:
    from supervisor.runtime import dependency_install
    monkeypatch.setattr(dependency_install, "install_refusal",
                        lambda _extra: "claude-agent-sdk 0.2.193 for Claude Code is not installed, and Bello cannot "
                                       "install it itself: its environment has neither pip nor uv. Run: "
                                       "uv tool install 'bello[claude]' --force")
    isolated_dependencies.error = claude_cli.ClaudeCliError(
        "Claude Code support requires the pinned claude-agent-sdk package", kind="missing-sdk")
    result = claude_result()
    assert result.level == "warn"
    assert "Run: uv tool install 'bello[claude]' --force" in result.detail
    assert "Not required for Pi/API providers" in result.detail


@pytest.mark.parametrize("platform_key", [("Darwin", "arm64"), ("Linux", "x86_64"), ("Windows", "x86_64")])
def test_unprepared_official_cli_is_fetched_automatically_on_first_use(
        monkeypatch: pytest.MonkeyPatch, isolated_dependencies, platform_key) -> None:
    monkeypatch.setattr(native_codex_install, "_platform_key", lambda: platform_key)
    release = claude_cli.MANAGED_RELEASES[platform_key]
    isolated_dependencies.error = claude_cli._not_prepared(release)
    # The size and the source are those of the first download a run tries: the zstd copy where this
    # Python decodes zstd, else the npm package.
    for decoder, archive, source in ((object(), release.zstd, "Anthropic's zstd copy"),
                                     (None, release.npm, "Anthropic's npm package")):
        monkeypatch.setattr(claude_cli, "_zstd", lambda decoder=decoder: decoder)
        result = claude_result()
        assert result.level == "ok"
        assert result.message == (f"Official Claude Code CLI 2.1.347 will be fetched automatically on first use "
                                  f"(about {archive.size // 1_000_000} MB, {source})")
        assert f"{release.size // 1_000_000} MB" not in result.message
        assert "bello runtime install" not in result.detail and "runtime login" not in result.detail


@pytest.mark.parametrize("kind", ["missing-bundle", "sdk-mismatch", "invalid-cache"])
def test_incomplete_official_cli_is_optional_warning(isolated_dependencies, kind) -> None:
    message = {
        "missing-bundle": "the official CLI bundled with claude-agent-sdk is missing",
        "sdk-mismatch": "installed SDK does not match the pinned SDK/CLI pair",
        "invalid-cache": "cached Claude Code CLI checksum does not match the pinned official build",
    }[kind]
    isolated_dependencies.error = claude_cli.ClaudeCliError(message, kind=kind)
    result = claude_result()
    assert result.level == "warn"
    assert message in result.detail
    assert "standalone claude on PATH does not replace" in result.detail
    assert "Not required for Pi/API providers" in result.detail


def test_unreadable_official_cli_is_optional_warning(isolated_dependencies) -> None:
    isolated_dependencies.error = PermissionError("official CLI inaccessible")
    result = claude_result()
    assert result.level == "warn"
    assert "official CLI inaccessible" in result.detail
    assert "Not required for Pi/API providers" in result.detail


@pytest.mark.parametrize("dependency", ["node_executable", "worker_command"])
def test_pi_failure_does_not_hide_sandbox_and_claude_results(
    monkeypatch: pytest.MonkeyPatch, dependency: str
) -> None:
    def unavailable() -> None:
        raise AppServerError("Pi dependency missing")

    monkeypatch.setattr(install, dependency, unavailable)
    results = doctor._runtime_dependency_results()
    assert any(result.level == "warn" and "Pi runtime" in result.message for result in results)
    assert any(result.level == "ok" and "OS sandbox" in result.message for result in results)
    assert any(result.level == "ok" and "Claude Code CLI 2.1.347" in result.message
               and "Bello-verified download" in result.message for result in results)


def test_unsupported_platform_fails_without_linux_install_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor.platform, "system", lambda: "UnknownOS")
    result = sandbox_result()
    assert result.level == "fail"
    assert "Unsupported sandbox platform: UnknownOS" in result.detail
    assert "bubblewrap" not in result.detail


def test_macos_uses_trusted_sandbox_exec(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor.platform, "system", lambda: "Darwin")
    observed: list[tuple[Path, str]] = []

    def trusted(path: Path, label: str) -> Path:
        observed.append((path, label))
        return path

    monkeypatch.setattr(sandbox, "_trusted_launcher", trusted)
    result = sandbox_result()
    assert result.level == "ok"
    assert observed == [(Path("/usr/bin/sandbox-exec"), "macOS sandbox-exec")]


def codex_result() -> doctor.DoctorResult:
    return next(result for result in doctor._runtime_dependency_results() if "Codex executable" in result.message)


def test_installed_pinned_codex_helper_is_the_codex_executable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    helper = tmp_path / "runtime" / "native-codex" / "fixture" / "bin" / "codex"
    monkeypatch.setattr(subscriptions, "installed_codex_helper", lambda: helper)
    monkeypatch.setattr(doctor, "_doctor_executable", lambda _name: None)
    assert codex_result() == doctor.DoctorResult("ok", f"Codex executable (Bello's pinned helper): {helper}")


@pytest.mark.parametrize("on_path", [None, "/usr/local/bin/codex"])
def test_pinned_codex_helper_is_fetched_on_first_use_without_a_warning(
        monkeypatch: pytest.MonkeyPatch, on_path: str | None) -> None:
    from supervisor.runtime import native_codex_archives
    monkeypatch.setattr(native_codex_install, "_platform_key", lambda: ("Darwin", "arm64"))
    monkeypatch.setattr(doctor, "_doctor_executable", lambda _name: on_path)
    result = codex_result()
    assert result == doctor.DoctorResult(
        "ok", "Codex executable: Bello's pinned helper will be fetched automatically on first use "
        "(about 90 MB, .tar.xz)", f"Also found on PATH: {on_path}" if on_path else None)
    # Where this Python has no lzma module the installer takes the same files as .tar.gz.
    monkeypatch.setattr(native_codex_archives, "_lzma_available", lambda: False)
    assert codex_result().message.endswith("(about 169 MB, .tar.gz)")


def test_codex_on_path_is_used_where_no_helper_is_pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_codex_install, "_platform_key", lambda: ("Linux", "riscv64"))
    monkeypatch.setattr(doctor, "_doctor_executable", lambda name: f"/usr/local/bin/{name}")
    assert codex_result() == doctor.DoctorResult("ok", "Codex executable (on PATH): /usr/local/bin/codex")


def test_codex_warning_only_when_nothing_can_run_and_it_names_no_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_codex_install, "_platform_key", lambda: ("Linux", "riscv64"))
    monkeypatch.setattr(doctor, "_doctor_executable", lambda _name: None)
    result = codex_result()
    assert (result.level, result.message) == ("warn", "Codex executable not found")
    assert "Bello pins no Codex helper for this platform" in result.detail and "login" not in result.detail


def test_codex_override_binary_is_reported_first(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_codex_install, "_platform_key", lambda: ("Darwin", "arm64"))
    monkeypatch.setattr(subscriptions, "installed_codex_helper", lambda: Path("/runtime/helper/codex"))
    monkeypatch.setenv("BELLO_CODEX_BINARY", "/opt/codex-build/codex")
    monkeypatch.setattr(doctor, "_doctor_executable", lambda name: name if name.startswith("/opt/") else None)
    assert codex_result() == doctor.DoctorResult("ok", "Codex executable (BELLO_CODEX_BINARY): /opt/codex-build/codex")

    monkeypatch.setattr(doctor, "_doctor_executable", lambda _name: None)
    result = codex_result()
    assert result.level == "warn" and "BELLO_CODEX_BINARY" in result.message and "login" not in result.detail


def distiller_result() -> doctor.DoctorResult:
    return next(result for result in doctor._runtime_dependency_results() if "Log distiller" in result.message)


def test_distiller_without_its_packages_is_a_neutral_note_that_the_first_use_installs_them(monkeypatch) -> None:
    from supervisor.runtime import dependency_install
    monkeypatch.setattr(dependency_install, "install_refusal", lambda _extra: None)
    monkeypatch.setattr(dependency_install, "distiller_plan", lambda: "torch and 3 more packages (about 182 MB)")
    result = distiller_result()
    assert result.level == "info"
    assert result.message == ("Log distiller (optional, off unless turned on): its Python packages "
                              "(torch and 3 more packages (about 182 MB)) will be fetched automatically on first use")
    # Bello installs them itself: no manual install command, and no doubled full stop.
    assert result.detail == ("The first run with the distiller on installs them into Bello's environment, then "
                             "fetches its model (599 MB).")


def test_distiller_packages_this_python_cannot_install_name_the_command(monkeypatch) -> None:
    from supervisor.runtime import dependency_install
    monkeypatch.setattr(dependency_install, "install_refusal",
                        lambda _extra: "torch for the log distiller is not installed, and Bello cannot install it "
                                       "itself: this Python is not a pipx or virtual environment. Run: "
                                       "python -m pip install 'bello[log-distiller]'")
    result = distiller_result()
    assert result.message == "Log distiller (optional, off unless turned on): its Python packages are not installed"
    assert "Run: python -m pip install 'bello[log-distiller]'" in result.detail


def test_distiller_model_is_fetched_automatically_on_first_use(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(distiller, "require_dependencies", lambda: None)
    result = distiller_result()
    assert result == doctor.DoctorResult(
        "ok", "Log distiller (optional, off unless turned on): its model will be fetched automatically on first use "
        "(599 MB)")

    snapshot = tmp_path / "hub" / "snapshot"
    snapshot.mkdir(parents=True)
    for name in distiller_download.MODEL_FILES:
        (snapshot / name).write_text("fixture")
    assert distiller_result() == doctor.DoctorResult(
        "ok", f"Log distiller (optional, off unless turned on): model downloaded: {snapshot}")
