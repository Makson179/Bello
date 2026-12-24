"""``bello ui``: open the live run map for a project, or replay a recorded run."""
from __future__ import annotations

import json
import os
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from typing import Callable, Mapping

import click

from .engine import Engine
from .safe_files import RunFiles
from .server import MapServer
from .sources import ReplayReader

UI_ENV_URL = "BELLO_UI_URL"
# Set by the outermost `bello` when its run map should open in the browser once the run has started.
UI_ENV_OPEN = "BELLO_UI_OPEN"
# How long a run waits at most for its map to announce its link; a slower map is left out.
START_SECONDS = 10.0
# How long the run listens for a failed browser start (it never waits for it).
BROWSER_REPORT_SECONDS = 20.0
_ON = {"1", "true", "on", "yes"}
_OFF = {"0", "false", "off", "no"}
_OPEN_SCRIPT = "import sys, webbrowser; sys.exit(0 if webbrowser.open(sys.argv[1]) else 1)"


def _parse_until(value: str | None) -> float | None:
    if value is None:
        return None
    text = value.strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return float(text)
    match = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{2})", text)
    if not match:
        raise click.BadParameter("use seconds (840) or a run clock (14:07 or 1:02:03)")
    hours = int(match.group(1) or 0)
    return hours * 3600 + int(match.group(2)) * 60 + int(match.group(3))


def _watch_parent(pid: int, on_exit) -> None:
    """Stop when the process that started us is gone (for the map of a run)."""

    from .engine import pid_alive

    def loop() -> None:
        while True:
            time.sleep(1.0)
            if pid_alive(pid) is False or (os.name != "nt" and os.getppid() != pid):
                on_exit()
                return

    threading.Thread(target=loop, name="bello-map-parent", daemon=True).start()


