from __future__ import annotations

import subprocess
import time
from types import SimpleNamespace

import pytest

from supervisor import update_check
from supervisor import doctor
from supervisor.doctor import DoctorResult, format_result
from supervisor.runtime import subscriptions
from supervisor.runtime.subscriptions import SubscriptionStatus


@pytest.fixture(autouse=True)
def _doctor_update_check_enabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(update_check.SKIP_UPDATE_CHECK_ENV, raising=False)


@pytest.fixture(autouse=True)
def _isolated_runtime_dependencies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "_runtime_dependency_results", lambda: [
        DoctorResult("ok", "Pinned Pi runtime installed"),
    ])
    # No real coding agent is found, so none is offered the plugin (test_plugin_install.py covers that step).
    monkeypatch.setattr(doctor, "_agent_executable", lambda _name: None)
    # No real CLI is asked for its sign-in; tests that look at the sign-in lines choose their own answers.
    detector_answers(SubscriptionStatus("openai-codex", "signed-in"), SubscriptionStatus("claude-code", "signed-in"),
                     monkeypatch=monkeypatch)


def detector_answers(*statuses: SubscriptionStatus, monkeypatch: pytest.MonkeyPatch, delay: float = 0.0) -> None:
    """The detector's answers: Codex and Claude Code from detect(), the rest from acp_statuses()."""
    core = {status.provider: status for status in statuses if status.provider in {"openai-codex", "claude-code"}}
    harnesses = [status for status in statuses if status.provider not in core]

    def detect(**_kwargs):
        time.sleep(delay)
        return dict(core)

    def acp_statuses(**_kwargs):
        time.sleep(delay)
        return list(harnesses)

    monkeypatch.setattr(subscriptions, "detect", detect)
    monkeypatch.setattr(subscriptions, "acp_statuses", acp_statuses)


ACP_NOT_INSTALLED = (
    SubscriptionStatus("acp-claude", "not-installed",
                       detail="install it with: npm install -g @agentclientprotocol/claude-agent-acp"),
    SubscriptionStatus("acp-opencode", "not-installed", detail="install it with: npm install -g opencode-ai"),
    SubscriptionStatus("acp-antigravity", "not-installed",
                       detail="install it with: curl -fsSL https://antigravity.google/cli/install.sh | bash"),
)


def sign_in_lines(monkeypatch: pytest.MonkeyPatch, *statuses: SubscriptionStatus) -> list[DoctorResult]:
    detector_answers(*statuses, monkeypatch=monkeypatch)
    return doctor._subscription_results()


def printed(results: list[DoctorResult]) -> str:
    return "\n".join(format_result(result) + (f"\n  {result.detail}" if result.detail else "") for result in results)


def test_doctor_result_format_is_readable() -> None:
    assert format_result(DoctorResult("ok", "Python 3.11.8")) == "[OK] Python 3.11.8"
    assert format_result(DoctorResult("warn", "Update available: 0.1.1")) == "[WARN] Update available: 0.1.1"
    assert format_result(DoctorResult("fail", "Codex not found on PATH")) == "[FAIL] Codex not found on PATH"
    assert format_result(DoctorResult("info", "OpenCode (ACP): not installed")) == "[--] OpenCode (ACP): not installed"


def test_doctor_collects_required_checks_with_update_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    info = update_check.InstallInfo(
        package_name="bello",
        version="0.1.0",
        install_mode="pipx",
    )
    monkeypatch.setattr(doctor, "_doctor_executable", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        doctor,
        "_probe_result",
        lambda args, ok_message, fail_message, timeout=10.0: DoctorResult("ok", ok_message, "ok"),
    )
    monkeypatch.setattr(
        doctor,
        "_schema_generation_result",
        lambda *_args: DoctorResult("ok", "app-server schema generation OK"),
    )
    monkeypatch.setattr(update_check, "read_install_info", lambda: info)
    monkeypatch.setattr(
        update_check,
        "check_for_update",
        lambda install_info: update_check.UpdateStatus(
            update_check.UpdateState.OUTDATED,
            install_info,
            latest_version="0.1.1",
        ),
    )

    messages = [result.message for result in doctor.collect_doctor_results()]

    assert any(message.startswith("Python ") for message in messages)
    assert "Git found: /usr/bin/git" in messages
    assert "Pinned Pi runtime installed" in messages
    assert not any("app-server" in message for message in messages)
    assert "Bello package: bello 0.1.0" in messages
    assert "Bello executable: /usr/bin/bello" in messages
    assert "Bello install mode: pipx" in messages
    assert "Update available: 0.1.1" in messages


