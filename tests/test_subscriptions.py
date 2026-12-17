from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from supervisor.runtime import subscriptions
from supervisor.runtime.acp_harness import HARNESSES
from supervisor.runtime.subscriptions import SubscriptionStatus


def _script(path: Path, body: str) -> Path:
    """A stand-in executable named like ``path`` that runs ``body`` with this Python; returns what was made.

    Windows starts no ``#!`` script and finds commands through PATHEXT: there it is a ``.cmd`` file."""
    if os.name == "nt":
        script = path.with_name(f"{path.name}-fake.py")
        script.write_text(body, encoding="utf-8")
        launcher = path.with_name(f"{path.name}.cmd")
        launcher.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        return launcher
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(0o755)
    return path


# Windows reads `codex login status` (test_codex_login_status_reading_used_on_windows), never the app-server.
app_server_check = pytest.mark.skipif(sys.platform == "win32",
                                      reason="Windows reads `codex login status` instead of the app-server check")


def _claude(directory: Path, answer: str | None, *, sleep: float = 0.0) -> Path:
    """A stand-in official CLI: prints ``answer`` for `auth status --json` and records its arguments."""
    directory.mkdir(parents=True, exist_ok=True)
    return _script(directory / "claude", f"""
import json, sys, time
with open({str(directory / 'argv.jsonl')!r}, 'a') as log:
    log.write(json.dumps(sys.argv[1:]) + '\\n')
time.sleep({sleep!r})
print({answer!r} if {answer!r} is not None else '')
""")


def _codex(directory: Path, account: object, *, mode: str = "answer") -> Path:
    """A stand-in Codex app-server: answers initialize and account/read, and records the requests."""
    directory.mkdir(parents=True, exist_ok=True)
    return _script(directory / "codex", f"""
import json, sys, time
mode = {mode!r}
log = open({str(directory / 'requests.jsonl')!r}, 'a')
log.write(json.dumps({{"argv": sys.argv[1:]}}) + '\\n'); log.flush()
for line in sys.stdin:
    request = json.loads(line)
    log.write(line); log.flush()
    if "id" not in request:
        continue
    if mode == "hang":
        time.sleep(60)
    if mode == "garbage" and request["method"] == "account/read":
        print("this is not json", flush=True)
        continue
    result = json.loads({json.dumps(json.dumps(account))}) if request["method"] == "account/read" else {{}}
    print(json.dumps({{"id": request["id"], "result": result}}), flush=True)
""")


