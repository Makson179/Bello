"""The card of a run in the conversation of the Codex app: a small MCP server over stdio, started by the Bello plugin.

The app draws ``run_card.html`` in the chat (MCP Apps) and the page asks this server for the numbers a run keeps in
``.supervisor/run_line.json`` (``supervisor.run_line``), and whether the saver that a finished run names is on in the
project's saved settings. It asks no model and starts nothing by itself. Only a person's press on the card runs one of
the two ``COMMANDS``. The coder can write into both files: their texts are only ever shown, and never decide what runs.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, BinaryIO, Callable

from supervisor import __version__, run_line
from supervisor.filesystem_safety import is_link_or_reparse
from supervisor.run_line import DONE, RUNNING, RunNumbers

PAGE = Path(__file__).with_name("run_card.html")
PAGE_TYPE = "text/html;profile=mcp-app"
PAGE_ADDRESS = "ui://bello/run-card"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
LOST_SECONDS = 60.0   # a run writes its numbers every ten seconds: older ones belong to a run that is gone
OWN_SECONDS = 120.0   # how long an end waits for a card of its own: the agent looks at a run only now and then
SAVE_SECONDS = 180.0  # saving a setting looks at the live model catalog
MAP_SECONDS = 15.0
SETTINGS_LIMIT = 2 * 1024 * 1024

# All that a press can start: -P, so that nothing in a project is imported in its place.
COMMANDS = {
    "settings": (sys.executable, "-P", "-m", "supervisor.main", "config", "--apply", "-"),
    "map": (sys.executable, "-P", "-m", "supervisor.ui.cli", "--no-open", "--announce-json"),
}


@dataclass(frozen=True)
class Saver:
    label: str
    does: str
    price: str    # in quality
    setting: str  # the section of the saved settings with its "enabled"


# By the name a run gives them.
SAVERS = {"log distiller": Saver("Log distiller", "shorter test logs", "score 1.3 to 1.7 points lower in our tests", "log_distiller")}


class Refused(Exception):
    """What a tool answers instead of a result."""


# ---- what the card shows


def project_folder(value: Any) -> Path:
    """The project of a call: an absolute path to a folder with a ``.supervisor`` folder of its own."""

    try:
        path = Path(value)
        if not path.is_absolute():
            raise Refused("Give the absolute path of the project folder.")
        state = path / ".supervisor"
        if state.is_dir() and not is_link_or_reparse(state):
            return path
    except (OSError, TypeError, ValueError):
        pass
    raise Refused("There is no Bello run in this folder: it has no .supervisor folder.")


def numbers_of(project: Path) -> RunNumbers | None:
    try:
        run = run_line.read(project)
    except RecursionError:  # brackets in brackets in brackets
        return None
    return replace(run, saving=None) if run and run.saving and not 1 <= run.saving.percent <= 100 else run


def named_saver(run: RunNumbers | None) -> Saver | None:
    """The saver that was off in this run, if it is one of ours and the run says how much it would have saved."""

    if run is None or run.state != DONE or run.saver is None or not 1 <= run.saver.percent <= 99:
        return None
    return SAVERS.get(run.saver.name)


def is_on(project: Path, saver: Saver) -> bool:
    """Whether the project's saved settings have the saver on, whoever saved them. Anything unexpected counts as off."""

    from supervisor.ui.safe_files import read_regular_file

    try:
        raw, _ = read_regular_file(project / ".supervisor" / "config.json", limit=SETTINGS_LIMIT)
        return json.loads(raw)[saver.setting]["enabled"] is True
    except (OSError, ValueError, LookupError, TypeError, RecursionError):  # UnsafePath, for a link, is a ValueError
        return False


def card(project: Path) -> dict[str, Any]:
    """The run's present numbers in the card's words. ``text`` is the same for clients that draw no cards, and what the
    agent learns: how far the run is, or what it saved and what its checks found."""

    run = numbers_of(project)
    if run is None:
        return _card(project, "none", "No Bello run to show in this project.", "No Bello run to show in this project")
    silence = time.time() - run.updated
    if run.state == RUNNING and silence > LOST_SECONDS:
        said = "The run may have ended without a last word."
        return _card(project, "lost", f"{run_line.line(run)}\nNo news for {run_line.duration(silence)}. {said}",
                     "No news from Bello", f"for {run_line.duration(silence)}", said)
    said, line = run_line.said(run), {"seconds": run.seconds, "stretches": [asdict(stretch) for stretch in run.stretches]}
    if run.state == RUNNING:
        return _card(project, run.doing if run.doing == run_line.PAUSED else RUNNING, run_line.line(run), *said, **line)
    text = "\n".join(run_line.summary(run))
    if run.state != DONE:
        return _card(project, run.state, text, *said, **line)
    steps, named, saver = [asdict(step) for step in run.steps], named_saver(run), None
    if named and any(step["name"] == "next run" for step in steps):
        on = is_on(project, named)
        saver = {"text": f"{named.label}: about {run.saver.percent}% less next time", "does": named.does, "price": named.price,
                 "on": on, "note": f"{named.label} on from the next run." if on else ""}
    else:
        steps = [step for step in steps if step["name"] != "next run"]
    return _card(project, DONE, text, *said, steps=steps, saver=saver, against=run.saving.against if run.saving else "", **line)


