from __future__ import annotations

from pathlib import Path

import pytest

from supervisor.schemas import BelloConfig
from supervisor.state import StateStore
from tests.support.controller import posix_command_semantics  # noqa: F401 (pytest fixture)


@pytest.fixture(autouse=True)
def _no_run_map_unless_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """A run starts its map and may open a browser by default; a test asks for the map itself."""
    monkeypatch.setenv("BELLO_UI", "0")
    # A started map hands its link over in these; whatever a test leaves there is removed after it.
    for name in ("BELLO_UI_URL", "BELLO_UI_OPEN"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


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
