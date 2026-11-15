"""How the run map starts with a run: the hint line, arming the activity log, `bello --ui`."""
from __future__ import annotations

import os
import urllib.request
import warnings
from pathlib import Path
from types import SimpleNamespace

import pytest

from supervisor.activity import iter_records
from supervisor.controller import BelloController
from supervisor.schemas import BelloConfig
from supervisor.state import ACTIVITY, StateStore


def _controller(tmp_path: Path, *, overwrite: bool, restored: bool, sequence: int = 7) -> BelloController:
    task = tmp_path / "TASK.md"
    task.write_text("# Task\n", encoding="utf-8")
    store = StateStore(tmp_path)
    store.initialize_bello(BelloConfig(project_root=str(tmp_path), task_path=str(task)), overwrite=True)
    controller = BelloController.__new__(BelloController)
    controller.project_root = tmp_path
    controller.store = store
    controller.overwrite_state = overwrite
    controller._sequence = sequence
    controller._durable_run = SimpleNamespace(run_id="11111111-2222-3333-4444-555555555555", restored=restored)
    observed = []
    controller.client = SimpleNamespace(set_activity_observer=lambda callback: observed.append(callback))
    controller._observed = observed
    from supervisor.activity import ActivityLog
    controller._activity = ActivityLog(store.state_dir / ACTIVITY, enabled=True)
    return controller


@pytest.mark.parametrize(("overwrite", "restored", "sequence", "mode"), [
    (True, False, 7, "fresh"),
    (False, False, 7, "resume"),
    (False, False, 0, "fresh"),  # the first run of a project: Bello starts it in "resume" mode, with nothing to resume
    (False, True, 7, "restored"),
])
def test_arming_writes_one_identifying_line_and_connects_the_runtime_observer(tmp_path, overwrite, restored, sequence, mode):
    controller = _controller(tmp_path, overwrite=overwrite, restored=restored, sequence=sequence)
    controller._arm_activity_log()
    records = list(iter_records(controller.store.path(ACTIVITY).read_text(encoding="utf-8").splitlines()))
    assert len(records) == 1
    meta = records[0]
    assert meta["kind"] == "run.meta" and meta["mode"] == mode
    assert meta["run_id"] == "11111111-2222-3333-4444-555555555555" and meta["first_seq"] == sequence
    assert controller._observed and callable(controller._observed[0])


def test_the_hint_line_names_the_command_or_the_started_map(tmp_path, monkeypatch):
    controller = _controller(tmp_path, overwrite=True, restored=False)
    monkeypatch.delenv("BELLO_UI_URL", raising=False)
    hint = controller._run_map_hint()
    assert hint.startswith("run map: ") and f"bello ui {tmp_path}" in hint and "--ui" in hint
    monkeypatch.setenv("BELLO_UI_URL", "http://127.0.0.1:5555/#t=abc")
    assert controller._run_map_hint() == "run map: http://127.0.0.1:5555/#t=abc"
    # The link is handed over once and never left for agents to inherit.
    assert "BELLO_UI_URL" not in os.environ
    monkeypatch.setenv("BELLO_UI_URL", "http://evil.example/#t=abc")
    assert "evil.example" not in controller._run_map_hint()


def test_disabled_activity_log_is_never_armed(tmp_path, monkeypatch):
    monkeypatch.setenv("BELLO_ACTIVITY_LOG", "0")
    controller = _controller(tmp_path, overwrite=True, restored=False)
    from supervisor.activity import ActivityLog
    controller._activity = ActivityLog(controller.store.state_dir / ACTIVITY)
    controller._arm_activity_log()
    controller._activity_event("mark", what="ready", seq=1)
    assert not controller.store.path(ACTIVITY).exists()


def test_start_with_run_starts_a_loopback_map_child_that_stops_with_the_run(tmp_path, monkeypatch):
    from supervisor.ui.cli import UI_ENV_URL, start_with_run, stop_with_run
    from tests.support.activity_story import write_run

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        project = write_run(tmp_path / "proj")
    monkeypatch.delenv(UI_ENV_URL, raising=False)
    # The child must import this checkout, not an installed Bello.
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1]))
    process = start_with_run(project)
    try:
        assert process is not None
        url = os.environ[UI_ENV_URL]
        assert url.startswith("http://127.0.0.1:") and "#t=" in url
        port = int(url.split(":")[2].split("/")[0])
        # The page is served; the API needs the session from the link.
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            assert response.status == 200
        with pytest.raises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/map", timeout=5)
        assert caught.value.code == 401
    finally:
        stop_with_run(process)
    assert process.poll() is not None


def test_bello_ui_help_and_missing_run(tmp_path):
    from click.testing import CliRunner
    from supervisor.main import cli

    runner = CliRunner()
    result = runner.invoke(cli, ["ui", "--help"])
    assert result.exit_code == 0 and "--replay" in result.output and "--no-open" in result.output
    result = runner.invoke(cli, ["ui", str(tmp_path)])
    assert result.exit_code != 0 and "no Bello run" in result.output
    help_text = runner.invoke(cli, ["--help"]).output
    assert "--ui" in help_text and "Never opens a browser" in " ".join(help_text.split())
