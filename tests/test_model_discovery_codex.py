"""Model lists come from the Codex a run in the project starts.

`bello runtime models` and the `bello config` editor start Codex through the run's
own selection (RuntimeClient._load_engine) with the project's saved settings, or the
defaults for a new project. A listing never installs: a pinned helper that is not
installed yet is reported in one line, and nothing is listed for Codex.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from supervisor import config_apply, config_editor as editor
from supervisor.appserver import AppServerError
from supervisor.config_editor import EditorOption, EditorParameter, ModelChoices, available_model_choices, run_config_editor
from supervisor.main import cli
from supervisor.project_config import LogDistillerConfig, NoNeedForContextConfig, ProjectConfig, save_project_config
from supervisor.runtime import native_codex_install as install
from supervisor.runtime.client import RuntimeClient
from tests.test_native_codex_install import release  # noqa: F401  (a pinned bundle; downloads are recorded)

NOT_INSTALLED_LINE = ("Codex: Bello's pinned Codex helper is not installed yet. "
                      "Next: bello runtime install codex, or the first run that uses Codex installs it.")
# (Smart Execution, No Need For Context, log distiller) -> the helper a run starts; None: a new project.
SETTINGS = {
    "new project": None,
    "smart execution": (True, False, False),
    "no need for context": (False, True, False),
    "log distiller only": (False, False, True),
    "all off": (False, False, False),
}


class Unavailable:
    """An optional engine that is not connected."""

    def __init__(self, reason: str):
        self.reason = reason

    async def request(self, method, params, timeout=30):
        raise AppServerError(self.reason)

    async def stop(self):
        pass


@pytest.fixture
def started(monkeypatch):
    """The Codex app-servers started (CodexBackend options), without starting any."""
    options: list[dict] = []

    class Backend:
        def __init__(self, **kwargs):
            options.append(kwargs)

        async def request(self, method, params, timeout=30):
            if method == "model/list":
                return {"data": [{"id": "gpt-fixture", "qualifiedId": "openai-codex/gpt-fixture",
                                  "provider": "openai-codex", "supportedEfforts": ["low"]}]}
            return {}

        async def stop(self):
            pass

    monkeypatch.setattr("supervisor.runtime.codex.CodexBackend", Backend)
    return options


@pytest.fixture
def other_engines(monkeypatch):
    """Discovery's other engines stay unconnected; Codex goes through the real selection."""

    def client(*, cwd, **kwargs):
        return RuntimeClient(cwd=cwd, backends={
            "pi": Unavailable("no Pi provider is connected"),
            "claude-code": Unavailable("not signed in"),
            "acp": Unavailable("no ACP harness is installed"),
        }, **kwargs)

    monkeypatch.setattr(editor, "RuntimeClient", client)
    monkeypatch.setattr("supervisor.runtime.client.RuntimeClient", client)


@pytest.fixture
def pinned(release, monkeypatch):  # noqa: F811
    bundle, _archive, downloads = release
    monkeypatch.setattr(install, "ASYNC_BUNDLES", dict(install.BUNDLES))
    return bundle, downloads


def project(tmp_path: Path, settings) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    if settings is not None:
        smart, context, distiller = settings
        save_project_config(root, ProjectConfig(
            async_tools=smart, no_need_for_context=NoNeedForContextConfig(enabled=context),
            log_distiller=LogDistillerConfig(enabled=distiller)))
    return root


def launch(options: dict) -> tuple:
    return options["command"], options["selection_manifest"]


@pytest.mark.parametrize("settings", SETTINGS.values(), ids=SETTINGS.keys())
def test_both_lists_start_the_codex_a_run_in_the_project_starts(
        tmp_path, monkeypatch, pinned, started, other_engines, settings):
    bundle, downloads = pinned
    install.ensure_native_selection()  # installed before, by a run
    assert len(downloads) == 1
    root = project(tmp_path, settings)
    smart, context, distiller = settings if settings is not None else (True, False, False)

    run = RuntimeClient(cwd=root)
    run.configure_run(async_tools=smart, no_need_for_context=NoNeedForContextConfig(enabled=context))
    run._distiller = object() if distiller else None
    asyncio.run(run._engine("codex"))
    expected = launch(started[-1])
    helper = tmp_path / "runtime" / "native-codex" / bundle.archive_sha256
    if settings == (False, False, False):
        assert expected == (None, None)  # BELLO_CODEX_BINARY or the codex on PATH
    else:
        assert expected == ([str(helper / "bin" / "codex"), "app-server", "--listen", "stdio://"],
                            helper / "selection-manifest.json")

    choices = available_model_choices(root)
    assert "openai-codex/gpt-fixture" in choices
    assert launch(started[-1]) == expected

    monkeypatch.chdir(root)
    result = CliRunner().invoke(cli, ["runtime", "models", "--engine", "codex"])
    assert result.exit_code == 0, result.output
    assert {item["qualifiedId"] for item in json.loads(result.output)["data"]} == {"openai-codex/gpt-fixture"}
    assert launch(started[-1]) == expected
    assert len(started) == 3
    assert len(downloads) == 1  # listing installed nothing


