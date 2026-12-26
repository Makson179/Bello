from __future__ import annotations

from pathlib import Path

import pytest

from supervisor.schemas import BelloConfig
from supervisor.state import StateStore
from tests.support.controller import posix_command_semantics  # noqa: F401 (pytest fixture)


@pytest.fixture(autouse=True)
def _no_run_map_unless_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """A run may be told to start its map and open a browser; a test asks for the map itself."""
    monkeypatch.setenv("BELLO_UI", "0")
    # A started map hands its link over in these; whatever a test leaves there is removed after it.
    for name in ("BELLO_UI_URL", "BELLO_UI_OPEN"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def _no_run_line_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every run starts the small process behind its live line; a test starts it itself."""
    monkeypatch.setattr("supervisor.run_line_writer.start_with_run", lambda project: None)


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
def _no_desktop_app(monkeypatch):
    """No test finds the Codex of a ChatGPT desktop app installed on this computer; a test adds a fake one itself."""
    monkeypatch.setattr("supervisor.plugin_install._app_folders", lambda: ())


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


@pytest.fixture(autouse=True)
def _release_runtime_version_marks():
    """Installing or starting a runtime version marks it in use until the process exits; end that per test."""
    yield
    from supervisor.runtime import runtime_versions

    runtime_versions.release_all()
