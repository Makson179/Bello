"""`bello plugin install` with fake `codex` and `claude` executables, and the Claude Code marketplace manifest."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from supervisor import plugin_install
from supervisor.main import cli

ROOT = Path(__file__).resolve().parents[2]

CODEX_STEPS = [["codex", "plugin", "marketplace", "add", "AlexeyKulaev/Bello-codex-marketplace", "--ref", "main"],
               ["codex", "plugin", "add", "bello@bello-marketplace"]]
CLAUDE_STEPS = [["claude", "plugin", "marketplace", "add", "Makson179/Bello"],
                ["claude", "plugin", "install", "bello@bello-marketplace"]]

FAKE = '''import json, sys
args = sys.argv[1:]
with open({log!r}, "a", encoding="utf-8") as handle:
    handle.write(json.dumps([{name!r}, *args]) + "\\n")
step = " ".join(args[:3] if args[:2] == ["plugin", "marketplace"] else args[:2])
code = {codes!r}.get(step, 0)
print(("{name}: " + step + (" failed on purpose" if code else " ok")), file=sys.stderr if code else sys.stdout)
sys.exit(code)
'''


def _fake_agent(bin_dir: Path, log: Path, name: str, codes: dict[str, int] | None = None) -> None:
    script = bin_dir / f"{name}-fake.py"
    script.write_text(FAKE.format(log=str(log), name=name, codes=codes or {}), encoding="utf-8")
    if os.name == "nt":
        (bin_dir / f"{name}.cmd").write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        launcher = bin_dir / name
        launcher.write_text(f"#!{sys.executable}\n" + script.read_text(encoding="utf-8"), encoding="utf-8")
        launcher.chmod(0o755)


@pytest.fixture
def agents(tmp_path, monkeypatch):
    """A PATH with only the fake agents a test adds: a real codex or claude is never found."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("PATH", str(bin_dir))

    class Agents:
        def add(self, name: str, codes: dict[str, int] | None = None) -> None:
            _fake_agent(bin_dir, log, name, codes)

        def calls(self) -> list[list[str]]:
            if not log.exists():
                return []
            return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

        def invoke(self, *args: str):
            return CliRunner().invoke(cli, ["plugin", "install", *args])

    return Agents()


def test_both_agents_get_the_plugin_with_their_own_commands(agents):
    agents.add("codex")
    agents.add("claude")
    result = agents.invoke()
    assert result.exit_code == 0, result.output
    assert agents.calls() == [*CODEX_STEPS, *CLAUDE_STEPS]
    lines = result.output.splitlines()
    assert lines[0] == ("Codex: installed the Bello plugin (codex plugin marketplace add "
                        "AlexeyKulaev/Bello-codex-marketplace --ref main; codex plugin add bello@bello-marketplace)")
    assert lines[1] == ("Claude Code: installed the Bello plugin (claude plugin marketplace add Makson179/Bello; "
                        "claude plugin install bello@bello-marketplace)")
    assert "Start a new agent session" in lines[2]


@pytest.mark.parametrize(("present", "missing", "steps"), [
    ("codex", "Claude Code: skipped, `claude` is not on PATH", CODEX_STEPS),
    ("claude", "Codex: skipped, `codex` is not on PATH", CLAUDE_STEPS),
])
def test_a_missing_agent_is_skipped_and_the_other_still_gets_it(agents, present, missing, steps):
    agents.add(present)
    result = agents.invoke()
    assert result.exit_code == 0, result.output
    assert missing in result.output and "installed the Bello plugin" in result.output
    assert agents.calls() == steps


def test_no_agent_on_path_installs_nothing_and_says_so(agents):
    result = agents.invoke()
    assert result.exit_code == 1
    assert "Codex: skipped, `codex` is not on PATH" in result.output
    assert "Claude Code: skipped, `claude` is not on PATH" in result.output
    assert "No supported coding agent found on PATH" in result.output and agents.calls() == []


