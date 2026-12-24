"""A discovery failure names a sign-in command only when it is a verdict that the subscription is not signed in."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from supervisor.runtime import native_codex_install
from supervisor.runtime.engine_status import classify_engine_failure


@pytest.mark.parametrize("message", [
    "native Codex requires a ChatGPT subscription login; API-key fallback is forbidden",
    "Codex auth missing. Run `codex login` before starting Bello.",
    "Your access token could not be refreshed because your refresh token has expired. Please log out and sign in "
    "again.",
    "Your access token could not be refreshed because your refresh token was already used. Please log out and sign "
    "in again.",
    "Your session is no longer valid. Please log in again.",
])
def test_codex_sign_in_verdicts_name_the_sign_in_command(message):
    failure = classify_engine_failure("codex", message)
    assert (failure.kind, failure.action) == ("login", "bello runtime login openai-codex")


@pytest.mark.parametrize("message", [
    "app-server RPC account/read timed out while the auth status was read",
    "model/list failed: 403 Forbidden (the authorization header was rejected)",
    "login failed: upstream said {'error': 'token sk-made-up'}",
    "token refresh failed (auth server unreachable): the refresh token request timed out",
])
def test_other_codex_authentication_failures_point_to_doctor(message):
    failure = classify_engine_failure("codex", message)
    assert (failure.kind, failure.action) == ("unavailable", "bello doctor")
    assert "runtime login" not in failure.text() and "sk-made-up" not in failure.text()


@pytest.mark.parametrize(("platform_key", "action"), [
    (("Darwin", "arm64"), "with Smart Execution on, Bello fetches its pinned Codex helper by itself "
                          "(now: bello runtime install codex); otherwise install the Codex CLI"),
    (("Linux", "riscv64"), "install the Codex CLI"),
])
def test_a_missing_codex_says_how_to_get_it_without_a_sign_in_command(monkeypatch, platform_key, action):
    monkeypatch.setattr(native_codex_install, "_platform_key", lambda: platform_key)
    failure = classify_engine_failure("codex", "[Errno 2] No such file or directory: 'codex'")
    assert (failure.kind, failure.summary, failure.action) == ("dependency", "the native Codex CLI was not found",
                                                               action)
    assert "login" not in failure.text()


@pytest.mark.parametrize("engine", ["codex", "claude-code", "pi", "acp"])
def test_not_configured_is_no_sign_in_state(engine):
    failure = classify_engine_failure(engine, "the cheap runtime triage model is not configured")
    assert failure.kind != "login"
    assert "runtime login" not in failure.text()


async def test_the_legacy_preflight_names_bellos_sign_in_command(monkeypatch):
    from supervisor.controller_parts.settings import Settings
    from tests.support.controller import _async_schema_hash, _mock_codex_probe

    class SignedOut:
        async def account_read(self):
            return {"requiresOpenaiAuth": True, "account": None}

    _mock_codex_probe(monkeypatch)
    ports = SimpleNamespace(client=SignedOut(), project_root=Path("project"),
                            tui=SimpleNamespace(status=lambda _text: None),
                            store=SimpleNamespace(update_bello_config=lambda _change: None),
                            _generate_schema_hash_async=_async_schema_hash)
    with pytest.raises(RuntimeError) as raised:
        await Settings(ports).preflight()
    text = str(raised.value)
    assert "Sign in with: bello runtime login openai-codex" in text and "codex login" not in text
    assert classify_engine_failure("codex", text).action == "bello runtime login openai-codex"
