"""The run's line and summary in Bello's own terminal, as a terminal shows them. All numbers are made up."""
from __future__ import annotations

import asyncio
import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

import supervisor.tui as tui_module
from supervisor.run_line import read
from supervisor.tui import Screen, TerminalTUI, print_run_summary, report
from tests.test_run_line import ended, put, running

CODING = [{"name": "Coding", "t": 0.0}]


class Terminal(io.StringIO):
    """A small terminal: what is written ends up in ``rows``, with the cursor at ``row``/``column``."""

    encoding = "utf-8"

    def __init__(self, columns: int = 80, height: int = 6, *, tty: bool = True):
        super().__init__()
        self.columns, self.height, self.tty = columns, height, tty
        self.rows, self.row, self.column, self.saved = [""], 0, 0, (0, 0)

    def isatty(self) -> bool:
        return self.tty

    def fileno(self) -> int:
        return 1

    def write(self, text: str) -> int:
        super().write(text)
        for part in re.findall(r"\x1b\[[0-9;]*[A-Za-z]|\x1b[78]|\r|\n|[^\x1b\r\n]+", text):
            if part == "\n":
                self.row, self.column = self.row + 1, 0
                self.rows += [""] * (self.row + 1 - len(self.rows))
            elif part == "\r":
                self.column = 0
            elif part == "\x1b7":
                self.saved = (self.row, self.column)
            elif part == "\x1b8":
                self.row, self.column = self.saved
            elif part == "\x1b[J":
                self.rows[self.row:] = [self.rows[self.row][:self.column]]
            elif part == "\x1b[1A":
                self.row -= 1
            elif part == "\x1b[1B":
                self.row = min(self.row + 1, len(self.rows) - 1)
            elif part.startswith("\x1b"):
                assert part.endswith("m"), part
            else:
                assert self.column + len(part) < self.columns or not part.startswith("bello"), "the live line fills the row"
                old = self.rows[self.row].ljust(self.column)
                self.rows[self.row] = old[:self.column] + part + old[self.column + len(part):]
                self.column += len(part)
        return len(text)

    def typed(self, text: str) -> None:
        """What the person types is echoed by the terminal, not by Bello."""
        self.write(text)


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch):
    for name in ("CI", "NO_COLOR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr(tui_module, "LINE_SECONDS", 0.01)
    # On Windows Bello asks the real console whether it can draw, and a test run may have none.
    monkeypatch.setattr(tui_module, "_console_draws", lambda: True)

    def use(**options) -> Terminal:
        screen = Terminal(**options)
        monkeypatch.setattr(tui_module.sys, "stdout", screen)
        monkeypatch.setattr(tui_module.os, "get_terminal_size", lambda fd: os.terminal_size((screen.columns, screen.height)))
        return screen

    return use


def tell(project: Path, numbers, *, updated: float | None = None) -> None:
    put(project, {**numbers.as_json(), "updated": time.time() if updated is None else updated})


async def eventually(check) -> None:
    for _ in range(300):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it never happened")


class Following:
    """A terminal log with its live line, without a standard input."""

    def __init__(self, project: Path):
        self.tui = TerminalTUI(project)

    async def __aenter__(self) -> TerminalTUI:
        self.tui._start_daemon_reader = lambda: None
        self.tui._running = True
        self.tui._line_task = asyncio.create_task(self.tui._follow_run(self.tui._project))
        return self.tui

    async def __aexit__(self, *_error) -> None:
        await self.tui.stop()


async def test_the_line_stays_under_the_log(tmp_path: Path, terminal) -> None:
    screen = terminal()
    async with Following(tmp_path) as tui:
        tui.render("TOOL", "before there are numbers")
        tell(tmp_path, running())
        await eventually(lambda: "bello" in screen.rows[-1])
        tui.render("TOOL", "command completed: one")
        tui.render("TOOL", "command completed: two\nin two rows")
        assert screen.rows == ["[TOOL] before there are numbers", "[TOOL] command completed: one", "[TOOL] command completed: two", "in two rows",
                               "", "bello  code ✓  review ✓  fixes ●  34 min  saved 33%"]
        assert (screen.row, screen.column) == (4, 0)
        assert "\x1b[32msaved 33%\x1b[0m" in screen.getvalue()
    assert screen.rows == ["[TOOL] before there are numbers", "[TOOL] command completed: one", "[TOOL] command completed: two", "in two rows", ""]


async def test_typing_survives_a_new_line_and_enter_moves_it_down(tmp_path: Path, terminal) -> None:
    screen = terminal()
    async with Following(tmp_path) as tui:
        tell(tmp_path, running(stages=CODING))
        await eventually(lambda: "code ●" in screen.rows[-1])
        screen.typed("please also")
        tell(tmp_path, running())
        await eventually(lambda: "fixes ●" in screen.rows[-1])
        assert screen.rows == ["please also", "bello  code ✓  review ✓  fixes ●  34 min  saved 33%"]
        screen.typed(" test it\n")
        tui._enqueue_input_line("please also test it\n")
        assert screen.rows == ["please also test it", "", "bello  code ✓  review ✓  fixes ●  34 min  saved 33%"]
        assert tui.input_queue.get_nowait().text == "please also test it"


async def test_nothing_is_drawn_while_nothing_changes(tmp_path: Path, terminal) -> None:
    screen = terminal()
    async with Following(tmp_path):
        tell(tmp_path, running())
        await eventually(lambda: "bello" in screen.rows[-1])
        written = screen.getvalue()
        for _ in range(5):
            tell(tmp_path, running())
            await asyncio.sleep(0.02)
        assert screen.getvalue() == written


async def test_the_line_goes_when_the_run_ends_or_its_numbers_stop(tmp_path: Path, terminal) -> None:
    screen = terminal()
    async with Following(tmp_path):
        for last in (lambda: tell(tmp_path, ended()), lambda: tell(tmp_path, running(), updated=time.time() - 300),
                     lambda: put(tmp_path, "{")):
            tell(tmp_path, running())
            await eventually(lambda: "bello" in screen.rows[-1])
            last()
            await eventually(lambda: screen.rows == [""])


async def test_a_narrow_terminal_gets_a_shorter_line(tmp_path: Path, terminal) -> None:
    screen = terminal(columns=40)
    async with Following(tmp_path):
        tell(tmp_path, running())
        await eventually(lambda: "bello" in screen.rows[-1])
        assert screen.rows[-1] == "bello  fixes ●  34 min  saved 33%"
        screen.columns = 20
        await eventually(lambda: screen.rows[-1] == "fixes ●  34 min")


@pytest.mark.parametrize("why", ["piped", "CI", "dumb"])
async def test_elsewhere_the_line_is_printed_once_per_stage(tmp_path: Path, terminal, monkeypatch, why: str) -> None:
    screen = terminal(tty=why != "piped")
    if why == "CI":
        monkeypatch.setenv("CI", "true")
    if why == "dumb":
        monkeypatch.setenv("TERM", "dumb")
    async with Following(tmp_path) as tui:
        tell(tmp_path, running(stages=CODING))
        await eventually(lambda: "code ●" in screen.getvalue())
        for minutes in (35, 36):
            tell(tmp_path, running(stages=CODING, now=minutes * 60.0))
            await asyncio.sleep(0.03)
        tui.render("TOOL", "command completed: one")
        tell(tmp_path, running())
        await eventually(lambda: "fixes ●" in screen.getvalue())
    assert screen.getvalue() == ("bello  code ●  34 min  saved 33%\n[TOOL] command completed: one\n"
                                 "bello  code ✓  review ✓  fixes ●  34 min  saved 33%\n")


async def test_the_run_goes_on_when_the_line_cannot_be_drawn(tmp_path: Path, terminal, monkeypatch) -> None:
    screen = terminal()
    tell(tmp_path, running())
    monkeypatch.setattr(tui_module.run_line, "line", lambda *_args, **_options: 1 / 0)
    async with Following(tmp_path) as tui:
        await asyncio.sleep(0.05)
        tui.render("TOOL", "command completed: one")
        assert not tui._line_task.done()
    assert screen.rows == ["[TOOL] command completed: one", ""]


def test_a_log_without_a_project_has_no_line(terminal) -> None:
    screen = terminal()
    TerminalTUI().render("[TOOL]", "command completed: one")
    assert screen.getvalue() == "[TOOL] command completed: one\n"


@pytest.mark.skipif(os.name != "nt", reason="the console of Windows")
def test_a_console_of_windows_takes_the_line(tmp_path: Path) -> None:
    """Asked in a process with a console of its own: the one of the test run may be a pipe."""

    told = tmp_path / "told.json"
    code = ("import json, sys; from pathlib import Path; from supervisor.tui import Screen; out = sys.stdout; "
            "console = out is not None and out.isatty(); "
            "Path(sys.argv[1]).write_text(json.dumps([console, console and Screen.of(out).live]), encoding='utf-8')")
    subprocess.run([sys.executable, "-c", code, str(told)], check=True, timeout=60, cwd=Path(tui_module.__file__).parents[1],
                   env={name: value for name, value in os.environ.items() if name not in {"CI", "TERM"}},
                   creationflags=subprocess.CREATE_NEW_CONSOLE)
    console, live = json.loads(told.read_text("utf-8"))
    if not console:
        pytest.skip("no console here")
    assert live


# ---- the end


def test_the_summary_takes_the_place_of_a_line_left_behind(tmp_path: Path, terminal) -> None:
    screen = terminal()
    screen.write("[TOOL] last\n\nbello  code ●  34 min\x1b[1A\r")
    tell(tmp_path, ended())
    print_run_summary(tmp_path)
    assert screen.rows[:5] == ["[TOOL] last", "", "bello  done in 47 min. Review found 2 problems, both fixed.", "", "saved 33%"]
    assert screen.rows[-2:] == ["See the whole run: bello ui", ""]
    assert "\x1b[1;32msaved 33%" in screen.getvalue()


def test_the_summary_is_plain_text_when_piped_or_without_colour(tmp_path: Path, terminal, monkeypatch) -> None:
    tell(tmp_path, ended())
    screen = terminal(tty=False)
    print_run_summary(tmp_path)
    assert screen.getvalue() == "\n" + "\n".join(json.loads((tmp_path / ".supervisor" / "run_line.json").read_text("utf-8"))["summary"]) + "\n"
    monkeypatch.setenv("NO_COLOR", "1")
    screen = terminal()
    print_run_summary(tmp_path)
    assert "m" not in "".join(re.findall(r"\x1b\[[0-9;]*([A-Za-z])", screen.getvalue()))


def test_no_summary_without_an_end(tmp_path: Path, terminal) -> None:
    screen = terminal()
    print_run_summary(tmp_path)
    tell(tmp_path, running())
    print_run_summary(tmp_path)
    assert read(tmp_path) is not None and screen.getvalue() == ""


def test_an_output_without_the_marks_gets_plain_letters(tmp_path: Path, terminal) -> None:
    screen = terminal(tty=False)
    screen.encoding = "cp1252"
    tell(tmp_path, ended())
    print_run_summary(tmp_path)
    assert "all on Opus 5.5  ########################  $8.80" in screen.getvalue()
    screen.getvalue().encode("cp1252")
    assert Screen.of(screen).ascii_only


def test_a_message_of_the_guardian_is_a_plain_line(terminal) -> None:
    screen = terminal(tty=False)
    report("Bello recovery stopped: a reason.")
    assert screen.getvalue() == "Bello recovery stopped: a reason.\n"