def test_probe_result_fails_on_nonzero_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        doctor.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 2, "", "nope"),
    )

    result = doctor._probe_result(["codex", "--version"], "ok", "codex failed")

    assert result.level == "fail"
    assert result.message == "codex failed"
    assert result.detail == "nope"


def test_doctor_reports_runtime_failure_without_requiring_codex(monkeypatch: pytest.MonkeyPatch) -> None:
    info = update_check.InstallInfo(
        package_name="bello",
        version="0.1.0",
        install_mode="system",
        metadata_available=False,
        warning="package metadata missing",
    )
    monkeypatch.setattr(doctor, "_doctor_executable", lambda name: None)
    monkeypatch.setattr(doctor, "_runtime_dependency_results", lambda: [
        DoctorResult("fail", "Pi runtime dependency check failed", "Run bello runtime install"),
    ])
    monkeypatch.setattr(update_check, "read_install_info", lambda: info)
    monkeypatch.setattr(
        update_check,
        "check_for_update",
        lambda install_info: update_check.UpdateStatus(
            update_check.UpdateState.UNKNOWN,
            install_info,
            warning="package 'bello' was not found on PyPI",
        ),
    )

    results = doctor.collect_doctor_results()
    by_message = {result.message: result for result in results}

    assert by_message["Pi runtime dependency check failed"].level == "fail"
    assert not any("Codex" in result.message and result.level == "fail" for result in results)
    assert by_message["Bello package metadata could not be read"].level == "fail"


def test_doctor_returns_zero_when_update_check_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    info = update_check.InstallInfo(
        package_name="bello",
        version="0.1.0",
        install_mode="pipx",
    )
    monkeypatch.setattr(doctor, "_doctor_executable", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        doctor,
        "_probe_result",
        lambda args, ok_message, fail_message, timeout=10.0: DoctorResult("ok", ok_message, "ok"),
    )
    monkeypatch.setattr(
        doctor,
        "_schema_generation_result",
        lambda *_args: DoctorResult("ok", "app-server schema generation OK"),
    )
    monkeypatch.setattr(update_check, "read_install_info", lambda: info)
    monkeypatch.setattr(
        update_check,
        "check_for_update",
        lambda install_info: update_check.UpdateStatus(
            update_check.UpdateState.UNKNOWN,
            install_info,
            warning="could not reach PyPI",
        ),
    )

    assert doctor.run_doctor() == 0
    output = capsys.readouterr().out
    assert "[WARN] Could not check for Bello updates" in output
    assert "could not reach PyPI" in output


