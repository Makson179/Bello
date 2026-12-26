"""`bello plugin install` and the plugin step of `bello doctor` with fake `codex` and `claude` executables, and the
Claude Code marketplace manifest."""
from __future__ import annotations

import io
import json
import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

from supervisor import doctor, plugin_install
from supervisor.main import cli

ROOT = Path(__file__).resolve().parents[2]
APP_FOLDERS = plugin_install._app_folders  # the real one: conftest.py replaces it for every test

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


def _fake_agent(bin_dir: Path, log: Path, name: str, codes: dict[str, int] | None = None, *,
                logged: str | None = None) -> None:
    script = bin_dir / f"{name}-fake.py"
    script.write_text(FAKE.format(log=str(log), name=logged or name, codes=codes or {}), encoding="utf-8")
    if os.name == "nt":
        (bin_dir / f"{name}.cmd").write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        launcher = bin_dir / name
        launcher.write_text(f"#!{sys.executable}\n" + script.read_text(encoding="utf-8"), encoding="utf-8")
        launcher.chmod(0o755)


@pytest.fixture
def agents(tmp_path, monkeypatch):
    """A PATH with only the fake agents a test adds, and configuration folders of their own: a real codex or claude
    is never found, nor what it has installed."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))

    class Agents:
        def add(self, name: str, codes: dict[str, int] | None = None) -> None:
            _fake_agent(bin_dir, log, name, codes)

        def add_app(self, folder: str = "Applications", codes: dict[str, int] | None = None) -> Path:
            """The ChatGPT desktop app with its own codex, logged as "<folder>/codex"."""
            program = tmp_path / folder / "ChatGPT.app" / "Contents" / "Resources" / "codex-cli" / "bin" / "codex"
            program.parent.mkdir(parents=True)
            _fake_agent(program.parent, log, "codex", codes, logged=f"{folder}/codex")
            monkeypatch.setattr(plugin_install, "_app_folders",
                                lambda: (tmp_path / "Applications", tmp_path / "home" / "Applications"))
            return program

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


# --------------------------------------------------------------------------- the codex inside the desktop app
macos_app = pytest.mark.skipif(os.name == "nt", reason="the desktop app is found on macOS only")


def _app_steps(folder: str) -> list[list[str]]:
    return [[f"{folder}/codex", *step[1:]] for step in CODEX_STEPS]


@macos_app
@pytest.mark.parametrize("folder", ["Applications", "home/Applications"])
def test_without_codex_on_path_the_one_in_the_app_gets_the_plugin(agents, folder):
    program = agents.add_app(folder)
    result = agents.invoke()
    assert result.exit_code == 0, result.output
    assert agents.calls() == _app_steps(folder)
    assert result.output.splitlines()[0] == (
        f"Codex: installed the Bello plugin ({program} plugin marketplace add AlexeyKulaev/Bello-codex-marketplace "
        f"--ref main; {program} plugin add bello@bello-marketplace)")
    assert "Claude Code: skipped, `claude` is not on PATH" in result.output


@macos_app
def test_codex_on_path_wins_over_the_app_and_the_shared_app_over_the_users(agents):
    agents.add_app("home/Applications")
    agents.add_app("Applications")
    agents.invoke()
    assert agents.calls() == _app_steps("Applications")
    agents.add("codex")
    agents.invoke()
    assert agents.calls()[2:] == CODEX_STEPS


@macos_app
def test_a_failing_codex_in_the_app_shows_a_command_that_can_be_run(agents):
    program = agents.add_app("home/Applications", {"plugin add": 1})
    result = agents.invoke()
    assert result.exit_code == 1
    assert f"Codex: failed, `{program} plugin add bello@bello-marketplace`: " in result.output


@macos_app
@pytest.mark.parametrize("broken", ["not executable", "a folder", "missing"])
def test_an_app_without_a_usable_codex_counts_as_none(agents, broken):
    program = agents.add_app()
    if broken == "not executable":
        program.chmod(0o644)
    else:
        program.unlink()
        if broken == "a folder":
            program.mkdir()
    result = agents.invoke()
    assert result.exit_code == 1 and agents.calls() == []
    assert "Codex: skipped, `codex` is not on PATH" in result.output


@pytest.mark.parametrize(("platform", "expected"), [
    ("darwin", (Path("/Applications"), Path.home() / "Applications")), ("linux", ()), ("win32", ()),
])
def test_apps_are_looked_for_on_macos_only(monkeypatch, platform, expected):
    monkeypatch.setattr(sys, "platform", platform)
    assert APP_FOLDERS() == expected


# --------------------------------------------------------------------------- the plugin step of bello doctor
CHECKS = "Bello doctor\n\n[OK] Python 3.13.1\n"
QUESTION = "\nAdd the Bello plugin to {}? [Y/n] "
ADDING = "Adding the Bello plugin, this can take a minute...\n"
CODEX_DONE = ("Codex: installed the Bello plugin (codex plugin marketplace add AlexeyKulaev/Bello-codex-marketplace "
              "--ref main; codex plugin add bello@bello-marketplace)\n")
CLAUDE_DONE = ("Claude Code: installed the Bello plugin (claude plugin marketplace add Makson179/Bello; "
               "claude plugin install bello@bello-marketplace)\n")
NEW_SESSION = "Start a new agent session to use it: ask it to delegate a task to Bello.\n"
LATER = "Add it later with: bello plugin install\n"
CODEX_LINE = "[--] Codex: Bello plugin not installed, install it with: bello plugin install\n"
CLAUDE_LINE = "[--] Claude Code: Bello plugin not installed, install it with: bello plugin install\n"


class Stream(io.StringIO):
    """A standard stream that is a terminal, or not. Reading past the typed text is the end of the input."""

    def __init__(self, text: str = "", *, tty: bool = True, interrupt: bool = False) -> None:
        super().__init__(text)
        self.tty, self.interrupt = tty, interrupt

    def isatty(self) -> bool:
        return self.tty

    def readline(self, *args) -> str:
        if self.interrupt:
            raise KeyboardInterrupt
        return super().readline(*args)


@pytest.fixture
def run_doctor(agents, monkeypatch):
    """`bello doctor` after one passed check: its exit code and everything it printed."""
    for name in ("CI", "CODEX_CI"):
        monkeypatch.delenv(name, raising=False)
    checks = [doctor.DoctorResult("ok", "Python 3.13.1")]
    monkeypatch.setattr(doctor, "collect_doctor_results", lambda: list(checks))

    def run(typed: str = "", *, stdin: Stream | None = None, stdout: Stream | None = None) -> tuple[int, str]:
        stdout = stdout or Stream()
        with monkeypatch.context() as patch:
            patch.setattr(sys, "stdin", stdin or Stream(typed))
            patch.setattr(sys, "stdout", stdout)
            code = cli.main(args=["doctor"], prog_name="bello", standalone_mode=False)
        return code, stdout.getvalue()

    run.checks = checks
    return run


def _installed_in(*names: str) -> None:
    """What the agents themselves write when they install the plugin."""
    if "codex" in names:
        home = Path(os.environ["CODEX_HOME"])
        home.mkdir(exist_ok=True)
        (home / "config.toml").write_text('[plugins."bello@bello-marketplace"]\nenabled = true\n', encoding="utf-8")
    if "claude" in names:
        plugins = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "plugins"
        plugins.mkdir(parents=True, exist_ok=True)
        (plugins / "installed_plugins.json").write_text(json.dumps(
            {"version": 2, "plugins": {"bello@bello-marketplace": [{"scope": "user"}]}}), encoding="utf-8")


@pytest.mark.parametrize("typed", ["\n", "y\n", "Yes\n"])
def test_doctor_adds_the_plugin_on_yes_and_on_enter(agents, run_doctor, typed):
    agents.add("codex")
    agents.add("claude")
    assert run_doctor(typed) == (0, CHECKS + QUESTION.format("Codex and Claude Code") + ADDING + CODEX_DONE
                                 + CLAUDE_DONE + NEW_SESSION)
    assert agents.calls() == [*CODEX_STEPS, *CLAUDE_STEPS]


@pytest.mark.parametrize("typed", ["n\n", "NO\n"])
def test_doctor_names_the_command_for_later_on_no(agents, run_doctor, typed):
    agents.add("codex")
    agents.add("claude")
    assert run_doctor(typed) == (0, CHECKS + QUESTION.format("Codex and Claude Code") + LATER)
    assert agents.calls() == []


@pytest.mark.parametrize("stdin", [Stream(interrupt=True), Stream("")], ids=["ctrl-c", "end of input"])
def test_ctrl_c_and_the_end_of_the_input_are_a_no(agents, run_doctor, stdin):
    agents.add("codex")
    assert run_doctor(stdin=stdin) == (0, CHECKS + QUESTION.format("Codex") + "\n" + LATER)
    assert agents.calls() == []


@pytest.mark.parametrize(("stdin_tty", "stdout_tty", "variable"), [
    (False, False, None), (True, False, None), (False, True, None), (True, True, "CI"), (True, True, "CODEX_CI"),
])
def test_doctor_without_a_terminal_only_names_the_command(agents, run_doctor, monkeypatch, stdin_tty, stdout_tty,
                                                          variable):
    agents.add("codex")
    agents.add("claude")
    if variable:
        monkeypatch.setenv(variable, "1")
    stdin = Stream("y\n", tty=stdin_tty)
    assert run_doctor(stdin=stdin, stdout=Stream(tty=stdout_tty)) == (0, CHECKS + CODEX_LINE + CLAUDE_LINE)
    assert stdin.tell() == 0 and agents.calls() == []


@pytest.mark.parametrize("stdin", [None, "closed"])
def test_doctor_without_a_usable_stdin_does_not_ask(monkeypatch, stdin):
    for name in ("CI", "CODEX_CI"):
        monkeypatch.delenv(name, raising=False)
    if stdin == "closed":
        stdin = io.StringIO()
        stdin.close()
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", Stream())
    assert doctor._can_ask() is False


@pytest.mark.parametrize("tty", [True, False])
@pytest.mark.parametrize(("present", "named"), [
    (("codex", "claude"), "Codex and Claude Code"), (("codex",), "Codex"), (("claude",), "Claude Code"),
])
def test_doctor_says_when_every_agent_found_has_the_plugin(agents, run_doctor, present, named, tty):
    for name in present:
        agents.add(name)
    _installed_in(*present)
    stdin = Stream("y\n", tty=tty)
    assert run_doctor(stdin=stdin, stdout=Stream(tty=tty)) == (0, CHECKS + f"[OK] Bello plugin: installed in {named}\n")
    assert stdin.tell() == 0 and agents.calls() == []


@pytest.mark.parametrize(("has_it", "named", "steps", "done", "line"), [
    ("claude", "Codex", CODEX_STEPS, CODEX_DONE, CODEX_LINE),
    ("codex", "Claude Code", CLAUDE_STEPS, CLAUDE_DONE, CLAUDE_LINE),
])
def test_doctor_asks_only_for_the_agent_that_lacks_the_plugin(agents, run_doctor, has_it, named, steps, done, line):
    agents.add("codex")
    agents.add("claude")
    _installed_in(has_it)
    assert run_doctor(stdout=Stream(tty=False)) == (0, CHECKS + line)
    assert run_doctor("\n") == (0, CHECKS + QUESTION.format(named) + ADDING + done + NEW_SESSION)
    assert agents.calls() == steps


@pytest.mark.parametrize(("present", "named", "steps", "done"), [
    ("codex", "Codex", CODEX_STEPS, CODEX_DONE), ("claude", "Claude Code", CLAUDE_STEPS, CLAUDE_DONE),
])
def test_doctor_does_not_name_an_agent_that_is_not_there(agents, run_doctor, present, named, steps, done):
    agents.add(present)
    assert run_doctor("y\n") == (0, CHECKS + QUESTION.format(named) + ADDING + done + NEW_SESSION)
    assert agents.calls() == steps


@macos_app
def test_doctor_offers_the_plugin_to_the_codex_in_the_app(agents, run_doctor):
    program = agents.add_app()
    done = CODEX_DONE.replace("codex plugin", f"{program} plugin")
    assert run_doctor(stdout=Stream(tty=False)) == (0, CHECKS + CODEX_LINE)
    assert run_doctor("\n") == (0, CHECKS + QUESTION.format("Codex") + ADDING + done + NEW_SESSION)
    assert agents.calls() == _app_steps("Applications")
    _installed_in("codex")
    assert run_doctor() == (0, CHECKS + "[OK] Bello plugin: installed in Codex\n")


@pytest.mark.parametrize("tty", [True, False])
def test_doctor_without_any_agent_prints_one_line(run_doctor, tty):
    assert run_doctor(stdout=Stream(tty=tty)) == (
        0, CHECKS + "[--] Bello plugin: no codex or claude on PATH to add it to\n")


@pytest.mark.parametrize(("level", "code"), [("ok", 0), ("warn", 0), ("fail", 1)])
def test_a_failing_agent_changes_neither_the_other_nor_the_exit_code(agents, run_doctor, level, code):
    agents.add("codex", {"plugin add": 1})
    agents.add("claude")
    run_doctor.checks[:] = [doctor.DoctorResult(level, "a check")]
    result, output = run_doctor("y\n")
    assert result == code
    assert output.endswith(ADDING + "Codex: failed, `codex plugin add bello@bello-marketplace`: codex: plugin add "
                           "failed on purpose\n" + CLAUDE_DONE + NEW_SESSION)
    assert agents.calls() == [*CODEX_STEPS, *CLAUDE_STEPS]


@pytest.mark.parametrize("broken", ["has_plugin", "install_plugins"])
def test_an_unexpected_error_in_the_plugin_step_is_one_warning(agents, run_doctor, monkeypatch, broken):
    def fail(*_args, **_kwargs):
        raise RuntimeError("unexpected")

    agents.add("codex")
    monkeypatch.setattr(plugin_install, broken, fail)
    code, output = run_doctor("y\n")
    assert code == 0
    assert output.endswith("[WARN] Bello plugin: status unknown (RuntimeError)\n  Add it with: bello plugin install\n")


def test_ctrl_c_during_the_installation_ends_doctor_normally(agents, run_doctor, monkeypatch):
    def interrupted(**_kwargs):
        raise KeyboardInterrupt

    agents.add("codex")
    monkeypatch.setattr(plugin_install, "install_plugins", interrupted)
    assert run_doctor("y\n") == (0, CHECKS + QUESTION.format("Codex") + ADDING + "\nStopped. " + LATER)


def test_doctor_finds_an_agent_below_the_current_folder_but_not_in_it(agents, run_doctor, monkeypatch, tmp_path):
    """A new terminal on Windows opens in the home folder, which holds npm's and Claude Code's programs."""
    agents.add("codex")
    monkeypatch.chdir(tmp_path)
    assert run_doctor(stdout=Stream(tty=False)) == (0, CHECKS + CODEX_LINE)
    monkeypatch.chdir(tmp_path / "bin")
    monkeypatch.setenv("PATH", str(tmp_path / "elsewhere"))
    assert "no codex or claude on PATH" in run_doctor()[1]


def test_doctor_reads_the_default_configuration_folders(agents, run_doctor, monkeypatch, tmp_path):
    agents.add("codex")
    agents.add("claude")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / ".claude"))
    _installed_in("codex", "claude")
    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(name)
    assert run_doctor()[1] == CHECKS + "[OK] Bello plugin: installed in Codex and Claude Code\n"


@pytest.mark.skipif(os.name == "nt", reason="needs a POSIX pseudo-terminal")
@pytest.mark.parametrize(("key", "answer"), [
    (b"\r", ADDING + CODEX_DONE + NEW_SESSION), (b"\x03", LATER), (b"\x04", LATER),
], ids=["enter", "ctrl-c", "ctrl-d"])
def test_doctor_asks_in_a_real_terminal(agents, tmp_path, key, answer):
    import fcntl
    import pty
    import termios

    def claim_terminal():
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        signal.signal(signal.SIGINT, signal.SIG_DFL)  # ignored when the tests run as a shell's background job

    agents.add("codex")
    code = ("import sys; from supervisor import doctor; "
            "doctor.collect_doctor_results = lambda: [doctor.DoctorResult('ok', 'Python 3.13.1')]; "
            "sys.exit(doctor.run_doctor())")
    environment = {name: value for name, value in os.environ.items() if name not in {"CI", "CODEX_CI"}}
    master, slave = pty.openpty()
    process = subprocess.Popen([sys.executable, "-c", code], cwd=tmp_path, stdin=slave, stdout=slave, stderr=slave,
                               env={**environment, "PYTHONPATH": str(ROOT)}, start_new_session=True,
                               preexec_fn=claim_terminal)
    os.close(slave)
    output, pressed, deadline = b"", 0.0, time.monotonic() + 60
    try:
        while time.monotonic() < deadline:
            if select.select([master], [], [], 0.1)[0]:
                try:
                    chunk = os.read(master, 65536)
                except OSError:  # Linux: the other side is closed
                    break
                if not chunk:
                    break
                output += chunk
            elif process.poll() is not None:
                break
            # Python loses a Ctrl+C that arrives just before input() starts to read: press it again, as a person would.
            again = key == b"\x03" and time.monotonic() > pressed + 1
            if output.endswith((b"[Y/n] ", b"^C")) and (not pressed or again):
                os.write(master, key)
                pressed = time.monotonic()
        assert process.wait(timeout=10) == 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        os.close(master)
    text = output.decode().replace("\r\n", "\n")
    assert text.startswith(CHECKS + QUESTION.format("Codex")) and text.endswith("\n" + answer), text
    assert agents.calls() == (CODEX_STEPS if key == b"\r" else [])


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
