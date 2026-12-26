"""``bello plugin install``: add the Bello plugin to every coding agent found on this computer.

Each agent installs it with its own commands, as its documentation gives them:

* Codex: ``codex plugin marketplace add AlexeyKulaev/Bello-codex-marketplace --ref main``,
  then ``codex plugin add bello@bello-marketplace``;
* Claude Code: ``claude plugin marketplace add Makson179/Bello`` (this repository's
  ``.claude-plugin/marketplace.json``), then ``claude plugin install bello@bello-marketplace``.

An agent is found on PATH. On macOS, without a ``codex`` there, the one inside the ChatGPT
desktop app, which brings Codex, does it: both use the same configuration folder.

An agent that is not found is skipped; one that fails does not stop the others. The
plugin step runs even when adding the marketplace fails, since the marketplace may be
there already; the plugin step decides whether the agent got the plugin.

``bello doctor`` offers the same for the agents that do not have the plugin yet.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

from supervisor.executables import resolve_trusted_executable

# One step may clone a marketplace repository.
STEP_TIMEOUT_SECONDS = 300
_DETAIL_LINES = 3


@dataclass(frozen=True)
class Agent:
    name: str
    command: str
    marketplace: tuple[str, ...]
    plugin: tuple[str, ...]
    # Its program inside its macOS desktop app, below the folder that holds the app.
    app_program: str = ""


AGENTS = (
    Agent("Codex", "codex",
          ("plugin", "marketplace", "add", "AlexeyKulaev/Bello-codex-marketplace", "--ref", "main"),
          ("plugin", "add", "bello@bello-marketplace"),
          "ChatGPT.app/Contents/Resources/codex-cli/bin/codex"),
    Agent("Claude Code", "claude",
          ("plugin", "marketplace", "add", "Makson179/Bello"),
          ("plugin", "install", "bello@bello-marketplace")),
)


@dataclass
class AgentResult:
    agent: str
    status: str  # installed | skipped | failed | would run
    detail: str = ""
    commands: list[str] = field(default_factory=list)


Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


def _run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(argv), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=STEP_TIMEOUT_SECONDS, check=False)


def _shown(command: str, step: Sequence[str]) -> str:
    return " ".join([command, *step])


def _last_lines(result: subprocess.CompletedProcess[str]) -> str:
    text = "\n".join(part for part in (result.stderr, result.stdout) if part)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return " | ".join(lines[-_DETAIL_LINES:]) or f"exit code {result.returncode}"


def _step(runner: Runner, argv: Sequence[str]) -> tuple[bool, str]:
    try:
        result = runner(argv)
    except subprocess.TimeoutExpired:
        return False, f"no answer within {STEP_TIMEOUT_SECONDS} s"
    except OSError as exc:
        return False, str(exc)
    return result.returncode == 0, "" if result.returncode == 0 else _last_lines(result)


def _app_folders() -> tuple[Path, ...]:
    """Where desktop apps are installed. Only macOS: Bello knows no such place for Codex on Windows."""
    return (Path("/Applications"), Path.home() / "Applications") if sys.platform == "darwin" else ()


def app_executable(agent: Agent) -> str | None:
    """The agent's program inside its desktop app, checked like a program on PATH."""
    if not agent.app_program:
        return None
    programs = (resolve_trusted_executable(str(folder / agent.app_program)) for folder in _app_folders())
    return next(filter(None, programs), None)


def has_plugin(agent: Agent) -> bool:
    """Whether the agent has the Bello plugin already, read from its configuration folder without starting it."""
    from supervisor.runtime.bello_plugin import claude_code_has_bello_plugin, find_bello_plugin

    if agent.command == "claude":
        configured = os.environ.get("CLAUDE_CONFIG_DIR")
        return claude_code_has_bello_plugin(Path(configured).expanduser() if configured else Path.home() / ".claude")
    from supervisor.appserver import _codex_home_from_environment

    return bool(find_bello_plugin(_codex_home_from_environment(os.environ)).ids)


def install_plugins(*, agents: Sequence[Agent] = AGENTS, which: Callable[[str], str | None] = shutil.which,
                    runner: Runner = _run, dry_run: bool = False) -> list[AgentResult]:
    results: list[AgentResult] = []
    for agent in agents:
        command, executable = agent.command, which(agent.command)
        if executable is None and (executable := app_executable(agent)):
            command = shlex.quote(executable)  # the short name would not run in the user's terminal
        commands = [_shown(command, agent.marketplace), _shown(command, agent.plugin)]
        if executable is None:
            results.append(AgentResult(agent.name, "skipped", f"`{agent.command}` is not on PATH"))
            continue
        if dry_run:
            results.append(AgentResult(agent.name, "would run", executable, commands))
            continue
        added, marketplace_problem = _step(runner, [executable, *agent.marketplace])
        installed, plugin_problem = _step(runner, [executable, *agent.plugin])
        if installed:
            note = "" if added else f"adding the marketplace said: {marketplace_problem}"
            results.append(AgentResult(agent.name, "installed", note, commands))
        else:
            problems = [f"`{commands[1]}`: {plugin_problem}"]
            if not added:
                problems.insert(0, f"`{commands[0]}`: {marketplace_problem}")
            results.append(AgentResult(agent.name, "failed", "; ".join(problems), commands))
    return results


def report_lines(results: list[AgentResult]) -> list[str]:
    lines = []
    for result in results:
        if result.status == "installed":
            line = f"{result.agent}: installed the Bello plugin ({'; '.join(result.commands)})"
            if result.detail:
                line += f"; {result.detail}"
        elif result.status == "would run":
            line = f"{result.agent}: would run: {'; '.join(result.commands)}"
        elif result.status == "skipped":
            line = f"{result.agent}: skipped, {result.detail}"
        else:
            line = f"{result.agent}: failed, {result.detail}"
        lines.append(line)
    if not any(result.status != "skipped" for result in results):
        lines.append("No supported coding agent found on PATH: install Codex or Claude Code, then run "
                     "`bello plugin install` again.")
    elif any(result.status == "installed" for result in results):
        lines.append("Start a new agent session to use it: ask it to delegate a task to Bello.")
    return lines


def exit_code(results: list[AgentResult]) -> int:
    """0 when every agent found got the plugin (or would), 1 when one failed or none was found."""

    found = [result for result in results if result.status != "skipped"]
    return 0 if found and all(result.status != "failed" for result in found) else 1