def test_windows_platform_check_reports_native_shell_and_build(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor.platform, "system", lambda: "Windows")
    monkeypatch.setattr(doctor.platform, "release", lambda: "11")
    monkeypatch.setattr(doctor.platform, "version", lambda: "10.0.26100")
    monkeypatch.setattr(doctor.platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(
        doctor.sys,
        "getwindowsversion",
        lambda: SimpleNamespace(build=26100, product_type=1),
        raising=False,
    )
    monkeypatch.setattr(
        doctor,
        "_doctor_executable",
        lambda name: r"C:\Windows\System32\cmd.exe" if name == "cmd" else None,
    )

    results = doctor._platform_results()

    assert results[0] == DoctorResult("ok", "Native Windows detected: 11", "build 10.0.26100")
    assert results[1] == DoctorResult("ok", "Windows architecture: AMD64 (64-bit Python)")
    assert results[2] == DoctorResult("ok", r"Windows shell found: C:\Windows\System32\cmd.exe")


def test_windows_10_is_reported_as_unsupported_with_upgrade_guidance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(doctor.platform, "system", lambda: "Windows")
    monkeypatch.setattr(doctor.platform, "release", lambda: "10")
    monkeypatch.setattr(doctor.platform, "version", lambda: "10.0.19045")
    monkeypatch.setattr(doctor.platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(
        doctor.sys,
        "getwindowsversion",
        lambda: SimpleNamespace(build=19045, product_type=1),
        raising=False,
    )
    monkeypatch.setattr(doctor, "_doctor_executable", lambda _name: r"C:\Windows\System32\cmd.exe")

    result = doctor._platform_results()[0]

    assert result.level == "fail"
    assert result.message == "Unsupported native Windows version: 10"
    assert "Windows 11 or Windows Server 2022/2025" in (result.detail or "")
    assert "build 19045" in (result.detail or "")


def test_non_x64_windows_architecture_is_reported_as_unsupported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(doctor.platform, "machine", lambda: "ARM64")

    result = doctor._windows_architecture_result()

    assert result.level == "fail"
    assert "ARM64" in result.message
    assert "Windows on ARM" in (result.detail or "")


def test_32_bit_windows_python_is_reported_as_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor.platform, "machine", lambda: "x86")
    monkeypatch.setattr(doctor.struct, "calcsize", lambda _format: 4)

    result = doctor._windows_architecture_result()

    assert result.level == "fail"
    assert "32-bit Python" in result.message
    assert "64-bit Python" in (result.detail or "")


def test_windows_missing_prerequisites_have_actionable_install_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "_is_windows", lambda: True)
    monkeypatch.setattr(doctor, "_doctor_executable", lambda name: None)

    shell = doctor._windows_shell_result()

    assert shell.level == "fail"
    assert "PowerShell 7" in (shell.detail or "")
    assert "Git for Windows" in doctor._missing_git_detail()
    assert "codex.exe or codex.cmd is on PATH" in doctor._missing_codex_detail()
    assert "login" not in doctor._missing_codex_detail()


def test_doctor_skip_update_env_avoids_network_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    info = update_check.InstallInfo(package_name="bello", version="0.1.0", install_mode="pipx")
    monkeypatch.setenv(update_check.SKIP_UPDATE_CHECK_ENV, "1")
    monkeypatch.setattr(doctor, "_doctor_executable", lambda name: f"/tools/{name}")
    monkeypatch.setattr(
        doctor,
        "_probe_result",
        lambda args, ok_message, fail_message, timeout=10.0: DoctorResult("ok", ok_message),
    )
    monkeypatch.setattr(doctor, "_schema_generation_result", lambda *_args: DoctorResult("ok", "schema OK"))
    monkeypatch.setattr(update_check, "read_install_info", lambda: info)

    def unexpected_update_check(_info):
        raise AssertionError("doctor must not contact PyPI when update checks are disabled")

    monkeypatch.setattr(update_check, "check_for_update", unexpected_update_check)

    results = doctor.collect_doctor_results()

    skipped = next(result for result in results if result.message == "Bello update check skipped")
    assert skipped.level == "ok"
    assert skipped.detail == "BELLO_SKIP_UPDATE_CHECK=1"


def test_doctor_does_not_start_the_removed_codex_executor(monkeypatch: pytest.MonkeyPatch) -> None:
    info = update_check.InstallInfo(package_name="bello", version="0.1.0", install_mode="pipx")
    captured: list[list[str]] = []
    schema_executables: list[str] = []
    codex = r"C:\Users\me\AppData\Roaming\npm\codex.cmd"

    def which(name: str):
        return codex if name == "codex" else f"/tools/{name}"

    def probe(args, ok_message, fail_message, timeout=10.0):
        captured.append(args)
        return DoctorResult("ok", ok_message)

    monkeypatch.setattr(doctor, "_doctor_executable", which)
    monkeypatch.setattr(doctor, "_probe_result", probe)
    monkeypatch.setattr(
        doctor,
        "_schema_generation_result",
        lambda executable: schema_executables.append(executable) or DoctorResult("ok", "schema OK"),
    )
    monkeypatch.setattr(update_check, "read_install_info", lambda: info)
    monkeypatch.setattr(
        update_check,
        "check_for_update",
        lambda install_info: update_check.UpdateStatus(update_check.UpdateState.CURRENT, install_info),
    )

    doctor.collect_doctor_results()

    assert captured == []
    assert schema_executables == []


# --- one line per subscription --------------------------------------------------------------