def test_a_failing_agent_never_stops_the_other(agents):
    agents.add("codex", {"plugin add": 1})
    agents.add("claude")
    result = agents.invoke()
    assert result.exit_code == 1
    assert agents.calls() == [*CODEX_STEPS, *CLAUDE_STEPS]
    assert ("Codex: failed, `codex plugin add bello@bello-marketplace`: codex: plugin add failed on purpose"
            in result.output)
    assert "Claude Code: installed the Bello plugin" in result.output


def test_both_steps_failing_are_both_reported(agents):
    agents.add("claude", {"plugin marketplace add": 1, "plugin install": 2})
    result = agents.invoke()
    assert result.exit_code == 1
    assert ("Claude Code: failed, `claude plugin marketplace add Makson179/Bello`: claude: plugin marketplace add "
            "failed on purpose; `claude plugin install bello@bello-marketplace`: claude: plugin install failed on "
            "purpose") in result.output


def test_a_marketplace_already_added_does_not_stop_the_plugin_step(agents):
    agents.add("codex", {"plugin marketplace add": 1})
    result = agents.invoke()
    assert result.exit_code == 0, result.output
    assert agents.calls() == CODEX_STEPS
    assert "Codex: installed the Bello plugin" in result.output
    assert "adding the marketplace said: codex: plugin marketplace add failed on purpose" in result.output


def test_dry_run_runs_nothing(agents):
    agents.add("codex")
    result = agents.invoke("--dry-run")
    assert result.exit_code == 0, result.output
    assert agents.calls() == []
    assert ("Codex: would run: codex plugin marketplace add AlexeyKulaev/Bello-codex-marketplace --ref main; "
            "codex plugin add bello@bello-marketplace") in result.output
    assert "Claude Code: skipped" in result.output and "Start a new agent session" not in result.output


@pytest.mark.parametrize(("error", "detail"), [
    (subprocess.TimeoutExpired(["codex"], 300), "no answer within 300 s"),
    (OSError("exec format error"), "exec format error"),
])
def test_an_agent_that_cannot_run_or_hangs_is_a_failure_of_that_agent_only(error, detail):
    def runner(argv):
        if "codex" in Path(argv[0]).name:
            raise error
        return subprocess.CompletedProcess(argv, 0, "", "")

    results = plugin_install.install_plugins(which=lambda name: f"/fake/{name}", runner=runner)
    assert [(result.agent, result.status) for result in results] == [("Codex", "failed"), ("Claude Code", "installed")]
    assert detail in results[0].detail
    assert plugin_install.exit_code(results) == 1


def test_plugin_is_a_command_not_a_task():
    result = CliRunner().invoke(cli, ["plugin", "install", "--help"])
    assert result.exit_code == 0 and "--dry-run" in result.output and "Codex" in result.output


# --------------------------------------------------------------------------- the Claude Code marketplace
def test_the_repository_is_a_claude_code_marketplace_for_its_plugin():
    marketplace = json.loads((ROOT.parent / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    assert set(marketplace) >= {"name", "owner", "plugins"} and marketplace["owner"]["name"]
    assert marketplace["name"] == "bello-marketplace"
    (entry,) = marketplace["plugins"]
    assert entry["name"] == "bello" and entry["source"] == "./bello/plugins/bello"
    plugin = json.loads((ROOT / "plugins" / "bello" / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert plugin["name"] == entry["name"]
    # The version lives in plugin.json only (Claude Code warns when both set it).
    assert "version" not in entry and plugin["version"]
    # What `bello plugin install` asks Claude Code for is this marketplace and this plugin.
    claude = next(agent for agent in plugin_install.AGENTS if agent.command == "claude")
    assert claude.plugin[-1] == f"{entry['name']}@{marketplace['name']}"
    assert plugin["repository"].endswith("/" + claude.marketplace[-1])
