"""Bello installs a missing optional feature's pinned packages into its own environment on first use.

Installers, platforms and installed packages are fakes: nothing is downloaded or installed.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import importlib.util
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
from types import SimpleNamespace

from click.testing import CliRunner
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
import pytest

from supervisor import update_check
from supervisor.main import _resolve_run_settings, _run_models, cli
from supervisor.project_config import (
    DescriberConfig,
    LogDistillerConfig,
    MultiAgentConfig,
    ProjectConfig,
    SubagentDefaultConfig,
    save_project_config,
)
from supervisor.runtime import claude_cli, dependency_install
from supervisor.runtime.claude_cli import OfficialCli
from supervisor.runtime.dependency_install import DependencyInstallError
from supervisor.runtime.engine_status import classify_engine_failure


PROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"
PIN = "0.2.193"
PYTHON = "/envs/bello/bin/python"
CLAUDE = "claude-code/claude-sonnet-5-5"
# What the installed release's metadata declares, including the test extra's copy of the pin.
REQUIRES = [
    "click>=8.5.1",
    'torch<3,>=2.15.0; extra == "log-distiller"',
    'transformers<6,>=5.27.1; extra == "log-distiller"',
    'safetensors<1,>=0.8.0; extra == "log-distiller"',
    'huggingface-hub<3,>=2.7.0; extra == "log-distiller"',
    f'claude-agent-sdk=={PIN}; extra == "claude"',
    'pytest>=9.2.0; extra == "test"',
    f'claude-agent-sdk=={PIN}; extra == "test"',
]
FAKED = {"claude-agent-sdk", "torch", "transformers", "safetensors", "huggingface-hub"}
# The modules the distiller checks, by the distribution that provides each.
DISTILLER_MODULES = {"torch": "torch", "transformers": "transformers", "safetensors": "safetensors",
                     "huggingface_hub": "huggingface-hub"}
# conftest stops every test from starting an installer; these tests fake subprocess.run instead.
RUN_INSTALLER = dependency_install._run_installer


@pytest.fixture
def env(monkeypatch, tmp_path):
    """A pipx environment with pip on a platform where Bello runs its managed CLI; no optional packages yet.

    The fake installer installs each requested package at the version in ``installs``.
    """
    state = SimpleNamespace(
        mode="pipx", pip=True, uv=None, managed=True, platform=("Darwin", "arm64"), installed={},
        installs={"claude-agent-sdk": PIN, "torch": "2.16.0+cpu", "transformers": "5.27.1", "safetensors": "0.8.0",
                  "huggingface-hub": "2.7.0"},
        returncode=0, output="", commands=[], events=[], messages=[],
    )
    prefix = tmp_path / "env"
    prefix.mkdir()
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "executable", PYTHON)
    monkeypatch.setattr(dependency_install, "_run_installer", RUN_INSTALLER)
    monkeypatch.setattr(update_check, "detect_install_mode", lambda: state.mode)
    monkeypatch.setattr(claude_cli, "managed_release",
                        lambda: claude_cli.MANAGED_RELEASES[("Darwin", "arm64")] if state.managed else None)
    monkeypatch.setattr("supervisor.runtime.native_codex_install._platform_key", lambda: state.platform)

    real_version, real_distribution = importlib.metadata.version, importlib.metadata.distribution
    real_find_spec, real_resolve = importlib.util.find_spec, dependency_install.resolve_trusted_executable

    def version(name):
        key = canonicalize_name(name)
        if key in state.installed:
            return state.installed[key]
        if key in FAKED:
            raise importlib.metadata.PackageNotFoundError(name)
        return real_version(name)

    def distribution(name):
        return SimpleNamespace(requires=REQUIRES) if canonicalize_name(name) == "bello" else real_distribution(name)

    def find_spec(name, *args):
        if name == "pip":
            return object() if state.pip else None
        if name in DISTILLER_MODULES:
            return object() if DISTILLER_MODULES[name] in state.installed else None
        return real_find_spec(name, *args)

    def resolve(name, *args, **kwargs):
        # Bello's own lookup: on Windows it reads PATH itself, not through shutil.which.
        return state.uv if name == "uv" else real_resolve(name, *args, **kwargs)

    def run(command, **kwargs):
        state.commands.append((command, kwargs))
        state.events.append("installer")
        requested = {canonicalize_name(re.split(r"[<>=!~\[]", item, maxsplit=1)[0])
                     for item in command if re.search(r"[<>=!~]", item)}
        if state.returncode == 0:
            state.installed.update({key: value for key, value in state.installs.items()
                                    if key in requested and value is not None})
        return subprocess.CompletedProcess(command, state.returncode, stdout=state.output, stderr="")

    monkeypatch.setattr(importlib.metadata, "version", version)
    monkeypatch.setattr(importlib.metadata, "distribution", distribution)
    monkeypatch.setattr(importlib.util, "find_spec", find_spec)
    monkeypatch.setattr(dependency_install, "resolve_trusted_executable", resolve)
    monkeypatch.setattr(subprocess, "run", run)
    state.echo = lambda message: (state.messages.append(message), state.events.append("echo"))
    return state


def sdk_command(*installer):
    return [*installer, "--no-binary", "claude-agent-sdk", f"claude-agent-sdk=={PIN}"]


def test_pip_installs_the_pinned_source_package_after_saying_what_and_how_big(env):
    assert dependency_install.ensure_claude_sdk(env.echo) is True

    (command, kwargs), = env.commands
    assert command == sdk_command(PYTHON, "-I", "-m", "pip", "install", "--no-input", "--prefer-binary")
    assert kwargs["capture_output"] is True and kwargs["cwd"] == tempfile.gettempdir()
    assert env.messages == [
        f"Installing claude-agent-sdk {PIN} for Claude Code into Bello's environment "
        "(source package 0.4 MB plus about 6 MB of dependencies; once)...",
        f"Installed claude-agent-sdk {PIN}.",
    ]
    assert env.events == ["echo", "installer", "echo"]


def test_uv_installs_into_this_python_when_it_has_no_pip(env):
    env.pip, env.uv = False, "/tools/bin/uv"

    assert dependency_install.ensure_claude_sdk(env.echo) is True

    assert [command for command, _ in env.commands] == [
        sdk_command("/tools/bin/uv", "pip", "install", "--python", PYTHON)]


@pytest.mark.parametrize("layout,expected", [
    ("pipx", "pipx install 'bello[claude]' --force"),
    ("uv-tool", "uv tool install 'bello[claude]' --force"),
    ("uv-venv", f"uv pip install --python {PYTHON} 'bello[claude]'"),
    ("venv", f"{PYTHON} -m pip install 'bello[claude]'"),
])
def test_without_pip_or_uv_one_message_names_the_command_for_this_install(env, layout, expected):
    env.pip, env.uv = False, None
    env.mode = "pipx" if layout == "pipx" else "venv"
    prefix = Path(sys.prefix)
    (prefix / "pyvenv.cfg").write_text("home = /usr/bin\n" + ("uv = 0.13.17\n" if layout == "uv-venv" else ""),
                                       encoding="utf-8")
    if layout == "uv-tool":
        (prefix / "uv-receipt.toml").write_text("[tool]\n", encoding="utf-8")

    with pytest.raises(DependencyInstallError) as error:
        dependency_install.ensure_claude_sdk(env.echo)

    assert str(error.value) == (
        f"claude-agent-sdk {PIN} for Claude Code is not installed, and Bello cannot install it itself: "
        f"its environment has neither pip nor uv. Run: {expected}"
    )
    assert env.commands == [] and env.messages == []


def test_a_python_outside_pipx_or_a_virtual_environment_is_never_changed(env):
    env.mode = "system"

    with pytest.raises(DependencyInstallError) as error:
        dependency_install.ensure_claude_sdk(env.echo)

    assert str(error.value).endswith(
        "this Python is not a pipx or virtual environment. "
        f"Run: {PYTHON} -m pip install 'bello[claude]'")
    assert env.commands == [] and env.messages == []
    assert not (Path(sys.prefix) / ".bello-dependency-install.lock").exists()
    assert dependency_install.install_refusal("claude") == str(error.value)


@pytest.mark.parametrize("managed", [True, False])
def test_the_source_package_is_used_only_where_bello_runs_its_managed_cli(env, managed):
    env.managed = managed

    dependency_install.ensure_claude_sdk(env.echo)

    (command, _), = env.commands
    assert ("--no-binary" in command) is managed
    assert command[-1] == f"claude-agent-sdk=={PIN}"
    assert env.messages[0].endswith(
        "(source package 0.4 MB plus about 6 MB of dependencies; once)..." if managed else "(once)...")


def test_installer_failure_shows_the_tail_of_its_output(env):
    env.returncode = 1
    env.output = "\n".join(f"output line {number}" for number in range(1, 31))

    with pytest.raises(DependencyInstallError) as error:
        dependency_install.ensure_claude_sdk(env.echo)

    summary, tail = str(error.value).split("\n\n", 1)
    assert summary == (f"Installing claude-agent-sdk {PIN} for Claude Code failed (exit code 1). "
                       "Install it yourself with: pipx install 'bello[claude]' --force")
    assert tail.splitlines() == [f"output line {number}" for number in range(11, 31)]


@pytest.mark.parametrize("installed", [None, "0.2.100"])
def test_an_install_that_does_not_produce_the_pin_is_a_clear_error(env, installed):
    env.installs = {"claude-agent-sdk": installed}

    with pytest.raises(DependencyInstallError) as error:
        dependency_install.ensure_claude_sdk(env.echo)

    assert str(error.value) == (
        f"The installer finished, but claude-agent-sdk=={PIN} is still not installed for Claude Code. "
        "Install it yourself with: pipx install 'bello[claude]' --force")
    assert env.messages == [env.messages[0]]


def test_an_installed_sdk_needs_nothing(env):
    env.installed["claude-agent-sdk"] = PIN

    assert dependency_install.ensure_claude_sdk(env.echo) is False
    assert dependency_install.claude_sdk_plan() is None
    assert dependency_install.install_refusal("claude") is None
    assert env.commands == [] and env.messages == []


def test_a_second_bello_that_waited_for_the_lock_does_not_install_again(env, monkeypatch):
    class Lock:
        def __init__(self, path):
            self.path = path

        def __enter__(self):
            env.installed["claude-agent-sdk"] = PIN  # the other Bello finished meanwhile
            return self

        def __exit__(self, *exc):
            env.events.append("unlocked")

    monkeypatch.setattr("supervisor.state.FileLock", Lock)

    assert dependency_install.ensure_claude_sdk(env.echo) is False
    assert env.commands == [] and env.events == ["unlocked"]


@pytest.mark.parametrize("platform,size", [
    (("Darwin", "arm64"), 6), (("Darwin", "x86_64"), 10), (("Linux", "arm64"), 6),
    (("Linux", "x86_64"), 6), (("Windows", "x86_64"), 12),
])
def test_the_plan_names_the_package_version_and_size_for_doctor(env, platform, size):
    env.platform = platform
    assert dependency_install.claude_sdk_plan() == (
        f"claude-agent-sdk {PIN} (source package 0.4 MB plus about {size} MB of dependencies)")
    env.managed = False
    assert dependency_install.claude_sdk_plan() == f"claude-agent-sdk {PIN}"


def test_the_extras_still_install_the_same_requirements():
    extras = tomllib.loads(PROJECT.read_text(encoding="utf-8"))["project"]["optional-dependencies"]
    assert extras["claude"] == [f"claude-agent-sdk=={PIN}"]
    assert extras["log-distiller"] == [
        "torch>=2.15.0,<3", "transformers>=5.27.1,<6", "safetensors>=0.8.0,<1", "huggingface-hub>=2.7.0,<3"]
    # The self-install reads the same specifiers from the installed release's own metadata.
    for extra in ("claude", "log-distiller"):
        installed = {(canonicalize_name(item.name), item.specifier)
                     for item in dependency_install._extra_requirements(extra)}
        declared = {(canonicalize_name(item.name), item.specifier)
                    for item in map(Requirement, extras[extra])}
        assert installed == declared
    # The size shown before installing was measured for this pin.
    assert dependency_install._SDK_MEASURED_VERSION == PIN


def test_discovery_points_a_missing_sdk_to_the_install_command():
    failure = classify_engine_failure("claude-code", "Claude Code support requires the pinned claude-agent-sdk package")
    assert (failure.kind, failure.summary) == ("dependency", "Claude Code support (claude-agent-sdk) is not installed yet")
    assert failure.action == "bello runtime install claude-code, or the first run that uses Claude Code installs it"
    assert "pipx install" not in failure.text()


# --- The log distiller's packages -------------------------------------------------------------


PIP = [PYTHON, "-I", "-m", "pip", "install", "--no-input", "--prefer-binary"]
TORCH = "torch<3,>=2.15.0"
DISTILLER_OTHERS = ["transformers<6,>=5.27.1", "safetensors<1,>=0.8.0", "huggingface-hub<3,>=2.7.0"]
DISTILLER_ALL = "torch, transformers, safetensors and huggingface-hub"


@pytest.mark.parametrize("arch,size", [
    ("x86_64", "about 276 MB, of which torch's CPU build is about 220 MB"),
    ("arm64", "about 230 MB, of which torch's CPU build is about 175 MB"),
])
def test_linux_installs_torchs_cpu_build_alone_then_the_rest_from_the_usual_index(env, arch, size):
    env.platform = ("Linux", arch)

    assert dependency_install.ensure_distiller_packages(env.echo) is True

    # PyPI's Linux torch is a CUDA build that pulls NVIDIA packages; the distiller runs on the CPU.
    assert [command for command, _ in env.commands] == [
        [*PIP, "--index-url", "https://download.pytorch.org/whl/cpu", TORCH],
        [*PIP, *DISTILLER_OTHERS],
    ]
    assert env.messages == [
        f"Installing {DISTILLER_ALL} for the log distiller into Bello's environment ({size}; once)...",
        f"Installed {DISTILLER_ALL}.",
    ]
    assert env.events == ["echo", "installer", "installer", "echo"]
    assert dependency_install.distiller_plan() is None


@pytest.mark.parametrize("platform,size", [
    (("Darwin", "arm64"), "about 182 MB, of which torch is about 139 MB"),
    (("Windows", "x86_64"), "about 178 MB, of which torch is about 127 MB"),
])
def test_macos_and_windows_take_pypis_cpu_builds_in_one_step(env, platform, size):
    env.platform = platform

    dependency_install.ensure_distiller_packages(env.echo)

    assert [command for command, _ in env.commands] == [[*PIP, TORCH, *DISTILLER_OTHERS]]
    assert env.messages[0].endswith(f"({size}; once)...")


@pytest.mark.parametrize("present,commands,label,size", [
    ({"torch": "2.15.0"}, [[*PIP, *DISTILLER_OTHERS]], "transformers, safetensors and huggingface-hub",
     "about 56 MB"),
    ({"transformers": "5.27.1", "safetensors": "0.8.0", "huggingface-hub": "2.7.0"},
     [[*PIP, "--index-url", "https://download.pytorch.org/whl/cpu", TORCH]], "torch",
     "torch's CPU build, about 220 MB"),
])
def test_only_the_missing_distiller_packages_are_installed(env, present, commands, label, size):
    env.platform = ("Linux", "x86_64")
    env.installed.update(present)

    dependency_install.ensure_distiller_packages(env.echo)

    assert [command for command, _ in env.commands] == commands
    assert env.messages[0] == f"Installing {label} for the log distiller into Bello's environment ({size}; once)..."


def test_installed_distiller_packages_need_nothing(env):
    env.installed.update({"torch": "2.15.0", "transformers": "5.27.1", "safetensors": "0.8.0",
                          "huggingface-hub": "2.7.0"})

    assert dependency_install.ensure_distiller_packages(env.echo) is False
    assert dependency_install.distiller_plan() is None
    assert dependency_install.install_refusal("log-distiller") is None
    assert env.commands == [] and env.messages == []


def test_the_distiller_plan_names_packages_and_size_for_doctor(env):
    env.platform = ("Linux", "x86_64")
    assert dependency_install.distiller_plan() == (
        f"{DISTILLER_ALL} (about 276 MB, of which torch's CPU build is about 220 MB)")
    env.platform = ("Darwin", "x86_64")  # PyPI has no torch 2.15 or newer for Intel Macs: no size is claimed
    assert dependency_install.distiller_plan() == DISTILLER_ALL


def test_distiller_failures_name_the_extra_to_install(env):
    env.mode = "system"
    assert dependency_install.install_refusal("log-distiller") == (
        f"{DISTILLER_ALL} for the log distiller are not installed, and Bello cannot install them itself: this "
        f"Python is not a pipx or virtual environment. Run: {PYTHON} -m pip install 'bello[log-distiller]'")

    env.mode, env.installs = "pipx", {}
    with pytest.raises(DependencyInstallError) as error:
        dependency_install.ensure_distiller_packages(env.echo)

    assert str(error.value) == (
        f"The installer finished, but {TORCH}, {', '.join(DISTILLER_OTHERS)} are still not installed for the log "
        "distiller. Install them yourself with: pipx install 'bello[log-distiller]' --force")


# --- The run installs before its controller starts -------------------------------------------


@pytest.fixture
def run(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("BELLO_RUNTIME_TRIAGE_MODEL", raising=False)
    monkeypatch.setattr("supervisor.main._startup_update_gate", lambda: None)
    events = []

    async def fake_run(settings):
        events.append("run")
        return 0

    monkeypatch.setattr("supervisor.main._run_bello", fake_run)
    monkeypatch.setattr("supervisor.main._run_async_cleanly", asyncio.run)
    monkeypatch.setattr(dependency_install, "ensure_claude_sdk", lambda echo: events.append("claude-sdk") or True)
    monkeypatch.setattr(dependency_install, "ensure_distiller_packages",
                        lambda echo: events.append("distiller") or True)

    def invoke(*args):
        result = CliRunner().invoke(cli, list(args))
        return result, events

    return invoke


def test_a_claude_code_role_installs_the_sdk_before_the_run_starts(run):
    result, events = run("--coder-mod", CLAUDE)
    assert result.exit_code == 0, result.output
    assert events == ["claude-sdk", "run"]


def test_codex_only_roles_install_nothing(run):
    result, events = run("--adversary", "--completion-review", "true")
    assert result.exit_code == 0, result.output
    assert events == ["run"]


def test_a_role_install_failure_stops_the_run_before_it_starts(run, monkeypatch):
    def refuse(echo):
        raise DependencyInstallError("claude-agent-sdk is not installed. Run: pipx install 'bello[claude]' --force")

    monkeypatch.setattr(dependency_install, "ensure_claude_sdk", refuse)
    result, events = run("--coder-mod", CLAUDE)
    # 2: stopped before any run state, which the watchdog passes through without a recovery message.
    assert result.exit_code == 2
    assert "Run: pipx install 'bello[claude]' --force" in result.output
    assert events == []


def test_the_describer_never_stops_a_run_it_cannot_install_for(run, monkeypatch):
    def refuse(echo):
        raise DependencyInstallError("claude-agent-sdk is not installed. Run: pipx install 'bello[claude]' --force")

    monkeypatch.setattr(dependency_install, "ensure_claude_sdk", refuse)
    result, events = run("--no-runtime", "--runtime-mod", CLAUDE, "--describer")
    assert result.exit_code == 0, result.output
    assert "cannot use Claude Code" in result.output
    assert events == ["run"]


@pytest.mark.parametrize("args,saved,expected", [
    (["--log-distiller"], False, ["distiller", "run"]),
    ([], True, ["distiller", "run"]),
    (["--no-log-distiller"], True, ["run"]),
    ([], False, ["run"]),
])
def test_the_log_distiller_installs_its_packages_before_the_run_starts(run, tmp_path, args, saved, expected):
    if saved:
        save_project_config(tmp_path, ProjectConfig(log_distiller=LogDistillerConfig(enabled=True)))
    result, events = run(*args)
    assert result.exit_code == 0, result.output
    assert events == expected


def test_a_distiller_install_failure_stops_the_run_before_it_starts(run, monkeypatch):
    def refuse(echo):
        raise DependencyInstallError("torch for the log distiller is not installed. "
                                     "Run: pipx install 'bello[log-distiller]' --force")

    monkeypatch.setattr(dependency_install, "ensure_distiller_packages", refuse)
    result, events = run("--log-distiller")
    # 2: stopped before any run state, which the watchdog passes through without a recovery message.
    assert result.exit_code == 2
    assert "Run: pipx install 'bello[log-distiller]' --force" in result.output
    assert events == []


def test_a_run_with_the_distiller_on_installs_its_missing_packages_first(env, monkeypatch, tmp_path):
    env.platform = ("Linux", "x86_64")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("BELLO_RUNTIME_TRIAGE_MODEL", raising=False)
    monkeypatch.setattr("supervisor.main._startup_update_gate", lambda: None)
    started_with = []

    async def fake_run(settings):
        started_with.append(sorted(env.installed))
        return 0

    monkeypatch.setattr("supervisor.main._run_bello", fake_run)
    monkeypatch.setattr("supervisor.main._run_async_cleanly", asyncio.run)
    result = CliRunner().invoke(cli, ["--log-distiller"])

    assert result.exit_code == 0, result.output
    assert started_with == [["huggingface-hub", "safetensors", "torch", "transformers"]]
    assert [command[-1] for command, _ in env.commands] == [TORCH, DISTILLER_OTHERS[-1]]
    assert f"Installing {DISTILLER_ALL} for the log distiller" in result.output


def _claude_roles(config, **flags):
    roles, helpers = _run_models(_resolve_run_settings(project_config=config, **flags), config)
    return ([model for model in roles if str(model).startswith("claude-code/")],
            [model for model in helpers if str(model).startswith("claude-code/")])


def _pool(model):
    return MultiAgentConfig(enabled=True, default=SubagentDefaultConfig(model=model, intelligence="high"),
                            allowed={model: ("high",)})


@pytest.mark.parametrize("config,flags,expected", [
    (ProjectConfig(coder_mod=CLAUDE), {}, ([CLAUDE], [])),
    (ProjectConfig(runtime_mod=CLAUDE), {"describer_enabled": False}, ([CLAUDE], [])),
    (ProjectConfig(runtime_mod=CLAUDE, runtime_enabled=False), {"describer_enabled": False}, ([], [])),
    (ProjectConfig(completion_mod=CLAUDE, completion_review=True), {}, ([CLAUDE], [])),
    (ProjectConfig(completion_mod=CLAUDE, completion_review=False), {}, ([], [])),
    (ProjectConfig(adversary_mod=CLAUDE, adversary=True), {}, ([CLAUDE], [])),
    (ProjectConfig(adversary_mod=CLAUDE, adversary=False), {}, ([], [])),
    (ProjectConfig(revision_coder_enabled=True, revision_coder_mod=CLAUDE, adversary=True), {}, ([CLAUDE], [])),
    (ProjectConfig(revision_coder_enabled=False, revision_coder_mod=CLAUDE, adversary=True), {}, ([], [])),
    (ProjectConfig(multi_agent=_pool(CLAUDE)), {}, ([CLAUDE, CLAUDE], [])),
    (ProjectConfig(completion_multi_agent=_pool(CLAUDE), completion_review=False), {}, ([], [])),
    (ProjectConfig(adversary_multi_agent=_pool(CLAUDE), adversary=True), {}, ([CLAUDE, CLAUDE], [])),
    (ProjectConfig(describer=DescriberConfig(model=CLAUDE)), {}, ([], [CLAUDE])),
    (ProjectConfig(describer=DescriberConfig(model=CLAUDE)), {"describer_enabled": False}, ([], [])),
    # Without a model of its own the describer follows the runtime model, also with runtime supervision off.
    (ProjectConfig(runtime_mod=CLAUDE, runtime_enabled=False), {}, ([], ["claude-code/claude-sonnet-5-5"])),
])
def test_every_model_the_run_may_start_is_checked(config, flags, expected, monkeypatch):
    monkeypatch.delenv("BELLO_RUNTIME_TRIAGE_MODEL", raising=False)
    assert _claude_roles(config, **flags) == expected


@pytest.mark.parametrize("runtime_enabled,cheap_runtime,expected", [
    (True, True, ["claude-code/haiku"]), (False, True, []), (True, False, []),
])
def test_cheap_triage_on_claude_code_is_checked_while_it_runs(monkeypatch, runtime_enabled, cheap_runtime, expected):
    monkeypatch.setenv("BELLO_RUNTIME_TRIAGE_MODEL", "claude-code/haiku")
    config = ProjectConfig(runtime_enabled=runtime_enabled, cheap_runtime=cheap_runtime)
    assert _claude_roles(config, describer_enabled=False) == ([], expected)


# --- Setup commands ---------------------------------------------------------------------------


@pytest.fixture
def setup_commands(monkeypatch, tmp_path):
    events = []
    monkeypatch.setattr(dependency_install, "ensure_claude_sdk", lambda echo: events.append("sdk") or True)

    def official_cli(*, prepare=False):
        events.append(("cli", prepare))
        return OfficialCli(tmp_path / "claude", "managed-download", "2.1.347")

    monkeypatch.setattr("supervisor.runtime.claude.ClaudeBackend._official_cli", staticmethod(official_cli))
    monkeypatch.setattr("subprocess.run", lambda command, **kw: events.append(command) or SimpleNamespace(returncode=0))
    return events


def test_runtime_install_claude_code_installs_the_sdk_before_preparing_the_cli(setup_commands):
    result = CliRunner().invoke(cli, ["runtime", "install", "claude-code"])
    assert result.exit_code == 0, result.output
    assert setup_commands == ["sdk", ("cli", True)]


def test_runtime_install_all_still_prepares_claude_code_only_when_its_sdk_is_installed(setup_commands, monkeypatch,
                                                                                       tmp_path):
    monkeypatch.setattr(update_check, "_claude_is_installed", lambda: False)
    monkeypatch.setattr("supervisor.runtime.install.install_worker", lambda: tmp_path / "pi")
    result = CliRunner().invoke(cli, ["runtime", "install"])
    assert result.exit_code == 0, result.output
    assert setup_commands == []


def test_runtime_login_claude_code_installs_the_sdk_before_the_official_login(setup_commands, tmp_path):
    result = CliRunner().invoke(cli, ["runtime", "login", "claude-code"])
    assert result.exit_code == 0, result.output
    assert setup_commands == ["sdk", ("cli", True), [str(tmp_path / "claude"), "auth", "login"]]


@pytest.mark.parametrize("command", [["runtime", "install", "claude-code"], ["runtime", "login", "claude-code"]])
def test_setup_commands_stop_with_the_install_message(setup_commands, monkeypatch, command):
    def refuse(echo):
        raise DependencyInstallError("claude-agent-sdk is not installed. Run: pipx install 'bello[claude]' --force")

    monkeypatch.setattr(dependency_install, "ensure_claude_sdk", refuse)
    result = CliRunner().invoke(cli, command)
    assert result.exit_code == 1
    assert "Run: pipx install 'bello[claude]' --force" in result.output
    assert setup_commands == []
