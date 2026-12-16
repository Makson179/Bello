"""Bello's own plugin, as the user installed it for Codex: found, never changed.

A Bello role that loaded this plugin would see the skills that launch Bello and
could start Bello inside Bello, so every engine keeps it from Bello's roles.
Detection only reads: a missing, unreadable or invalid file counts as no plugin.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import tomllib


BELLO_PLUGIN_NAME = "bello"
BELLO_SKILL_NAMES = ("bello-delegate", "bello-config-advisor")
# How engines list those skills: namespaced by the plugin's name (Codex and
# Claude Code plugin skills), or bare when copied into a skills directory.
BELLO_SKILL_IDS = (*(f"{BELLO_PLUGIN_NAME}:{name}" for name in BELLO_SKILL_NAMES), *BELLO_SKILL_NAMES)
_MANIFESTS = (Path(".codex-plugin", "plugin.json"), Path(".claude-plugin", "plugin.json"))


@dataclass(frozen=True)
class BelloPlugin:
    """Bello's plugin in one Codex home: its plugin ids and plugin-cache directories."""

    ids: tuple[str, ...] = ()
    directories: tuple[Path, ...] = ()


def is_bello_plugin_id(plugin_id: str) -> bool:
    """Whether a plugin id (``<plugin>@<marketplace>``) or name is Bello's plugin."""

    return plugin_id.partition("@")[0] == BELLO_PLUGIN_NAME


def is_bello_skill(name: str) -> bool:
    return name in BELLO_SKILL_IDS or name.startswith(BELLO_PLUGIN_NAME + ":")


def find_bello_plugin(codex_home: Path) -> BelloPlugin:
    """Bello's plugin in ``codex_home``.

    Ids: the ``[plugins]`` keys of ``config.toml`` whose plugin name is ``bello``,
    and ``<plugin>@<marketplace>`` of each directory below. Directories:
    ``plugins/cache/<marketplace>/<plugin>`` named ``bello`` (its id's plugin
    name), or holding a version whose Codex or Claude manifest names ``bello``.
    """

    ids = {plugin_id for plugin_id in _configured_plugins(codex_home / "config.toml")
           if is_bello_plugin_id(plugin_id)}
    directories = []
    for marketplace in _directories(codex_home / "plugins" / "cache"):
        for plugin in _directories(marketplace):
            if plugin.name == BELLO_PLUGIN_NAME or any(map(_names_bello, _directories(plugin))):
                directories.append(plugin)
                ids.add(f"{plugin.name}@{marketplace.name}")
    return BelloPlugin(tuple(sorted(ids)), tuple(directories))


def _configured_plugins(config: Path) -> list[str]:
    try:
        if not config.is_file():  # never block on a FIFO
            return []
        with config.open("rb") as stream:
            plugins = tomllib.load(stream).get("plugins")
    except (OSError, ValueError):
        return []
    return list(plugins) if isinstance(plugins, dict) else []


def _names_bello(version: Path) -> bool:
    for manifest in _MANIFESTS:
        try:
            if not (version / manifest).is_file():
                continue
            data = json.loads((version / manifest).read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue
        if isinstance(data, dict) and data.get("name") == BELLO_PLUGIN_NAME:
            return True
    return False


def _directories(path: Path) -> list[Path]:
    try:
        return sorted(child for child in path.iterdir() if child.is_dir())
    except OSError:
        return []