def serve(project: Path | None, *, port: int = 0, open_browser: bool = True, replay_dir: Path | None = None,
          speed: float = 30.0, until: str | None = None, announce_json: bool = False, exit_with_parent: int | None = None,
          quiet: bool = False) -> None:
    if replay_dir is not None:
        files = RunFiles.for_project(replay_dir)
        if not files.exists():
            raise click.ClickException(f"no .supervisor folder to replay in {replay_dir}")
        reader = ReplayReader(files, speed=speed, until=_parse_until(until))
        sample_layout = (files.project_root / "project").is_dir()
        engine = Engine(files, replay=reader, sample_layout=sample_layout)
        title = f"replay of {files.project_root}"
    else:
        root = Path(project or Path.cwd())
        files = RunFiles.for_project(root)
        # Started together with a run, the folder may not exist yet: wait for it.
        if not files.exists() and not exit_with_parent:
            raise click.ClickException(f"no Bello run in {files.project_root} (no .supervisor folder yet); "
                                       "start Bello there first, or use --replay DIR")
        engine = Engine(files)
        title = str(files.project_root)
    engine.start()
    from supervisor.ui.ask import Asker
    asker = Asker(engine)
    server = MapServer(engine, port=port, asker=asker)
    server.start()
    url = server.url
    stop = threading.Event()

    def shutdown(*_args) -> None:
        stop.set()

    if exit_with_parent:
        _watch_parent(exit_with_parent, shutdown)
    if announce_json:
        print(json.dumps({"url": url, "port": server.port}), flush=True)
    else:
        click.echo(f"Bello run map: {title}")
        click.echo(f"Open: {url}")
        click.echo("Read-only, local only. Stop with Ctrl+C.")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:  # pragma: no cover - a missing browser must not stop the server
            pass
    previous = signal.getsignal(signal.SIGTERM)
    try:
        signal.signal(signal.SIGTERM, shutdown)
    except (ValueError, OSError):  # pragma: no cover - not the main thread
        previous = None
    try:
        while not stop.is_set():
            stop.wait(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        asker.close()
        server.stop()
        engine.stop()
        if previous is not None:
            try:
                signal.signal(signal.SIGTERM, previous)
            except (ValueError, OSError):  # pragma: no cover
                pass


@click.command("ui", context_settings={"help_option_names": ["-h", "--help"]})
@click.argument("project", required=False, type=click.Path(file_okay=False, path_type=Path))
@click.option("--port", default=0, show_default=True, type=click.IntRange(0, 65535),
              help="Port on 127.0.0.1 (and ::1). 0 picks a free one.")
@click.option("--no-open", is_flag=True, help="Print the link but do not open a browser.")
@click.option("--replay", "replay_dir", type=click.Path(file_okay=False, path_type=Path),
              help="Replay a recorded project (or .supervisor) folder as if it were live.")
@click.option("--speed", default=30.0, show_default=True, type=click.FloatRange(0.0, 1000.0),
              help="Replay speed factor; 0 shows the whole run at once.")
@click.option("--until", default=None, metavar="TIME",
              help="Open the replay paused at this run time (seconds or 14:07); Play continues it.")
@click.option("--announce-json", is_flag=True, hidden=True)
@click.option("--exit-with-parent", type=int, default=None, hidden=True)
def ui_command(project: Path | None, port: int, no_open: bool, replay_dir: Path | None, speed: float,
               until: str | None, announce_json: bool, exit_with_parent: int | None) -> None:
    """Open the live run map of a Bello run (read-only, local only).

    PROJECT is the project folder (default: the current folder). The map
    follows the run live, including resumes and restarts. Use --replay to
    watch a recorded run.
    """

    serve(project, port=port, open_browser=not no_open, replay_dir=replay_dir, speed=speed, until=until,
          announce_json=announce_json, exit_with_parent=exit_with_parent)


def saved_run_map(project: Path) -> str:
    """The project's saved ``run_map`` setting; never raises: anything unreadable means the default, off."""

    from supervisor.project_config import RUN_MAP_CHOICES, project_config_path
    from supervisor.review_limits import normalize_review_limit_payload

    try:
        data = json.loads(project_config_path(Path(project)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "off"
    value = normalize_review_limit_payload(data).get("run_map") if isinstance(data, dict) else None
    value = value.strip().lower() if isinstance(value, str) else value
    return value if value in RUN_MAP_CHOICES else "off"


def run_map_switches(project: Path, *, ui: bool | None, no_open: bool,
                     environ: Mapping[str, str] | None = None) -> tuple[bool, bool]:
    """Whether this run starts its map, and whether it asks to open it in the browser.

    The map is off by default. ``--ui``/``--no-ui`` decide for one run; without them
    ``BELLO_UI`` (1/true/on/yes or 0/false/off/no) does, then the saved ``run_map``
    setting. The browser is asked for unless ``--no-open`` or the saved setting is
    ``link``; whether one can be opened here is :func:`browser_unavailable`'s call.
    """

    environ = os.environ if environ is None else environ
    saved = saved_run_map(project)
    if ui is not None:
        start = ui
    else:
        value = environ.get("BELLO_UI", "").strip().lower()
        start = True if value in _ON else False if value in _OFF else saved != "off"
    return start, start and not no_open and saved != "link"


def _truthy(value: str | None) -> bool:
    return bool(value and value.strip() and value.strip().lower() not in _OFF)


def browser_unavailable(environ: Mapping[str, str] | None = None, platform: str | None = None) -> str | None:
    """Why no browser should be opened in this session; None when a desktop session is likely.

    No browser under CI. A set ``BROWSER`` says how this session opens links (an
    editor's remote helper, ``wslview``, a script), so it is used even over SSH.
    Otherwise an SSH session without a display gets none, and neither does Linux
    or another Unix without ``DISPLAY`` or ``WAYLAND_DISPLAY``. macOS and Windows
    have a desktop.
    """

    environ = os.environ if environ is None else environ
    platform = sys.platform if platform is None else platform
    if _truthy(environ.get("CI")):
        return "CI"
    if (environ.get("BROWSER") or "").strip():
        return None
    display = bool((environ.get("DISPLAY") or "").strip() or (environ.get("WAYLAND_DISPLAY") or "").strip())
    if not display and any((environ.get(name) or "").strip() for name in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")):
        return "an SSH session without a display"
    if platform == "darwin" or platform.startswith(("win", "cygwin")):
        return None
    return None if display else "no display"


def open_in_browser(url: str, *, report: Callable[[str], None] | None = None) -> None:
    """Open the link once in the default browser, through Python's webbrowser (so ``$BROWSER`` applies).

    It runs in a short-lived process of its own, with no terminal: a run never waits
    for it, and a console browser cannot take the run's terminal. When it fails within
    a few seconds, ``report`` gets one line.
    """

    command = [sys.executable, "-I", "-c", _OPEN_SCRIPT, url]
    try:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, cwd=tempfile.gettempdir(),
                                   start_new_session=(os.name != "nt"))
    except OSError:
        process = None
    if report is None:
        return
    message = "run map: could not open a browser; open the link above by hand"
    if process is None:
        report(message)
        return

    def wait() -> None:
        try:
            failed = process.wait(timeout=BROWSER_REPORT_SECONDS) != 0
        except subprocess.TimeoutExpired:
            return
        if failed:
            report(message)

    threading.Thread(target=wait, name="bello-map-browser", daemon=True).start()


def start_with_run(project: Path) -> subprocess.Popen | None:
    """Start the map server next to a run; return the process, or None when it could not start.

    The server runs as a child process so it never competes with the controller
    and stops when this process exits. It opens no browser itself: the controller
    does once the run has started (see ``UI_ENV_OPEN``). The link is handed to the
    controller through an environment variable that the controller removes before
    it starts any agent. A map that has not announced its link within
    ``START_SECONDS`` is stopped: the run never waits longer for it.
    """

    command = [sys.executable, "-m", "supervisor.ui.cli", str(project), "--no-open", "--announce-json",
               "--exit-with-parent", str(os.getpid())]
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                   text=True, start_new_session=(os.name != "nt"))
    except OSError:
        return None
    lines: queue.Queue[str] = queue.Queue()

    def read() -> None:
        # Reads every line, so the pipe never fills up; ends with the process.
        try:
            for text in process.stdout or ():
                lines.put(text)
        except (OSError, ValueError):
            pass
        lines.put("")

    threading.Thread(target=read, name="bello-map-announce", daemon=True).start()
    try:
        line = lines.get(timeout=START_SECONDS)
    except queue.Empty:
        line = ""
    try:
        url = json.loads(line).get("url") if line else None
    except (ValueError, AttributeError):
        url = None
    if not isinstance(url, str) or not url:
        stop_with_run(process)
        return None
    os.environ[UI_ENV_URL] = url
    return process


def stop_with_run(process: subprocess.Popen | None) -> None:
    if process is None:
        return
    try:
        process.terminate()
        process.wait(timeout=5)
    except Exception:
        try:
            process.kill()
        except Exception:
            pass


if __name__ == "__main__":  # python -m supervisor.ui.cli
    ui_command()