@pytest.fixture
def clean_environment(monkeypatch, tmp_path):
    """No real CLI is reachable: an empty PATH entry, a private Codex home and runtime folder."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    (tmp_path / "codex-home").mkdir()
    monkeypatch.setenv("BELLO_RUNTIME_DIR", str(tmp_path / "runtime"))
    from supervisor.runtime.claude import _DIRECT_CREDENTIAL_ENV, _PROVIDER_SWITCH_ENV, ClaudeBackend

    # Every variable that would move Claude Code off the subscription sign-in, not only the common ones.
    for name in ("BELLO_CODEX_BINARY", "BELLO_CODEX_SELECTION_MANIFEST", *_DIRECT_CREDENTIAL_ENV, *_PROVIDER_SWITCH_ENV):
        monkeypatch.delenv(name, raising=False)

    def not_prepared(**_kwargs):
        raise RuntimeError("not prepared")

    monkeypatch.setattr(ClaudeBackend, "_official_cli", staticmethod(not_prepared))
    return bin_dir


SIGNED_IN = json.dumps({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
                        "subscriptionType": "max", "email": "someone@example.invalid"})


def test_claude_signed_in_reports_plan_and_keeps_no_identity(clean_environment):
    claude = _claude(clean_environment, SIGNED_IN)

    status = subscriptions.claude_code_status(timeout=5)

    assert status == SubscriptionStatus("claude-code", "signed-in", plan="max", source=str(claude))
    assert "example.invalid" not in repr(status)
    assert [json.loads(line) for line in (clean_environment / "argv.jsonl").read_text().splitlines()] == [
        ["auth", "status", "--json"]]


@pytest.mark.parametrize(("answer", "detail"), [
    ({"loggedIn": False}, "not signed in"),
    ({"loggedIn": True, "authMethod": "api-key", "apiProvider": "firstParty", "subscriptionType": None},
     "signed in through an API key or cloud provider, not a claude.ai subscription"),
    ({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty", "subscriptionType": "free"},
     "signed in, but no paid Claude subscription was reported"),
])
def test_claude_not_signed_in(clean_environment, answer, detail):
    _claude(clean_environment, json.dumps(answer))

    status = subscriptions.claude_code_status(timeout=5)

    assert (status.state, status.detail) == ("not-signed-in", detail)
    assert status.login_command == "bello runtime login claude-code"


def test_claude_missing_is_not_installed_and_fetched_on_first_use(clean_environment):
    status = subscriptions.claude_code_status(timeout=5)

    assert status.state == "not-installed"
    assert status.fetched_on_first_use is True  # this platform has a managed official CLI
    assert status.source is None


def test_claude_hanging_cli_is_unknown_within_the_timeout(clean_environment):
    _claude(clean_environment, SIGNED_IN, sleep=30)

    started = time.monotonic()
    status = subscriptions.claude_code_status(timeout=0.5)

    assert time.monotonic() - started < 10
    assert (status.state, status.detail) == ("unknown", "the status check timed out")


def test_claude_invalid_json_is_unknown_without_echoing_output(clean_environment):
    _claude(clean_environment, "Welcome! secret-looking-output")

    status = subscriptions.claude_code_status(timeout=5)

    assert status.state == "unknown"
    assert "secret-looking-output" not in repr(status)


def test_claude_environment_credentials_are_named_and_the_cli_is_not_run(clean_environment, monkeypatch):
    _claude(clean_environment, SIGNED_IN)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-made-up")

    status = subscriptions.claude_code_status(timeout=5)

    assert status.state == "not-signed-in"
    assert "ANTHROPIC_API_KEY" in status.detail and "sk-made-up" not in status.detail
    assert not (clean_environment / "argv.jsonl").exists()


def test_claude_prefers_bello_managed_official_cli(clean_environment, monkeypatch, tmp_path):
    from supervisor.runtime.claude import ClaudeBackend
    from supervisor.runtime.claude_cli import OfficialCli
    _claude(clean_environment, json.dumps({"loggedIn": False}))
    managed = _claude(tmp_path / "managed", SIGNED_IN)
    monkeypatch.setattr(ClaudeBackend, "_official_cli",
                        staticmethod(lambda **_kwargs: OfficialCli(managed, "managed-download", "2.1.347")))

    status = subscriptions.claude_code_status(timeout=5)

    assert (status.state, status.source) == ("signed-in", str(managed))
    assert not (clean_environment / "argv.jsonl").exists()


@app_server_check
def test_codex_signed_in_through_the_app_server_account_check(clean_environment):
    codex = _codex(clean_environment, {"requiresOpenaiAuth": True,
                                       "account": {"type": "chatgpt", "planType": "plus",
                                                   "email": "someone@example.invalid"}})

    status = subscriptions.codex_status(timeout=10)

    assert status == SubscriptionStatus("openai-codex", "signed-in", plan="plus", source=str(codex))
    requests = [json.loads(line) for line in (clean_environment / "requests.jsonl").read_text().splitlines()]
    assert 'forced_login_method="chatgpt"' in requests[0]["argv"]
    methods = [request.get("method") for request in requests[1:]]
    assert methods == ["initialize", "initialized", "account/read"]
    assert requests[-1]["params"] == {"refreshToken": False}


@app_server_check
@pytest.mark.parametrize(("account", "detail"), [
    (None, "not signed in"),
    ({"type": "apiKey"}, "signed in with an API key, not a ChatGPT subscription"),
])
def test_codex_not_signed_in(clean_environment, account, detail):
    _codex(clean_environment, {"requiresOpenaiAuth": True, "account": account})

    status = subscriptions.codex_status(timeout=10)

    assert (status.state, status.detail) == ("not-signed-in", detail)
    assert status.login_command == "bello runtime login openai-codex"


@app_server_check
def test_codex_hanging_app_server_is_unknown_within_the_timeout(clean_environment):
    _codex(clean_environment, {}, mode="hang")

    started = time.monotonic()
    status = subscriptions.codex_status(timeout=1)

    assert time.monotonic() - started < 15
    assert (status.state, status.detail) == ("unknown", "the status check timed out")


@app_server_check
def test_codex_invalid_answer_is_unknown(clean_environment):
    _codex(clean_environment, {}, mode="garbage")

    status = subscriptions.codex_status(timeout=2)

    assert status.state == "unknown"


def test_codex_missing_says_whether_the_pinned_helper_is_fetched_on_first_use(clean_environment, monkeypatch):
    from supervisor.runtime import native_codex_install as install
    monkeypatch.setattr(install, "_platform_key", lambda: ("Darwin", "arm64"))
    assert subscriptions.codex_status(timeout=5) == SubscriptionStatus(
        "openai-codex", "not-installed", fetched_on_first_use=True,
        detail="Bello's pinned Codex helper is not downloaded yet and no codex is on PATH")

    monkeypatch.setattr(install, "_platform_key", lambda: ("Linux", "riscv64"))
    status = subscriptions.codex_status(timeout=5)
    assert (status.state, status.fetched_on_first_use) == ("not-installed", False)


@app_server_check
def test_codex_asks_the_installed_pinned_helper_before_path(clean_environment, monkeypatch, tmp_path):
    from supervisor.runtime import native_codex_install as install
    monkeypatch.setattr(install, "_platform_key", lambda: ("Darwin", "arm64"))
    _codex(clean_environment, {"account": None})
    bundle = install.ASYNC_BUNDLES[("Darwin", "arm64")]
    helper_dir = tmp_path / "runtime" / "native-codex" / bundle.archive_sha256 / "bin"
    helper = _codex(helper_dir, {"account": {"type": "chatgpt"}})

    assert subscriptions.installed_codex_helper() == helper
    status = subscriptions.codex_status(timeout=10)

    assert (status.state, status.source) == ("signed-in", str(helper))
    assert not (clean_environment / "requests.jsonl").exists()


def test_codex_override_binary_wins(clean_environment, monkeypatch, tmp_path):
    override = _codex(tmp_path / "override", {"account": {"type": "chatgpt"}})
    monkeypatch.setenv("BELLO_CODEX_BINARY", str(override))

    assert subscriptions.codex_status(timeout=10).source == str(override)


@pytest.mark.parametrize(("output", "state"), [
    ("Logged in using ChatGPT", "signed-in"),
    ("Logged in using an API key - sk-proj-***ABCDE", "not-signed-in"),
    ("Not logged in", "not-signed-in"),
    ("Something else", "unknown"),
])
def test_codex_login_status_reading_used_on_windows(tmp_path, output, state):
    codex = _script(tmp_path / "codex", f"import sys\nprint({output!r}, file=sys.stderr)\n")

    status = subscriptions._codex_login_status(str(codex), 5)

    assert status.state == state
    assert "sk-proj" not in repr(status)


def test_acp_statuses_read_each_installed_harness(monkeypatch, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))
    for name in ("claude-agent-acp", "opencode"):
        _script(bin_dir / name, "")
    answers = {"claude-agent-acp": subprocess.CompletedProcess([], 0, stdout=SIGNED_IN, stderr=""),
               "opencode": subprocess.TimeoutExpired("opencode", 1)}

    def run(command, **_kwargs):
        answer = answers[Path(command[0]).stem]
        if isinstance(answer, BaseException):
            raise answer
        return answer

    statuses = {status.provider: status for status in subscriptions.acp_statuses(timeout=1, run=run)}

    assert set(statuses) == {spec.provider for spec in HARNESSES.values()}
    assert (statuses["acp-claude"].state, statuses["acp-claude"].plan) == ("signed-in", "max")
    assert statuses["acp-opencode"].state == "unknown"
    assert statuses["acp-antigravity"].state == "not-installed"
    assert "install it with:" in statuses["acp-antigravity"].detail


def test_acp_harnesses_are_asked_side_by_side_and_a_broken_check_is_unknown(monkeypatch, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))
    for name in ("claude-agent-acp", "opencode", "agy"):
        _script(bin_dir / name, "")

    def run(command, **_kwargs):
        if Path(command[0]).stem == "agy":
            raise RuntimeError("boom")
        time.sleep(0.6)
        return subprocess.CompletedProcess([], 0, stdout=SIGNED_IN, stderr="")

    started = time.monotonic()
    statuses = {status.provider: status for status in subscriptions.acp_statuses(timeout=5, run=run)}

    assert time.monotonic() - started < 1.1  # about one check's time, not the sum
    assert [status.provider for status in subscriptions.acp_statuses(timeout=5, run=run)] == [
        spec.provider for spec in HARNESSES.values()]
    assert statuses["acp-claude"].signed_in
    assert statuses["acp-antigravity"] == SubscriptionStatus("acp-antigravity", "unknown",
                                                             detail="the status check failed (RuntimeError)")


def test_detect_runs_checks_side_by_side_and_a_broken_check_is_unknown(monkeypatch):
    def slow(**_kwargs):
        time.sleep(0.5)
        return SubscriptionStatus("openai-codex", "signed-in")

    def broken(**_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(subscriptions, "CHECKS", {"openai-codex": slow, "claude-code": broken})
    started = time.monotonic()

    found = subscriptions.detect()

    assert time.monotonic() - started < 0.95
    assert found["openai-codex"].signed_in
    assert found["claude-code"] == SubscriptionStatus("claude-code", "unknown",
                                                      detail="the status check failed (RuntimeError)")


def test_status_labels():
    assert SubscriptionStatus("openai-codex", "unknown").label == "Codex"
    assert SubscriptionStatus("claude-code", "unknown").label == "Claude Code"
    assert SubscriptionStatus("acp-opencode", "unknown").label == "OpenCode (ACP)"
