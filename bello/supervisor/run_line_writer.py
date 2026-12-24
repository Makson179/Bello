"""Keeps ``.supervisor/run_line.json`` up to date while a run goes on.

A small process beside the run, started by the outermost ``bello`` like the run map's server: it outlives controller
restarts, shares no event loop and no lock with the run, and when it breaks, only the line is missing. It reads the run's
records through the map's own engine, calls no model and starts nothing. The outermost ``bello`` holds the other end of
its standard input: a line with the exit code, or just the end of the pipe, says that the run is over.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from supervisor.run_line import DONE, FAILED, FILE_NAME, RUNNING, STOPPED, RunNumbers

POLL_SECONDS = 1.0
REFRESH_SECONDS = 10.0   # how often the file is written while the stage stays the same
BUSY_SHARE = 10          # after a look that took long, wait this many times as long
CLOCK_SLACK = 1.0
FINISH_SECONDS = 5.0     # how long the end of a run waits for the last numbers
NOTHING_WRITTEN = 3
TESTS = re.compile(r"\d+ of \d+ pass")
_STOPPED_CODES = {None, 0, 130, 143}


class Writer:
    def __init__(self, project: Path, begun: float):
        from supervisor.ui.engine import Engine
        from supervisor.ui.safe_files import RunFiles

        self.state_dir = Path(project) / ".supervisor"
        self.begun = begun
        self._new_engine = lambda: Engine(RunFiles.for_project(Path(project)))
        self.engine = self._new_engine()
        self._waited = False
        self._written: tuple[Any, ...] | None = None
        self._written_at = float("-inf")

    def look(self) -> None:
        """Read what is new and write the file when the stage or the state changed, or after ten seconds."""

        numbers = self.numbers()
        if numbers is None:
            return
        shown, now = (numbers.state, numbers.stages), time.monotonic()
        if shown != self._written or now - self._written_at >= REFRESH_SECONDS:
            if self.write(numbers):
                self._written, self._written_at = shown, now

    def finish(self, exit_code: int | None) -> bool:
        """Write the run's last numbers; False when this ``bello`` never got as far as a run."""

        numbers = self.numbers(over=True, exit_code=exit_code)
        for _ in range(10 if numbers else 0):
            if self.write(numbers):
                return True
            time.sleep(0.05)
        return False

    def numbers(self, *, over: bool = False, exit_code: int | None = None) -> RunNumbers | None:
        from supervisor.ui.engine import TERMINAL
        from supervisor.ui.labels import end_title

        self._read_on()
        if self._waited and self._is_ours():
            # The engine may still hold the beginning of the run before this one: read ours alone.
            self.engine, self._waited = self._new_engine(), False
            self._read_on()
        if not self._is_ours():
            self._waited = True
            return None
        builder = self.engine.builder
        run = builder.run
        view = json.loads(self.engine.stats_view())
        status = run.get("status")
        if status in TERMINAL:
            state = {"complete": DONE, "exited": STOPPED}.get(status, FAILED)
            return RunNumbers.from_view(view, state=state, reason=end_title(status, builder.end_detail).title)
        if not over:
            return RunNumbers.from_view(view, state=RUNNING, tests=self._tests(), paused=status == "paused")
        # Its controller is gone without a last word: the run took until now.
        seconds = time.time() - run["started"] if run.get("started") else None
        return RunNumbers.from_view(view, state=STOPPED if exit_code in _STOPPED_CODES else FAILED, seconds=seconds)

    def _tests(self) -> str:
        """The numbers the map shows at the coder's last test run that had any."""

        builder = self.engine.builder
        for name in reversed(builder.rows):
            node = builder.nodes[name]
            if node.get("a") in {"coder", "revision"} and node.get("k") == "exec":
                for pill in node.get("p") or []:
                    if found := TESTS.search(pill[0]):
                        return found[0]
        return ""

    def _read_on(self) -> None:
        while self.engine.step():
            pass

    def _is_ours(self) -> bool:
        """Whether the folder holds the run this ``bello`` started (or resumed), not the one before it."""

        run, meta = self.engine.builder.run, self.engine.builder.meta_ts
        began = meta if isinstance(meta, (int, float)) else None if run.get("activity") else run.get("started")
        return isinstance(began, (int, float)) and began >= self.begun - CLOCK_SLACK

    def write(self, numbers: RunNumbers) -> bool:
        """Replace the file as a whole: a reader sees the old one or the new one, never a part."""

        from supervisor.filesystem_safety import is_link_or_reparse

        temporary = None
        try:
            if is_link_or_reparse(self.state_dir):
                return False
            fd, temporary = tempfile.mkstemp(prefix=".run_line-", dir=self.state_dir)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump({**numbers.as_json(), "updated": round(time.time(), 3)}, stream, ensure_ascii=False)
            os.replace(temporary, self.state_dir / FILE_NAME)
            return True
        except OSError:  # the run is clearing its folder, or (on Windows) someone reads the file: the next look writes it
            if temporary is not None:
                with contextlib.suppress(OSError):
                    os.unlink(temporary)
            return False


def follow(project: Path, begun: float, source: Any) -> int:
    over = threading.Event()
    told: list[str] = []

    def listen() -> None:
        told.append(source.readline().strip())
        over.set()

    threading.Thread(target=listen, name="bello-run-end", daemon=True).start()
    writer = Writer(project, begun)
    wait = 0.0
    while not over.wait(wait):
        started = time.monotonic()
        try:
            writer.look()
        except Exception:  # noqa: BLE001 - like the map: a record it cannot read must not end it
            pass
        wait = max(POLL_SECONDS, BUSY_SHARE * (time.monotonic() - started))
    code = told[0]
    return 0 if writer.finish(int(code) if code.isdigit() else None) else NOTHING_WRITTEN


# ---- the run's side: start it, end it. Nothing here may stop or fail a run.


def start_with_run(project: Path) -> subprocess.Popen | None:
    """Start the writer beside a run; None when it could not start. Nothing waits for it.

    It starts outside the project folder and with ``-P``, so nothing in the project can be imported in its place.
    """

    try:
        command = [sys.executable, "-P", "-m", "supervisor.run_line_writer", str(Path(project).resolve()), repr(time.time())]
        return subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                cwd=tempfile.gettempdir(), start_new_session=(os.name != "nt"))
    except Exception:  # noqa: BLE001 - whatever goes wrong costs the line, never the run
        return None


def end_with_run(process: subprocess.Popen | None, exit_code: Any) -> bool:
    """Let the writer put down the last numbers; True when the file now holds this run's end."""

    if process is None:
        return False
    try:
        process.communicate(b"%d\n" % exit_code if isinstance(exit_code, int) else b"", timeout=FINISH_SECONDS)
        return process.returncode == 0
    except Exception:  # noqa: BLE001
        with contextlib.suppress(Exception):
            process.kill()
            process.communicate(timeout=1)
        return False


def main(arguments: list[str]) -> int:
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C ends the run, and the run's end ends this
    return follow(Path(arguments[0]), float(arguments[1]), sys.stdin)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