@pytest.mark.parametrize("settings", [None, (False, True, False), (False, False, True)],
                         ids=["new project", "no need for context", "log distiller only"])
def test_a_missing_helper_is_one_line_and_nothing_is_downloaded_or_listed(
        tmp_path, monkeypatch, pinned, started, other_engines, settings):
    _bundle, downloads = pinned
    monkeypatch.setattr(install, "_download", lambda *args: pytest.fail("a listing must not download"))
    root = project(tmp_path, settings)
    monkeypatch.chdir(root)

    result = CliRunner().invoke(cli, ["runtime", "models", "--engine", "codex"])
    assert result.exit_code == 1
    assert result.output == f"Error: {install.NOT_INSTALLED}\n"
    assert install.NOT_INSTALLED == ("Bello's pinned Codex helper is not installed yet: "
                                     "`bello runtime install codex` or the first run that uses Codex installs it.")

    result = CliRunner().invoke(cli, ["runtime", "models", "--engine", "all"])
    assert result.exit_code == 0, result.output
    listed = json.loads(result.output)
    assert listed["data"] == []
    assert listed["unavailableEngines"]["codex"] == NOT_INSTALLED_LINE
    assert listed["unavailableReasons"]["codex"]["kind"] == "dependency"

    choices = available_model_choices(root)
    assert not [model for model in choices if "codex" in model]
    assert choices.catalog.failures["codex"].text() == NOT_INSTALLED_LINE
    assert started == [] and downloads == []
    assert not (tmp_path / "runtime").exists()  # nothing created either


@pytest.mark.asyncio
async def test_overrides_and_the_host_codex_need_no_pinned_helper(tmp_path, monkeypatch, pinned, started):
    _bundle, downloads = pinned
    client = RuntimeClient(cwd=tmp_path)
    client.configure_discovery(ProjectConfig(async_tools=False))
    await client._engine("codex")
    assert launch(started[-1]) == (None, None)

    binary, manifest = tmp_path / "build" / "codex", tmp_path / "build" / "selection-manifest.json"
    monkeypatch.setenv("BELLO_CODEX_BINARY", str(binary))
    monkeypatch.setenv("BELLO_CODEX_SELECTION_MANIFEST", str(manifest))
    client = RuntimeClient(cwd=tmp_path)
    client.configure_discovery(ProjectConfig())
    await client._engine("codex")
    assert launch(started[-1]) == ([str(binary), "app-server", "--listen", "stdio://"], manifest)
    assert downloads == [] and not (tmp_path / "runtime").exists()


def test_bello_runtime_install_codex_installs_what_the_first_run_would(tmp_path, monkeypatch, pinned, started):
    bundle, downloads = pinned
    result = CliRunner().invoke(cli, ["runtime", "install", "codex"])
    assert result.exit_code == 0, result.output
    executable = tmp_path / "runtime" / "native-codex" / bundle.archive_sha256 / "bin" / "codex"
    assert result.output == ("Preparing Bello's pinned Codex helper (downloaded once if needed)... ready.\n"
                             f"Codex: {executable}\n")
    assert len(downloads) == 1
    # A run then finds it, and so does a listing.
    assert install.ensure_native_async()[0][0] == str(executable)
    root = project(tmp_path, None)
    monkeypatch.chdir(root)
    result = CliRunner().invoke(cli, ["runtime", "models", "--engine", "codex"])
    assert result.exit_code == 0, result.output
    assert started[-1]["command"][0] == str(executable)
    assert len(downloads) == 1


def test_bello_runtime_install_without_a_component_does_not_download_the_codex_helper(monkeypatch, pinned):
    _bundle, downloads = pinned
    monkeypatch.setattr("supervisor.runtime.install.install_worker", lambda: Path("/fixture/pi"))
    monkeypatch.setattr("supervisor.update_check._claude_is_installed", lambda: False)
    result = CliRunner().invoke(cli, ["runtime", "install"])
    assert result.exit_code == 0, result.output
    assert result.output == f"Pi runtime installed: {Path('/fixture/pi')}\n"  # the platform's own spelling of the path
    assert downloads == []


@pytest.mark.parametrize("saved, given, helper", [
    (None, {"async_tools": False, "no_need_for_context": {"enabled": False}}, False),
    ((False, False, False), {"async_tools": True}, True),
    ((False, False, False), {"log_distiller": {"enabled": True}}, True),
], ids=["switches off", "smart execution on", "log distiller on"])
def test_apply_checks_models_against_the_codex_of_the_settings_it_saves(
        tmp_path, pinned, started, other_engines, saved, given, helper):
    bundle, downloads = pinned
    install.ensure_native_selection()  # installed before, by a run
    root = project(tmp_path, saved)
    outcome = config_apply.apply_project_config(root, given, check=True)
    path = tmp_path / "runtime" / "native-codex" / bundle.archive_sha256
    assert launch(started[-1]) == (([str(path / "bin" / "codex"), "app-server", "--listen", "stdio://"],
                                    path / "selection-manifest.json") if helper else (None, None))
    assert not [issue for issue in outcome.issues if "helper" in issue.message]
    assert len(downloads) == 1


