from __future__ import annotations

from pathlib import Path

import pytest

from supervisor.schemas import BelloConfig
from supervisor.state import StateStore
from tests.support.controller import posix_command_semantics  # noqa: F401 (pytest fixture)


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