def test_both_signed_in_are_ok_and_unused_harnesses_are_neutral(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = sign_in_lines(monkeypatch, SubscriptionStatus("openai-codex", "signed-in", plan="plus"),
                          SubscriptionStatus("claude-code", "signed-in", plan="max"), *ACP_NOT_INSTALLED)

    assert lines == [
        DoctorResult("ok", "Codex: signed in (plus)"),
        DoctorResult("ok", "Claude Code: signed in (max)"),
        DoctorResult("info", "Claude Agent (ACP): not installed, install it with: "
                             "npm install -g @agentclientprotocol/claude-agent-acp"),
        DoctorResult("info", "OpenCode (ACP): not installed, install it with: npm install -g opencode-ai"),
        DoctorResult("info", "Antigravity (ACP): not installed, install it with: "
                             "curl -fsSL https://antigravity.google/cli/install.sh | bash"),
    ]
    assert "runtime login" not in printed(lines)


def test_claude_code_alone_is_enough_and_a_missing_codex_is_fetched_on_first_use(
        monkeypatch: pytest.MonkeyPatch) -> None:
    lines = sign_in_lines(monkeypatch, SubscriptionStatus("openai-codex", "not-installed", fetched_on_first_use=True),
                          SubscriptionStatus("claude-code", "signed-in"), *ACP_NOT_INSTALLED)

    assert lines[:2] == [
        DoctorResult("info", "Codex: not installed, Bello fetches its pinned Codex helper automatically on first use; "
                             "sign in with: bello runtime login openai-codex"),
        DoctorResult("ok", "Claude Code: signed in"),
    ]
    assert not any(line.level in {"warn", "fail"} for line in lines)


def test_codex_alone_is_enough_and_claude_code_shows_its_sign_in_command(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = sign_in_lines(monkeypatch, SubscriptionStatus("openai-codex", "signed-in", plan="pro"),
                          SubscriptionStatus("claude-code", "not-signed-in", detail="not signed in"))

    assert lines == [
        DoctorResult("ok", "Codex: signed in (pro)"),
        DoctorResult("info", "Claude Code: not signed in, sign in with: bello runtime login claude-code"),
    ]


def test_neither_signed_in_warns_once_that_either_one_is_enough(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = sign_in_lines(monkeypatch, SubscriptionStatus("openai-codex", "not-signed-in", detail="not signed in"),
                          SubscriptionStatus("claude-code", "not-installed", fetched_on_first_use=True),
                          *ACP_NOT_INSTALLED)

    assert lines[:2] == [
        DoctorResult("warn", "Codex: not signed in, sign in with: bello runtime login openai-codex"),
        DoctorResult("warn", "Claude Code: not installed, Bello fetches its official CLI automatically on first use; "
                     "sign in with: bello runtime login claude-code",
                     "Bello needs Codex or Claude Code signed in to start a task; either one is enough."),
    ]
    assert {line.level for line in lines[2:]} == {"info"}  # the ACP harnesses stay optional


def test_an_unknown_status_warns_without_a_sign_in_command(monkeypatch: pytest.MonkeyPatch) -> None:
    timed_out = SubscriptionStatus("openai-codex", "unknown", detail="the status check timed out")
    lines = sign_in_lines(monkeypatch, timed_out,
                          SubscriptionStatus("claude-code", "signed-in", plan="max"),
                          SubscriptionStatus("acp-opencode", "unknown",
                                             detail="the sign-in status could not be read (TimeoutExpired)"))

    assert lines == [
        DoctorResult("warn", "Codex: sign-in status unknown (the status check timed out)"),
        DoctorResult("ok", "Claude Code: signed in (max)"),
        DoctorResult("warn", "OpenCode (ACP): sign-in status unknown "
                             "(the sign-in status could not be read (TimeoutExpired))"),
    ]
    assert "sign in with" not in printed(lines)


def test_both_unknown_is_not_reported_as_signed_out(monkeypatch: pytest.MonkeyPatch) -> None:
    timed_out = SubscriptionStatus("openai-codex", "unknown", detail="the status check timed out")
    lines = sign_in_lines(monkeypatch, timed_out,
                          SubscriptionStatus("claude-code", "unknown", detail="the status check failed (OSError)"))

    assert [line.level for line in lines] == ["warn", "warn"]
    assert "sign in" not in printed(lines) and "Bello needs" not in printed(lines)


def test_not_installed_lines_say_how_each_one_gets_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = sign_in_lines(monkeypatch, SubscriptionStatus("openai-codex", "not-installed"),
                          SubscriptionStatus("claude-code", "signed-in"),
                          SubscriptionStatus("acp-opencode", "not-installed",
                                             detail="install it with: npm install -g opencode-ai"))

    assert [line.message for line in lines] == [
        "Codex: not installed, install the Codex CLI",
        "Claude Code: signed in",
        "OpenCode (ACP): not installed, install it with: npm install -g opencode-ai",
    ]


def test_acp_lines_follow_each_harness(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = sign_in_lines(monkeypatch, SubscriptionStatus("openai-codex", "signed-in"),
                          SubscriptionStatus("claude-code", "signed-in"),
                          SubscriptionStatus("acp-claude", "signed-in", plan="max", source="/fixture/claude-agent-acp"),
                          SubscriptionStatus("acp-opencode", "not-signed-in",
                                             detail="no subscription sign-in is stored in OpenCode"),
                          SubscriptionStatus("acp-antigravity", "not-signed-in", detail="not signed in"))

    assert lines[2:] == [
        DoctorResult("ok", "Claude Agent (ACP): signed in (max)"),
        DoctorResult("info", "OpenCode (ACP): no subscription sign-in is stored in OpenCode; "
                             "sign in with: bello runtime login acp-opencode"),
        DoctorResult("info", "Antigravity (ACP): not signed in, sign in with: bello runtime login acp-antigravity"),
    ]


def test_environment_credentials_say_what_to_do_instead_of_signing_in(monkeypatch: pytest.MonkeyPatch,
                                                                      tmp_path) -> None:
    # The detector's own answer: with ANTHROPIC_API_KEY set it names the variable and runs no CLI.
    from supervisor.runtime.claude import ClaudeBackend

    def not_prepared(**_kwargs):
        raise RuntimeError("not prepared")

    monkeypatch.setattr(ClaudeBackend, "_official_cli", staticmethod(not_prepared))
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-made-up")
    blocked = subscriptions.claude_code_status(timeout=1)

    lines = sign_in_lines(monkeypatch, SubscriptionStatus("openai-codex", "signed-in"), blocked)

    assert lines[1].level == "info"
    assert lines[1].message.startswith("Claude Code: the environment sets ANTHROPIC_API_KEY")
    assert lines[1].detail.startswith("Unset them for Bello (signing in again does not change this)")
    assert "runtime login" not in printed(lines) and "sk-made-up" not in printed(lines)


def test_sign_in_checks_run_side_by_side(monkeypatch: pytest.MonkeyPatch) -> None:
    detector_answers(SubscriptionStatus("openai-codex", "signed-in"), SubscriptionStatus("claude-code", "signed-in"),
                     *ACP_NOT_INSTALLED, monkeypatch=monkeypatch, delay=0.6)
    started = time.monotonic()

    lines = doctor._subscription_results()

    assert time.monotonic() - started < 1.1  # about one check's time, not two
    assert len(lines) == 5


def test_doctor_prints_neutral_lines_and_still_exits_zero(monkeypatch: pytest.MonkeyPatch,
                                                          capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv(update_check.SKIP_UPDATE_CHECK_ENV, "1")
    monkeypatch.setattr(doctor, "_doctor_executable", lambda name: f"/tools/{name}")
    monkeypatch.setattr(update_check, "read_install_info",
                        lambda: update_check.InstallInfo(package_name="bello", version="0.1.0", install_mode="pipx"))
    detector_answers(SubscriptionStatus("openai-codex", "unknown", detail="the status check timed out"),
                     SubscriptionStatus("claude-code", "signed-in", plan="max"), *ACP_NOT_INSTALLED,
                     monkeypatch=monkeypatch)

    assert doctor.run_doctor() == 0
    output = capsys.readouterr().out
    assert "[WARN] Codex: sign-in status unknown (the status check timed out)" in output
    assert "[OK] Claude Code: signed in (max)" in output
    assert "[--] OpenCode (ACP): not installed, install it with: npm install -g opencode-ai" in output