def test_models_of_other_engines_do_not_read_the_folders_settings(tmp_path, monkeypatch):
    calls = []

    class Client:
        def __init__(self, **kwargs):
            pass

        def configure_discovery(self, config):
            calls.append("configure_discovery")

        async def start(self):
            pass

        async def request(self, method, params):
            return {"data": []}

        async def stop(self):
            pass

    root = tmp_path / "project"
    (root / ".supervisor").mkdir(parents=True)
    (root / ".supervisor" / "config.json").write_text("{not json", encoding="utf-8")
    monkeypatch.chdir(root)
    monkeypatch.setattr("supervisor.runtime.client.RuntimeClient", Client)
    result = CliRunner().invoke(cli, ["runtime", "models", "--engine", "pi"])
    assert result.exit_code == 0, result.output
    assert calls == []
    result = CliRunner().invoke(cli, ["runtime", "models", "--engine", "codex"])
    assert result.exit_code == 1 and "invalid Bello config JSON" in result.output


def test_bello_runtime_install_codex_where_bello_pins_no_helper(monkeypatch, pinned):
    _bundle, downloads = pinned
    monkeypatch.setattr(install, "BUNDLES", {})
    monkeypatch.setattr(install, "ASYNC_BUNDLES", {})
    result = CliRunner().invoke(cli, ["runtime", "install", "codex"])
    assert result.exit_code == 0, result.output
    assert result.output.endswith("\nBello pins no Codex helper for this platform: runs start BELLO_CODEX_BINARY "
                                  "or the codex on PATH.\n")
    assert downloads == []


@pytest.mark.parametrize("context, listed_again", [(False, True), (True, False)],
                         ids=["another codex", "the same codex"])
def test_the_editor_lists_again_when_a_saved_change_starts_another_codex(
        tmp_path, monkeypatch, context, listed_again):
    import prompt_toolkit
    from prompt_toolkit.keys import Keys

    # Smart Execution off: with No Need For Context still on, the run keeps the same helper.
    config = ProjectConfig(async_tools=True, no_need_for_context=NoNeedForContextConfig(enabled=context))
    discoveries = []
    saved = []
    shown = []

    def discover(root):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()  # discovery runs a loop of its own (asyncio.run)
        discoveries.append(root)
        return ModelChoices((f"openai-codex/listed-{len(discoveries)}",))

    monkeypatch.setattr(editor, "sys", SimpleNamespace(
        stdin=SimpleNamespace(isatty=lambda: True), stdout=SimpleNamespace(isatty=lambda: True),
    ))
    monkeypatch.setattr(editor, "load_project_config", lambda root, create: config)
    monkeypatch.setattr(editor, "available_model_choices", discover)
    monkeypatch.setattr(editor, "_config_animations_enabled", lambda: False)
    monkeypatch.setattr(editor, "_prompt_toolkit_size", lambda get_app: (100, 30))
    monkeypatch.setattr(editor, "parameter_defs", lambda current, choices: (
        EditorParameter("async_tools", "async-tools", str(current.async_tools).lower(), (
            EditorOption("true", "async_tools", True), EditorOption("false", "async_tools", False))),
    ))
    monkeypatch.setattr(editor, "sync_runtime_config_fields", lambda root, current, fields: saved.append(fields))

    def render(current, state, path, choices, **kwargs):
        shown.append(choices)
        return [("", "editor")]

    monkeypatch.setattr(editor, "render_editor", render)

    class Application:
        def __init__(self, **kwargs):
            self.render = kwargs["layout"].container.content.text
            self.bindings = kwargs["key_bindings"].bindings

        def invalidate(self):
            self.render()

        def exit(self):
            pass

        def press(self, key, data=""):
            binding = next(binding for binding in self.bindings if binding.keys == (key,))
            binding.handler(SimpleNamespace(app=self, data=data))

        def run(self):
            async def session():  # as prompt_toolkit: the editor and its key handlers run in an event loop
                self.render()
                for key in (Keys.ControlM, Keys.Down, Keys.Down, Keys.ControlM):  # async-tools: false
                    self.press(key)
                self.press("q", "q")

            asyncio.run(session())

    monkeypatch.setattr(prompt_toolkit, "Application", Application)
    result = run_config_editor(tmp_path)
    assert result.async_tools is False
    assert saved == [("async_tools",)]
    assert discoveries == [tmp_path] * (2 if listed_again else 1)
    assert shown[-1] == (f"openai-codex/listed-{len(discoveries)}",)
