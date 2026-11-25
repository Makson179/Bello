"""``bello ui``: open the live run map for a project, or replay a recorded run."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import click

from .engine import Engine
from .safe_files import RunFiles
from .server import MapServer
from .sources import ReplayReader

UI_ENV_URL = "BELLO_UI_URL"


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
    """Stop when the process that started us is gone (for ``bello --ui``)."""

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


def start_with_run(project: Path) -> subprocess.Popen | None:
    """Start the map server next to a run (``bello --ui``); return the process.

    The server runs as a child process so it never competes with the
    controller, never opens a browser and stops when this process exits.
    The link is handed to the controller through an environment variable that
    the controller removes before it starts any agent.
    """

    command = [sys.executable, "-m", "supervisor.ui.cli", str(project), "--no-open", "--announce-json",
               "--exit-with-parent", str(os.getpid())]
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                   text=True, start_new_session=(os.name != "nt"))
    except OSError:
        return None
    deadline = time.monotonic() + 20
    line = ""
    while time.monotonic() < deadline:
        line = process.stdout.readline() if process.stdout else ""
        if line or process.poll() is not None:
            break
    try:
        url = json.loads(line).get("url") if line else None
    except ValueError:
        url = None
    if not url:
        process.terminate()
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
