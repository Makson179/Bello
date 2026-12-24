from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from supervisor import run_line

LINE_SECONDS = 1.0    # how often the run's numbers are looked at; the line is drawn only when it changed
STALE_SECONDS = 60.0  # numbers this old are no longer the run's
CLEAR = "\r\x1b[J"    # this row and everything below it


@dataclass(frozen=True)
class UserCommand:
    text: str


@dataclass(frozen=True)
class Screen:
    """What the terminal behind an output can do."""

    live: bool        # rows can be cleared and drawn again
    colour: bool
    ascii_only: bool  # its encoding has no check marks and blocks

    @classmethod
    def of(cls, stream: Any, environ: Mapping[str, str] | None = None) -> "Screen":
        environ = os.environ if environ is None else environ
        try:
            live = (bool(stream.isatty()) and environ.get("TERM") != "dumb"
                    and environ.get("CI", "").strip().lower() in {"", "0", "false", "no", "off"} and _console_draws())
        except (AttributeError, OSError, ValueError):
            live = False
        try:
            "".join(run_line.MARKS.values()).encode(getattr(stream, "encoding", None) or "utf-8")
            ascii_only = False
        except (LookupError, UnicodeError):
            ascii_only = True
        return cls(live=live, colour=live and not environ.get("NO_COLOR"), ascii_only=ascii_only)

    def options(self, stream: Any) -> dict[str, Any]:
        """How the texts of ``run_line`` should come out here."""

        width = None
        if self.live:
            with contextlib.suppress(AttributeError, OSError, ValueError):
                # The last column stays free: some terminals start a new row when it is filled.
                width = os.get_terminal_size(stream.fileno()).columns - 1
        return {"width": width if width is None or width > 0 else None, "colour": self.colour, "ascii_only": self.ascii_only}


def _console_draws() -> bool:
    """A Windows console takes the control sequences only once asked to; an old one cannot."""

    if os.name != "nt":
        return True
    try:  # pragma: no cover - Windows only
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetStdHandle.restype = wintypes.HANDLE
        handle, mode = wintypes.HANDLE(kernel32.GetStdHandle(-11)), wintypes.DWORD()
        # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        return bool(kernel32.GetConsoleMode(handle, ctypes.byref(mode)) and kernel32.SetConsoleMode(handle, mode.value | 4))
    except Exception:  # noqa: BLE001  # pragma: no cover
        return False


def report(message: str) -> None:
    """Print a line about a run whose controller is gone, over the live line it may have left behind."""

    print(f"{CLEAR if Screen.of(sys.stdout).live else ''}{message}", flush=True)


def print_run_summary(project: Path) -> None:
    """The last words of a run that has ended; never an error."""

    with contextlib.suppress(Exception):
        run = run_line.read(project)
        if run is not None and run.state != run_line.RUNNING:
            screen = Screen.of(sys.stdout)
            report("\n" + "\n".join(run_line.summary(run, **screen.options(sys.stdout))))


