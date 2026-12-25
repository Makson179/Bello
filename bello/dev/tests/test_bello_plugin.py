from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from supervisor.runtime.bello_plugin import (
    BELLO_PLUGIN_NAME,
    BELLO_SKILL_IDS,
    BELLO_SKILL_NAMES,
    BelloPlugin,
    claude_code_has_bello_plugin,
    find_bello_plugin,
    is_bello_plugin_id,
    is_bello_skill,
)


PLUGIN = Path(__file__).resolve().parents[2] / "plugins" / "bello"


def _cached_plugin(home: Path, marketplace: str, plugin: str, manifest: str | None,
                   *, kind: str = ".codex-plugin") -> Path:
    version = home / "plugins" / "cache" / marketplace / plugin / "1.0.0"
    (version / kind).mkdir(parents=True)
    if manifest is not None:
        (version / kind / "plugin.json").write_text(manifest, encoding="utf-8")
    return version.parent


def test_constants_match_the_plugin_this_repository_ships() -> None:
    for kind in (".codex-plugin", ".claude-plugin"):
        manifest = json.loads((PLUGIN / kind / "plugin.json").read_text(encoding="utf-8"))
        assert manifest["name"] == BELLO_PLUGIN_NAME
    skills = sorted(path.name for path in (PLUGIN / "skills").iterdir() if (path / "SKILL.md").is_file())
    assert skills == sorted(BELLO_SKILL_NAMES)
    for name in BELLO_SKILL_NAMES:
        assert f"\nname: {name}\n" in (PLUGIN / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
    assert set(BELLO_SKILL_IDS) == {*BELLO_SKILL_NAMES, *(f"{BELLO_PLUGIN_NAME}:{name}" for name in BELLO_SKILL_NAMES)}


def test_names_of_bellos_plugin_and_skills() -> None:
    assert is_bello_plugin_id("bello@bello-marketplace") and is_bello_plugin_id("bello")
    assert not any(map(is_bello_plugin_id, ("bellow@m", "browser@bello", "_default", "")))
    assert all(map(is_bello_skill, ("bello:bello-delegate", "bello:anything", "bello-delegate", "bello-config-advisor")))
    assert not any(map(is_bello_skill, ("bellows", "other:bello-delegate", "bello-delegate-2")))


def test_detection_reads_configured_ids_and_cached_plugins(tmp_path: Path) -> None:
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "config.toml").write_text(
        '[plugins."bello@bello-marketplace"]\nenabled = true\n'
        '[plugins."bello@retired-marketplace"]\nenabled = false\n'
        '[plugins."browser@openai-bundled"]\nenabled = true\n'
        "[plugins._default]\nenabled = true\n",
        encoding="utf-8",
    )
    installed = _cached_plugin(home, "bello-marketplace", "bello", json.dumps({"name": "bello"}))
    renamed = _cached_plugin(home, "forks", "bello-dev", json.dumps({"name": "bello"}), kind=".claude-plugin")
    unreadable = _cached_plugin(home, "mirror", "bello", "{not json")
    _cached_plugin(home, "openai-bundled", "browser", json.dumps({"name": "browser"}))
    _cached_plugin(home, "forks", "bellows", json.dumps({"name": "bellows"}))
    before = sorted((path, path.stat().st_mtime_ns) for path in home.rglob("*"))

    found = find_bello_plugin(home)

    assert found.ids == ("bello-dev@forks", "bello@bello-marketplace", "bello@mirror", "bello@retired-marketplace")
    assert set(found.directories) == {installed, renamed, unreadable}
    assert sorted((path, path.stat().st_mtime_ns) for path in home.rglob("*")) == before


@pytest.mark.parametrize("config", ["[plugins\nbroken", 'plugins = ["bello@m"]\n', b"\xff\xfe\x00", "directory", None])
def test_detection_tolerates_missing_and_broken_files(tmp_path: Path, config: str | bytes | None) -> None:
    home = tmp_path / "codex-home"
    home.mkdir()
    if config == "directory":
        (home / "config.toml").mkdir()
    elif isinstance(config, bytes):
        (home / "config.toml").write_bytes(config)
    elif config is not None:
        (home / "config.toml").write_text(config, encoding="utf-8")
    (_cached_plugin(home, "m", "listed", "[]") / "1.0.0" / ".claude-plugin").mkdir()
    _cached_plugin(home, "m", "unnamed", json.dumps({"name": ["bello"]}))
    (_cached_plugin(home, "m", "folder", None) / "1.0.0" / ".codex-plugin" / "plugin.json").mkdir()
    _cached_plugin(home, "m", "deep", "[" * 100_000)
    (home / "plugins" / "cache" / "stray-file").write_text("not a marketplace", encoding="utf-8")

    assert find_bello_plugin(home) == BelloPlugin()
    assert find_bello_plugin(tmp_path / "missing-home") == BelloPlugin()


@pytest.mark.parametrize(("installed", "cached", "expected"), [
    ({"version": 2, "plugins": {"bello@bello-marketplace": [{"scope": "user"}]}}, False, True),
    ({"version": 2, "plugins": {"bello@bello-marketplace": [{"scope": "project"}]}}, True, True),
    ({"version": 1, "plugins": {"bello@bello-marketplace": {"version": "0.6.0"}}}, False, True),
    # Uninstalled: Claude Code clears its cache later.
    ({"version": 2, "plugins": {"other@bello-marketplace": [{"scope": "user"}]}}, True, False),
    ({"version": 2, "plugins": {"bello@bello-marketplace": []}}, True, False),
    # No list, or one that cannot be read: the cache answers.
    (None, True, True), (None, False, False), ("{not json", True, True), ("[]", True, True), ("[]", False, False),
    ({"plugins": ["bello@bello-marketplace"]}, False, False),
])
def test_claude_codes_own_list_decides_before_its_cache(tmp_path: Path, installed: object, cached: bool,
                                                        expected: bool) -> None:
    (tmp_path / "plugins").mkdir()
    if installed is not None:
        (tmp_path / "plugins" / "installed_plugins.json").write_text(
            installed if isinstance(installed, str) else json.dumps(installed), encoding="utf-8")
    if cached:
        _cached_plugin(tmp_path, "bello-marketplace", "bello", json.dumps({"name": "bello"}), kind=".claude-plugin")
    assert claude_code_has_bello_plugin(tmp_path) is expected


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_find_bello_plugin_never_blocks_on_a_named_pipe(tmp_path: Path) -> None:
    import threading

    home = tmp_path / "home"
    version = home / "plugins" / "cache" / "bello-marketplace" / "bello" / "0.8.1"
    version.mkdir(parents=True)
    os.mkfifo(home / "config.toml")
    os.mkfifo(version.parent.parent / "other-plugin-manifest")
    (version / ".codex-plugin").mkdir()
    os.mkfifo(version / ".codex-plugin" / "plugin.json")
    found: list[object] = []
    worker = threading.Thread(target=lambda: found.append(find_bello_plugin(home)), daemon=True)
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive() and found
    assert found[0].directories == (version.parent,)
