"""How the run map starts with a run: the hint line, arming the activity log, `bello --ui`."""
from __future__ import annotations

import json
import os
import sys
import time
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
    help_text = " ".join(help_text.split())
    assert "--ui / --no-ui" in help_text and "--no-open" in help_text and "on by default" in help_text


# --------------------------------------------------------------------------- the map with every run, and the browser
@pytest.mark.parametrize(("environ", "platform", "why"), [
    ({}, "darwin", None),
    ({}, "win32", None),
    ({"DISPLAY": ":0"}, "linux", None),
    ({"WAYLAND_DISPLAY": "wayland-0"}, "linux", None),
    ({}, "linux", "no display"),
    ({"DISPLAY": " "}, "freebsd14", "no display"),
    ({"CI": "true"}, "darwin", "CI"),
    ({"CI": "1", "BROWSER": "/bin/true", "DISPLAY": ":0"}, "linux", "CI"),
    ({"CI": "false"}, "darwin", None),
    ({"CI": "0"}, "darwin", None),
    ({"SSH_CONNECTION": "10.0.0.2 50000 10.0.0.1 22"}, "darwin", "an SSH session without a display"),
    ({"SSH_TTY": "/dev/ttys004"}, "linux", "an SSH session without a display"),
    ({"SSH_CLIENT": "10.0.0.2 50000 22", "DISPLAY": "localhost:10.0"}, "linux", None),
    # A set BROWSER says how this session opens links (an editor's remote helper, wslview, a script).
    ({"SSH_CONNECTION": "10.0.0.2 50000 10.0.0.1 22", "BROWSER": "/opt/editor/browser.sh"}, "linux", None),
    ({"BROWSER": "wslview"}, "linux", None),
    ({"BROWSER": "  "}, "linux", "no display"),
])
def test_the_browser_opens_only_where_a_desktop_session_is_likely(environ, platform, why):
    from supervisor.ui.cli import browser_unavailable

    assert browser_unavailable(environ, platform) == why


def test_saved_run_map_reads_only_a_usable_value(tmp_path):
    from supervisor.ui.cli import saved_run_map

    assert saved_run_map(tmp_path) == "open"
    (tmp_path / ".supervisor").mkdir()
    config = tmp_path / ".supervisor" / "config.json"
    for value, expected in [("link", "link"), (" Off ", "off"), ("open", "open"), ("never", "open"), (None, "open"),
                            (["off"], "open")]:
        config.write_text(json.dumps({"run_map": value}), encoding="utf-8")
        assert saved_run_map(tmp_path) == expected
    config.write_text("[1, 2]", encoding="utf-8")
    assert saved_run_map(tmp_path) == "open"


def _child(monkeypatch, code: str) -> None:
    """Make start_with_run start `python -c code` instead of the map server."""
    from supervisor.ui import cli as ui_cli

    real = ui_cli.subprocess.Popen

    def popen(command, **kwargs):
        return real([sys.executable, "-c", code], **kwargs)

    monkeypatch.setattr(ui_cli.subprocess, "Popen", popen)


def test_a_map_that_never_announces_is_stopped_and_the_run_goes_on(monkeypatch):
    from supervisor.ui import cli as ui_cli

    monkeypatch.setattr(ui_cli, "START_SECONDS", 0.5)
    started = []
    real = ui_cli.subprocess.Popen

    def popen(command, **kwargs):
        started.append(real([sys.executable, "-c", "import time; time.sleep(60)"], **kwargs))
        return started[-1]

    monkeypatch.setattr(ui_cli.subprocess, "Popen", popen)
    began = time.monotonic()
    assert ui_cli.start_with_run(Path.cwd()) is None
    assert time.monotonic() - began < 5
    assert started[0].wait(timeout=5) is not None
    assert ui_cli.UI_ENV_URL not in os.environ


@pytest.mark.parametrize("code", ["raise SystemExit(3)", "print('not json', flush=True)", "print('{}', flush=True)",
                                  "print('[1]', flush=True)"])
def test_a_map_that_fails_to_start_returns_at_once(monkeypatch, code):
    from supervisor.ui import cli as ui_cli

    _child(monkeypatch, code)
    began = time.monotonic()
    assert ui_cli.start_with_run(Path.cwd()) is None
    assert time.monotonic() - began < ui_cli.START_SECONDS
    assert ui_cli.UI_ENV_URL not in os.environ


def test_a_map_that_cannot_be_executed_returns_none(monkeypatch):
    from supervisor.ui import cli as ui_cli

    def popen(command, **kwargs):
        raise OSError("no python")

    monkeypatch.setattr(ui_cli.subprocess, "Popen", popen)
    assert ui_cli.start_with_run(Path.cwd()) is None


def test_open_in_browser_hands_the_link_to_its_own_process(monkeypatch, tmp_path):
    from supervisor.ui import cli as ui_cli

    # No browser at all: the opener's script is replaced by one that records its argument.
    record = tmp_path / "opened.txt"
    monkeypatch.setattr(ui_cli, "_OPEN_SCRIPT",
                        f"import sys; open({str(record)!r}, 'w').write(sys.argv[1]); sys.exit(0)")
    reports: list[str] = []
    ui_cli.open_in_browser("http://127.0.0.1:5555/#t=abc", report=reports.append)
    deadline = time.monotonic() + 10
    while not record.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    time.sleep(0.3)
    assert record.read_text() == "http://127.0.0.1:5555/#t=abc" and reports == []


def test_a_browser_that_fails_gives_one_line(monkeypatch):
    from supervisor.ui import cli as ui_cli

    monkeypatch.setattr(ui_cli, "_OPEN_SCRIPT", "import sys; sys.exit(1)")
    reports: list[str] = []
    ui_cli.open_in_browser("http://127.0.0.1:5555/#t=abc", report=reports.append)
    deadline = time.monotonic() + 10
    while not reports and time.monotonic() < deadline:
        time.sleep(0.05)
    assert reports == ["run map: could not open a browser; open the link above by hand"]


def test_the_opener_uses_python_s_webbrowser_and_never_the_project_folder():
    from supervisor.ui import cli as ui_cli

    assert "webbrowser.open(sys.argv[1])" in ui_cli._OPEN_SCRIPT


def test_the_controller_opens_the_started_map_once_when_asked(tmp_path, monkeypatch):
    import supervisor.ui.cli as ui_cli

    opened = []
    monkeypatch.setattr(ui_cli, "open_in_browser", lambda url, report=None: opened.append(url))
    controller = _controller(tmp_path, overwrite=True, restored=False)
    url = "http://127.0.0.1:5555/#t=abc"
    monkeypatch.setenv("BELLO_UI_URL", url)
    monkeypatch.setenv(ui_cli.UI_ENV_OPEN, "1")
    assert controller._run_map_hint() == f"run map: {url}"
    assert opened == [url] and ui_cli.UI_ENV_OPEN not in os.environ
    # Not asked (--no-open, saved link, no desktop): the link only.
    monkeypatch.setenv("BELLO_UI_URL", url)
    assert controller._run_map_hint() == f"run map: {url}" and opened == [url]
    # A restart after a crash keeps the page the first start opened.
    restored = _controller(tmp_path, overwrite=False, restored=True)
    monkeypatch.setenv("BELLO_UI_URL", url)
    monkeypatch.setenv(ui_cli.UI_ENV_OPEN, "1")
    restored._run_map_hint()
    assert opened == [url] and ui_cli.UI_ENV_OPEN not in os.environ
    # No map: nothing to open.
    monkeypatch.setenv(ui_cli.UI_ENV_OPEN, "1")
    assert "bello ui" in controller._run_map_hint() and opened == [url]