class TerminalTUI:
    """Bello's plain log, the commands typed into it and, with a project, the run's live line under it.

    On a real terminal the last row is the live line and the row above it is where the person types. Everywhere else the
    line is printed like any other whenever the run enters a new stage.
    """

    def __init__(self, project: Path | None = None):
        self._project = project
        self._line = ""  # the live line now on the screen
        self._line_task: asyncio.Task[None] | None = None
        self._screen = Screen(live=False, colour=False, ascii_only=False)
        self._output = threading.Lock()
        self.input_queue: asyncio.Queue[UserCommand] = asyncio.Queue()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._reader_registered = False
        self._reader_thread: threading.Thread | None = None
        self._reader_stop = threading.Event()
        self._running = False

    async def start(self) -> None:
        self._running = True
        self._loop = asyncio.get_running_loop()
        try:
            self._loop.add_reader(sys.stdin.fileno(), self._on_stdin_ready)
            self._reader_registered = True
        except (NotImplementedError, OSError, ValueError):
            self._start_daemon_reader()
        if self._project is not None and self._line_task is None:
            self._line_task = asyncio.create_task(self._follow_run(self._project), name="bello-live-line")

    async def stop(self) -> None:
        self._running = False
        if self._line_task is not None:
            self._line_task.cancel()
            self._line_task = None
            with contextlib.suppress(Exception):
                self._show_line("")
        if self._reader_registered and self._loop is not None:
            with contextlib.suppress(Exception):
                self._loop.remove_reader(sys.stdin.fileno())
            self._reader_registered = False
        # ``readline`` cannot be interrupted portably.  The fallback thread is
        # deliberately daemonized and never belongs to asyncio's default
        # executor, so a blocked Windows console read cannot make
        # ``loop.shutdown_default_executor()`` hang during Bello shutdown.
        self._reader_stop.set()

    def render(self, lane: str, message: str, *, payload: dict[str, Any] | None = None) -> None:
        prefix = lane if lane.startswith("[") else f"[{lane}]"
        with self._output:
            if self._line:
                print(f"{CLEAR}{prefix} {message}\n{self._under(self._line)}", end="", flush=True)
            else:
                print(f"{prefix} {message}", flush=True)

    def status(self, message: str) -> None:
        self.render("SYSTEM", message)

    # ---- the live line
    async def _follow_run(self, project: Path) -> None:
        self._screen = Screen.of(sys.stdout)
        stages: Any = None
        while True:
            with contextlib.suppress(Exception):  # whatever goes wrong here costs the line, never the run
                run = run_line.read(project)
                if run is not None and (run.state != run_line.RUNNING or time.time() - run.updated > STALE_SECONDS):
                    run = None
                if self._screen.live:
                    self._show_line(run_line.line(run, **self._screen.options(sys.stdout)) if run else "")
                elif run is not None and run.stages != stages:
                    stages = run.stages
                    with self._output:
                        print(run_line.line(run, ascii_only=self._screen.ascii_only), flush=True)
            await asyncio.sleep(LINE_SECONDS)

    @staticmethod
    def _under(line: str) -> str:
        """Draw *line* one row below the cursor, which stays where it is: that is where the person types."""

        return f"\n{line}\x1b[1A\r"

    def _show_line(self, line: str) -> None:
        if line == self._line:
            return
        with self._output:
            if not self._line or not line:
                text = CLEAR + (self._under(line) if line else "")
            else:  # only the row below, so what has been typed so far stays
                text = f"\x1b7\x1b[1B{CLEAR}{line}\x1b8"
            self._line = line
            print(text, end="", flush=True)

    def _start_daemon_reader(self) -> None:
        stop_event = threading.Event()
        self._reader_stop = stop_event

        def read_lines() -> None:
            while not stop_event.is_set():
                try:
                    line = sys.stdin.readline()
                except (EOFError, OSError, ValueError):
                    return
                if line == "":
                    return
                loop = self._loop
                if loop is None or stop_event.is_set():
                    return
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(self._enqueue_input_line, line)

        self._reader_thread = threading.Thread(
            target=read_lines,
            name="bello-terminal-input",
            daemon=True,
        )
        self._reader_thread.start()

    def _enqueue_input_line(self, line: str) -> None:
        if self._running:
            self.input_queue.put_nowait(UserCommand(text=line.rstrip("\r\n")))
            if self._line:
                # Enter has moved the cursor onto the live line: draw it again under a free row.
                line, self._line = self._line, ""
                self._show_line(line)

    def _on_stdin_ready(self) -> None:
        try:
            line = sys.stdin.readline()
        except (EOFError, OSError, ValueError):
            line = ""
        if line == "":
            if self._reader_registered and self._loop is not None:
                with contextlib.suppress(Exception):
                    self._loop.remove_reader(sys.stdin.fileno())
                self._reader_registered = False
            return
        self._enqueue_input_line(line)