def _card(project: Path, state: str, text: str, head: str, time: str = "", sentence: str = "", **drawn: Any) -> dict[str, Any]:
    return {"project": str(project), "state": state, "text": text, "head": head, "time": time, "sentence": sentence,
            "seconds": 0.0, "stretches": [], "steps": [], "against": "", "saver": None, **drawn}


# ---- what a press does


def turn_saver(project: Path, on: Any) -> dict[str, Any]:
    """Save the named saver's switch, as ``bello config --apply`` does: it holds for all runs of the project from now on.

    The answer is the card again, with the switch as it is saved now.
    """

    named = named_saver(numbers_of(project))
    if named is None or not isinstance(on, bool):
        raise Refused("This run names no saver.")
    try:
        done = subprocess.run(COMMANDS["settings"], input=json.dumps({named.setting: {"enabled": on}}), cwd=project,
                              capture_output=True, encoding="utf-8", errors="replace", timeout=SAVE_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        raise Refused("Not saved: bello did not answer. Try it in a terminal: bello config") from None
    if done.returncode:
        why = [line.partition("] ")[2] for line in done.stdout.splitlines() if line.startswith("- error [")]
        if not why:
            raise Refused("Not saved: bello config gave an error. Try it in a terminal: bello config")
        title, _, message = why[0].partition(": ")
        raise Refused(f"Not saved: {title}. {message[:1].upper()}{message[1:]}"[:300].rstrip())
    return card(project)


class Maps:
    """The run maps opened from cards: one for a project, and none outlives this server."""

    def __init__(self) -> None:
        self._open: dict[Path, tuple[subprocess.Popen, str]] = {}
        self._lock = threading.Lock()

    def show(self, project: Path) -> dict[str, Any]:
        from supervisor.ui.cli import browser_unavailable, open_in_browser

        if browser_unavailable():
            raise Refused("There is no browser to open the map in. In the project's folder: bello ui")
        with self._lock:
            process, link = self._open.get(project, (None, ""))
            if process is None or process.poll() is not None:
                process, link = self._start(project)
                self._open[project] = process, link
        open_in_browser(link)
        return {"text": "The run map is open in the browser."}

    @staticmethod
    def _start(project: Path) -> tuple[subprocess.Popen, str]:
        process = None
        try:
            process = subprocess.Popen(
                [*COMMANDS["map"], "--exit-with-parent", str(os.getpid()), "--", str(project)], stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=tempfile.gettempdir(), start_new_session=os.name != "nt")
            late = threading.Timer(MAP_SECONDS, process.kill)
            late.start()
            said = process.stdout.readline()
            late.cancel()
            return process, str(json.loads(said)["url"])
        except (OSError, ValueError, KeyError, TypeError):
            if process is not None:
                process.kill()
                process.wait()
            raise Refused("The map did not start. In the project's folder: bello ui") from None


# ---- the server


def _page() -> str:
    return PAGE.read_text(encoding="utf-8")


def _tool(name: str, title: str, description: str, *, by: str, page: str = "", reads: bool = True,
          more: dict[str, Any] | None = None) -> dict[str, Any]:
    takes = {"project": {"type": "string", "description": "Absolute path of the project folder"}, **(more or {})}
    return {"name": name, "title": title, "description": description,
            "inputSchema": {"type": "object", "properties": takes, "required": list(takes), "additionalProperties": False},
            "annotations": {"readOnlyHint": reads, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
            "_meta": {"ui": {**({"resourceUri": page} if page else {}), "visibility": [by]}}}


class Server:
    def __init__(self, answers: BinaryIO):
        self._answers = answers
        self._writing = threading.Lock()
        # Apps keep a page by its address, so a new page gets a new one. Cards of older conversations ask for theirs.
        self.page = f"{PAGE_ADDRESS}/{hashlib.sha256(_page().encode()).hexdigest()[:12]}.html"
        self.tools: dict[str, tuple[dict[str, Any], Callable[[Path, dict[str, Any]], dict[str, Any]]]] = {}
        self._ends: set[tuple[Path, float]] = set()  # those with a card of their own
        maps = Maps()
        for tool, act in (
            (_tool("show_run", "Show the Bello run", "Show the card of a project's Bello run in the conversation: how far it "
                   "is, or what it saved and what its checks found. The card follows the run by itself. Call this tool once when "
                   "the run goes on and once when it has ended, directly, never from inside another tool or a script, or no card "
                   "appears.", by="model", page=self.page), lambda project, given: self._show(project)),
            (_tool("run_numbers", "The run's present numbers", "For the card.", by="app"), lambda project, given: self._numbers(project)),
            (_tool("turn_saver", "Turn the named saver on or off from the next run", "For the card's switch, after a press.",
                   by="app", reads=False, more={"on": {"type": "boolean"}}), lambda project, given: turn_saver(project, given.get("on"))),
            (_tool("open_map", "Open the run map in the browser", "For the card's button, after a press.", by="app", reads=False),
             lambda project, given: maps.show(project)),
        ):
            self.tools[tool["name"]] = tool, act

    def _show(self, project: Path) -> dict[str, Any]:
        run = numbers_of(project)
        if run and run.state != RUNNING:
            self._ends.add((project, run.updated))
        return card(project)

    def _numbers(self, project: Path) -> dict[str, Any]:
        """For a card that is there already: also whether the run's end has a card of its own, or can still get one."""

        run = numbers_of(project)
        ended = run is not None and run.state != RUNNING
        return {**card(project), "told": ended and ((project, run.updated) in self._ends or time.time() - run.updated < OWN_SECONDS)}

    def take(self, line: bytes) -> None:
        """Answer one message; what a press starts takes its time in a thread of its own."""

        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            return self._send(None, error=(-32700, "not JSON"))
        if not isinstance(message, dict) or not isinstance(message.get("method"), str):
            return self._send(None, error=(-32600, "not a request"))
        if "id" not in message:
            return None  # a notification
        given = message.get("params")
        given = given if isinstance(given, dict) else {}
        if message["method"] != "tools/call":
            return self._answer(message["id"], message["method"], given)
        tool, act = self.tools.get(str(given.get("name")), (None, None))
        if tool is None:
            return self._send(message["id"], error=(-32602, "no such tool"))
        if tool["annotations"]["readOnlyHint"]:
            return self._call(message["id"], act, given)
        threading.Thread(target=self._call, args=(message["id"], act, given), name="bello-card-press", daemon=True).start()

    def _answer(self, number: Any, method: str, given: dict[str, Any]) -> None:
        if method == "initialize":
            wanted = given.get("protocolVersion")
            return self._send(number, {"protocolVersion": wanted if wanted in PROTOCOLS else PROTOCOLS[0],
                                       "capabilities": {"tools": {}, "resources": {}},
                                       "serverInfo": {"name": "bello", "title": "Bello", "version": __version__}})
        if method == "ping":
            return self._send(number, {})
        if method == "tools/list":
            return self._send(number, {"tools": [tool for tool, _ in self.tools.values()]})
        page = {"uri": self.page, "name": "run_card", "title": "The card of a Bello run", "mimeType": PAGE_TYPE}
        if method == "resources/list":
            return self._send(number, {"resources": [page]})
        if method == "resources/templates/list":
            return self._send(number, {"resourceTemplates": []})
        if method == "resources/read":
            wanted = given.get("uri")
            if not isinstance(wanted, str) or not wanted.startswith(f"{PAGE_ADDRESS}/"):
                return self._send(number, error=(-32002, "no such resource"))
            # The page needs nothing from the network, and it draws its own border.
            look = {"csp": {"connectDomains": [], "resourceDomains": []}, "prefersBorder": False}
            return self._send(number, {"contents": [{"uri": wanted, "mimeType": PAGE_TYPE, "text": _page(), "_meta": {"ui": look}}]})
        return self._send(number, error=(-32601, "no such method"))

    def _call(self, number: Any, act: Callable[[Path, dict[str, Any]], dict[str, Any]], given: dict[str, Any]) -> None:
        arguments = given.get("arguments")
        arguments = arguments if isinstance(arguments, dict) else {}
        try:
            result = act(project_folder(arguments.get("project")), arguments)
        except Refused as no:
            return self._send(number, {"content": [{"type": "text", "text": str(no)}], "isError": True})
        except Exception:  # noqa: BLE001 - one card's trouble must not end the others
            return self._send(number, {"content": [{"type": "text", "text": "The run could not be read."}], "isError": True})
        self._send(number, {"content": [{"type": "text", "text": result["text"]}], "structuredContent": result})

    def _send(self, number: Any, result: dict[str, Any] | None = None, *, error: tuple[int, str] | None = None) -> None:
        said = {"error": {"code": error[0], "message": error[1]}} if error else {"result": result}
        with self._writing:
            self._answers.write(json.dumps({"jsonrpc": "2.0", "id": number, **said}).encode() + b"\n")
            self._answers.flush()


def serve(requests: BinaryIO, answers: BinaryIO) -> None:
    """Answer until the app closes the pipe."""

    server = Server(answers)
    try:
        for line in requests:
            if line.strip():
                server.take(line)
    except (BrokenPipeError, KeyboardInterrupt):
        pass
