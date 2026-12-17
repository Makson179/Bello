from __future__ import annotations

from pathlib import Path

import pytest

from supervisor.schemas import BelloConfig
from supervisor.state import StateStore
from tests.support.controller import posix_command_semantics  # noqa: F401 (pytest fixture)


@pytest.fixture(autouse=True)
def _sign_in_checks_read_unknown(monkeypatch):
    """No test asks a real official CLI whether it is signed in: every subscription reads as unknown
    (Bello's Codex defaults, as before the check) unless a test replaces the checks itself."""
    from supervisor.runtime import subscriptions

    def unknown(provider):
        return lambda **_kwargs: subscriptions.SubscriptionStatus(provider, "unknown", detail="not checked in tests")

    monkeypatch.setattr(subscriptions, "CHECKS", {name: unknown(name) for name in subscriptions.CHECKS})
    monkeypatch.delenv("BELLO_SUBSCRIPTION_DEFAULTS", raising=False)


@pytest.fixture(autouse=True)
def no_dependency_install(monkeypatch):
    """Runs install a missing optional package on first use; a test must never start that installer."""
    from supervisor.runtime import dependency_install

    def refuse(command, plan):
        raise AssertionError(f"a test started an installer for {plan.label}: {command}")

    monkeypatch.setattr(dependency_install, "_run_installer", refuse)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    (tmp_path / "TASK.md").write_text("# Task\n\nDo the work.\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def store(workspace: Path) -> StateStore:
    config = BelloConfig(project_root=str(workspace), task_path=str(workspace / "TASK.md"))
    state = StateStore(workspace)
    state.initialize_bello(config, overwrite=True)
    return state
