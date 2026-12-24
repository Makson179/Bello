from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import supervisor.appserver as appserver_module
from supervisor.appserver import (
    AppServerClient,
    AppServerError,
    AppServerProtocolError,
    AppServerTimeoutError,
    _app_server_environment,
    _codex_home_from_environment,
    _create_isolated_codex_home,
)


def test_appserver_environment_drops_parent_codex_execution_context() -> None:
    source = {
        "PATH": "/usr/bin",
        "CODEX_HOME": "/tmp/codex-home",
        "CODEX_PERMISSION_PROFILE": ":danger-full-access",
        "CODEX_SANDBOX": "seatbelt",
        "CODEX_SANDBOX_NETWORK_DISABLED": "1",
        "CODEX_NETWORK_PROXY_ACTIVE": "1",
        "CODEX_THREAD_ID": "parent-thread",
    }

    result = _app_server_environment(source)

    assert result == {"PATH": "/usr/bin", "CODEX_HOME": "/tmp/codex-home"}


async def test_transport_restart_reuses_isolated_codex_home(tmp_path: Path) -> None:
    client = AppServerClient()
    client._isolated_codex_home = tmp_path
    calls: list[tuple[str, bool]] = []

    async def fake_stop(*, preserve_isolated_codex_home: bool = False) -> None:
        calls.append(("stop", preserve_isolated_codex_home))

    async def fake_start(*, reuse_isolated_codex_home: bool = False) -> None:
        calls.append(("start", reuse_isolated_codex_home))

    client.stop = fake_stop  # type: ignore[method-assign]
    client.start = fake_start  # type: ignore[method-assign]

    await client.restart()

    assert calls == [("stop", True), ("start", True)]
    assert client._isolated_codex_home == tmp_path


def test_windows_default_codex_home_uses_userprofile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = tmp_path / "windows-profile"
    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", True)

    result = _codex_home_from_environment(
        {"USERPROFILE": str(profile), "HOME": str(tmp_path / "posix-home")}
    )

    assert result == (profile / ".codex").resolve(strict=False)


def test_windows_default_codex_home_falls_back_to_home_drive_and_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = tmp_path / "drive-profile"
    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", True)

    result = _codex_home_from_environment(
        {
            "HOMEDRIVE": str(tmp_path),
            "HOMEPATH": "/drive-profile",
            "HOME": str(tmp_path / "git-bash-home"),
        }
    )

    assert result == (profile / ".codex").resolve(strict=False)


def test_windows_default_codex_home_falls_back_to_path_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = tmp_path / "path-home"
    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: profile))

    result = _codex_home_from_environment({"HOME": str(tmp_path / "git-bash-home")})

    assert result == (profile / ".codex").resolve(strict=False)


def test_posix_default_codex_home_preserves_home_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "posix-home"
    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", False)

    result = _codex_home_from_environment(
        {"HOME": str(home), "USERPROFILE": str(tmp_path / "windows-profile")}
    )

    assert result == (home / ".codex").resolve(strict=False)


def test_isolated_codex_home_preserves_configuration_but_not_user_rules(tmp_path: Path) -> None:
    source = tmp_path / "codex-home"
    source.mkdir()
    (source / "auth.json").write_text('{"token": "test"}\n', encoding="utf-8")
    (source / "config.toml").write_text('model = "gpt-test"\n', encoding="utf-8")
    (source / "skills").mkdir()
    (source / "rules").mkdir()
    (source / "rules" / "default.rules").write_text(
        'prefix_rule(pattern=["curl"], decision="allow")\n',
        encoding="utf-8",
    )

    isolated = _create_isolated_codex_home(source)
    try:
        assert (isolated / "auth.json").is_symlink() == (not appserver_module._IS_WINDOWS)
        assert (isolated / "config.toml").read_text(encoding="utf-8") == 'model = "gpt-test"\n'
        assert not (isolated / "config.toml").is_symlink()
        assert (isolated / "config.toml").stat().st_nlink == 1
        if not appserver_module._IS_WINDOWS:
            assert (isolated / "config.toml").stat().st_mode & 0o777 == 0o600
        assert (isolated / "skills").is_symlink() == (not appserver_module._IS_WINDOWS)
        assert (isolated / "rules").is_dir()
        assert not (isolated / "rules").is_symlink()
        assert list((isolated / "rules").iterdir()) == []
        assert (source / "rules" / "default.rules").exists()
    finally:
        shutil.rmtree(isolated)


def test_isolated_codex_home_windows_copy_is_independent_and_needs_no_symlinks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "codex-home"
    source.mkdir()
    auth = source / "auth.json"
    auth.write_text('{"token": "source"}\n', encoding="utf-8")
    auth_alias = source / "auth-alias.json"
    auth_alias.hardlink_to(auth)
    skills = source / "skills"
    skills.mkdir()
    (skills / "SKILL.md").write_text("source skill\n", encoding="utf-8")
    (source / "RULES").mkdir()
    (source / "RULES" / "unsafe.rules").write_text("allow all\n", encoding="utf-8")
    auth.chmod(0o444)

    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", True)
    isolated = _create_isolated_codex_home(source)
    try:
        assert not (isolated / "auth.json").is_symlink()
        assert not (isolated / "skills").is_symlink()
        assert (isolated / "skills" / "SKILL.md").read_text(encoding="utf-8") == "source skill\n"
        assert list((isolated / "rules").iterdir()) == []
        assert not (isolated / "rules" / "unsafe.rules").exists()

        (isolated / "auth.json").write_text('{"token": "isolated"}\n', encoding="utf-8")
        assert auth.read_text(encoding="utf-8") == '{"token": "source"}\n'
        assert auth_alias.read_text(encoding="utf-8") == '{"token": "source"}\n'
        assert (isolated / "auth.json").stat().st_ino != auth.stat().st_ino
    finally:
        appserver_module._remove_codex_home_tree(isolated)
        auth.chmod(0o644)

    assert not isolated.exists()


def test_isolated_codex_home_windows_skips_reconstructible_runtime_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "codex-home"
    source.mkdir()
    (source / "auth.json").write_text('{"token": "source"}\n', encoding="utf-8")

    package_junction = source / "Packages" / "standalone" / "current"
    package_junction.mkdir(parents=True)
    plugin_cache_junction = (
        source / "Plugins" / "CACHE" / "market" / "bundle" / "latest"
    )
    plugin_cache_junction.mkdir(parents=True)
    plugin_payload = (
        source
        / "Plugins"
        / "CACHE"
        / "market"
        / "bundle"
        / "1.2.3"
        / "SKILL.md"
    )
    plugin_payload.parent.mkdir(parents=True)
    plugin_payload.write_text("plugin skill\n", encoding="utf-8")
    nested_latest = plugin_payload.parent / "assets" / "latest"
    nested_latest.parent.mkdir()
    nested_latest.write_text("persistent payload\n", encoding="utf-8")
    ordinary_latest = (
        source / "Plugins" / "CACHE" / "market" / "ordinary" / "latest" / "SKILL.md"
    )
    ordinary_latest.parent.mkdir(parents=True)
    ordinary_latest.write_text("ordinary version\n", encoding="utf-8")
    plugin_state = source / "Plugins" / "data" / "bello.json"
    plugin_state.parent.mkdir(parents=True)
    plugin_state.write_text('{"enabled": true}\n', encoding="utf-8")
    lock_file = source / "Thread-Writer-Locks" / "active.lock"
    lock_file.parent.mkdir()
    lock_file.write_text("locked\n", encoding="utf-8")
    temp_lock = source / "TMP" / "arg0" / "active.lock"
    temp_lock.parent.mkdir(parents=True)
    temp_lock.write_text("locked\n", encoding="utf-8")
    dot_temp_lock = source / ".TMP" / "plugins.sync.lock"
    dot_temp_lock.parent.mkdir()
    dot_temp_lock.write_text("locked\n", encoding="utf-8")

    real_is_link = appserver_module.is_link_or_reparse
    simulated_reparse_entries = {package_junction, plugin_cache_junction}
    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", True)
    monkeypatch.setattr(
        appserver_module,
        "is_link_or_reparse",
        lambda path, stat_result=None: (
            path in simulated_reparse_entries
            or real_is_link(path, stat_result=stat_result)
        ),
    )

    isolated = _create_isolated_codex_home(source)
    try:
        assert (isolated / "auth.json").read_text(encoding="utf-8") == (
            '{"token": "source"}\n'
        )
        assert (isolated / "Plugins" / "data" / "bello.json").is_file()
        assert (
            isolated
            / "Plugins"
            / "CACHE"
            / "market"
            / "bundle"
            / "1.2.3"
            / "SKILL.md"
        ).is_file()
        assert (
            isolated
            / "Plugins"
            / "CACHE"
            / "market"
            / "bundle"
            / "1.2.3"
            / "assets"
            / "latest"
        ).is_file()
        assert (
            isolated
            / "Plugins"
            / "CACHE"
            / "market"
            / "ordinary"
            / "latest"
            / "SKILL.md"
        ).is_file()
        assert not (isolated / "Packages").exists()
        assert not (
            isolated / "Plugins" / "CACHE" / "market" / "bundle" / "latest"
        ).exists()
        assert not (isolated / "Thread-Writer-Locks").exists()
        assert not (isolated / "TMP").exists()
        assert not (isolated / ".TMP").exists()
    finally:
        appserver_module._remove_codex_home_tree(isolated)


def test_isolated_codex_home_windows_still_rejects_non_cache_plugin_reparse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "codex-home"
    plugin_state = source / "plugins" / "data"
    plugin_state.mkdir(parents=True)
    real_is_link = appserver_module.is_link_or_reparse

    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", True)
    monkeypatch.setattr(
        appserver_module,
        "is_link_or_reparse",
        lambda path, stat_result=None: (
            path == plugin_state or real_is_link(path, stat_result=stat_result)
        ),
    )

    with pytest.raises(AppServerError, match="reparse"):
        _create_isolated_codex_home(source)


def test_isolated_codex_home_windows_rejects_reparse_entries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "codex-home"
    skills = source / "skills"
    skills.mkdir(parents=True)
    (skills / "SKILL.md").write_text("skill\n", encoding="utf-8")
    real_is_link = appserver_module.is_link_or_reparse

    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", True)
    monkeypatch.setattr(
        appserver_module,
        "is_link_or_reparse",
        lambda path, stat_result=None: path == skills
        or real_is_link(path, stat_result=stat_result),
    )

    with pytest.raises(AppServerError, match="reparse"):
        _create_isolated_codex_home(source)


@pytest.mark.skipif(
    os.name != "nt", reason="requires native Windows filesystem semantics"
)
def test_isolated_codex_home_handles_native_codex_junctions_and_locked_files(
    tmp_path: Path,
) -> None:
    import ctypes
    from ctypes import wintypes

    source = tmp_path / "codex-home"
    source.mkdir()
    (source / "auth.json").write_text('{"token": "fixture"}\n', encoding="utf-8")
    (source / "config.toml").write_text('model = "gpt-test"\n', encoding="utf-8")
    plugin_state = source / "plugins" / "data" / "bello.json"
    plugin_state.parent.mkdir(parents=True)
    plugin_state.write_text('{"enabled": true}\n', encoding="utf-8")

    plugin_version = (
        source / "plugins" / "cache" / "openai-bundled" / "chrome" / "1.2.3"
    )
    plugin_version.mkdir(parents=True)
    (plugin_version / "SKILL.md").write_text("plugin skill\n", encoding="utf-8")
    package_version = source / "packages" / "standalone" / "1.2.3"
    package_version.mkdir(parents=True)

    junctions = (
        (
            source / "packages" / "standalone" / "current",
            package_version,
        ),
        (
            source / "plugins" / "cache" / "openai-bundled" / "chrome" / "latest",
            plugin_version,
        ),
    )
    for junction, target in junctions:
        junction.parent.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            [
                "cmd.exe",
                "/d",
                "/s",
                "/c",
                "mklink",
                "/J",
                str(junction),
                str(target),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode:
            pytest.skip(
                f"native junction creation unavailable: {result.stderr or result.stdout}"
            )

    lock_paths = (
        source / "thread-writer-locks" / "active.lock",
        source / "tmp" / "arg0" / "active.lock",
        source / ".tmp" / "plugins.sync.lock",
    )
    for lock_path in lock_paths:
        lock_path.parent.mkdir(parents=True)
        lock_path.write_text("locked\n", encoding="utf-8")

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    handles: list[int] = []
    try:
        for lock_path in lock_paths:
            handle = kernel32.CreateFileW(
                str(lock_path),
                0x80000000 | 0x40000000,
                0,
                None,
                3,
                0x80,
                None,
            )
            if handle == wintypes.HANDLE(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            handles.append(handle)

        isolated = _create_isolated_codex_home(source)
        try:
            assert (isolated / "auth.json").is_file()
            assert (isolated / "config.toml").is_file()
            assert (isolated / "plugins" / "data" / "bello.json").is_file()
            assert (
                isolated
                / "plugins"
                / "cache"
                / "openai-bundled"
                / "chrome"
                / "1.2.3"
                / "SKILL.md"
            ).is_file()
            assert not (isolated / "packages").exists()
            assert not (
                isolated / "plugins" / "cache" / "openai-bundled" / "chrome" / "latest"
            ).exists()
            assert not (isolated / "thread-writer-locks").exists()
            assert not (isolated / "tmp").exists()
            assert not (isolated / ".tmp").exists()
        finally:
            appserver_module._remove_codex_home_tree(isolated)
    finally:
        for handle in handles:
            kernel32.CloseHandle(handle)


def test_configured_windows_codex_home_root_link_is_rejected_before_resolution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "real-codex-home"
    source.mkdir()
    alias = tmp_path / "codex-home-link"
    try:
        alias.symlink_to(source, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"directory symlinks are unavailable: {exc}")
    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", True)

    configured = _codex_home_from_environment({"CODEX_HOME": str(alias)})

    assert configured == alias.absolute()
    with pytest.raises(AppServerError, match="cannot be a symlink, junction, or reparse"):
        _create_isolated_codex_home(configured)


def test_isolated_codex_home_windows_rejects_reserved_names(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "codex-home"
    source.mkdir()
    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", True)

    with pytest.raises(AppServerError, match="reserved Windows device name"):
        appserver_module._validate_windows_codex_home_names(source, ["CON.txt"])


def _codex_home_with_bello_plugin(tmp_path: Path) -> Path:
    """A user's Codex home with Bello's plugin, a sibling plugin from the same
    marketplace, another marketplace's plugin and a user skill."""
    source = tmp_path / "codex-home"
    (source / "skills" / "my-skill").mkdir(parents=True)
    (source / "skills" / "my-skill" / "SKILL.md").write_text("mine\n", encoding="utf-8")
    (source / "config.toml").write_text(
        '[plugins."bello@bello-marketplace"]\nenabled = true\n', encoding="utf-8"
    )
    bello = source / "plugins" / "cache" / "bello-marketplace" / "bello" / "0.8.1"
    (bello / ".codex-plugin").mkdir(parents=True)
    (bello / ".codex-plugin" / "plugin.json").write_text('{"name": "bello"}', encoding="utf-8")
    (bello / "skills" / "bello-delegate").mkdir(parents=True)
    (bello / "skills" / "bello-delegate" / "SKILL.md").write_text("start bello\n", encoding="utf-8")
    for plugin in ("bello-marketplace/sibling", "openai-bundled/browser"):
        skill = source / "plugins" / "cache" / plugin / "1.0" / "skills" / "tool" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"{plugin}\n", encoding="utf-8")
    (source / "plugins" / "data").mkdir()
    return source


def _tree(root: Path) -> dict[str, object]:
    """Every entry below ``root`` without following links: kind and content."""
    entries: dict[str, object] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            entries[relative] = ("link", os.readlink(path))
        elif path.is_dir():
            entries[relative] = "directory"
        else:
            entries[relative] = path.read_bytes()
    return entries


def _reachable(root: Path) -> set[Path]:
    """Every path Codex could reach from ``root``, following links."""
    found: set[Path] = set()
    for directory, names, files in os.walk(root, followlinks=True):
        found.update((Path(directory) / name).resolve() for name in [*names, *files])
    return found


def _assert_view_hides_only_bello(home: Path, source: Path) -> None:
    bello = (source / "plugins" / "cache" / "bello-marketplace" / "bello").resolve()
    assert not any(path.is_relative_to(bello) for path in _reachable(home))
    plugins = home / "plugins"
    assert not plugins.is_symlink() and not (plugins / "cache").is_symlink()
    assert not (plugins / "cache" / "bello-marketplace").is_symlink()
    assert [path.name for path in (plugins / "cache" / "bello-marketplace").iterdir()] == ["sibling"]
    for link in ("data", "cache/openai-bundled", "cache/bello-marketplace/sibling"):
        assert (plugins / link).is_symlink()
    for plugin in ("bello-marketplace/sibling", "openai-bundled/browser"):
        skill = plugins / "cache" / plugin / "1.0" / "skills" / "tool" / "SKILL.md"
        assert skill.read_text(encoding="utf-8") == f"{plugin}\n"
    assert (home / "skills").is_symlink() and not (home / "config.toml").is_symlink()
    assert (home / "config.toml").read_bytes() == (source / "config.toml").read_bytes()
    assert (home / "skills" / "my-skill" / "SKILL.md").read_text(encoding="utf-8") == "mine\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX homes link the user's Codex home")
def test_isolated_codex_home_hides_bellos_own_plugin_and_keeps_the_rest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", False)
    source = _codex_home_with_bello_plugin(tmp_path)
    before = _tree(source)

    isolated = _create_isolated_codex_home(source)
    try:
        _assert_view_hides_only_bello(isolated, source)
    finally:
        appserver_module._remove_codex_home_tree(isolated)

    assert _tree(source) == before


@pytest.mark.skipif(os.name == "nt", reason="POSIX homes link the user's Codex home")
def test_persistent_codex_home_converts_its_plugins_link_on_the_next_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", False)
    source = _codex_home_with_bello_plugin(tmp_path)
    bello = source / "plugins" / "cache" / "bello-marketplace" / "bello"
    parked = tmp_path / "not-installed-yet"
    bello.rename(parked)
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    home = appserver_module._prepare_persistent_codex_home(source, state / "codex-home")
    # Made before Bello's plugin was installed (or before this filtering).
    assert os.readlink(home / "plugins") == str(source.resolve() / "plugins")
    parked.rename(bello)
    before = _tree(source)

    assert appserver_module._prepare_persistent_codex_home(source, state / "codex-home") == home
    _assert_view_hides_only_bello(home, source)

    # The next start keeps correct links in place, drops a copy Codex wrote
    # into the view and links a marketplace added since.
    kept = (home / "plugins" / "cache" / "openai-bundled").lstat()
    (home / "plugins" / "cache" / "bello-marketplace" / "bello" / "0.9").mkdir(parents=True)
    (source / "plugins" / "cache" / "new-marketplace").mkdir()
    before = _tree(source)
    assert appserver_module._prepare_persistent_codex_home(source, state / "codex-home") == home
    _assert_view_hides_only_bello(home, source)
    assert (home / "plugins" / "cache" / "openai-bundled").lstat().st_ino == kept.st_ino
    assert (home / "plugins" / "cache" / "new-marketplace").is_symlink()
    assert _tree(source) == before


@pytest.mark.skipif(os.name == "nt", reason="POSIX homes link the user's Codex home")
def test_codex_home_without_bellos_plugin_keeps_todays_links(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", False)
    source = _codex_home_with_bello_plugin(tmp_path)
    shutil.rmtree(source / "plugins" / "cache" / "bello-marketplace" / "bello")
    state = tmp_path / "state"
    state.mkdir(mode=0o700)

    isolated = _create_isolated_codex_home(source)
    try:
        assert os.readlink(isolated / "plugins") == str(source.resolve() / "plugins")
    finally:
        appserver_module._remove_codex_home_tree(isolated)
    for _ in range(2):
        home = appserver_module._prepare_persistent_codex_home(source, state / "codex-home")
        assert os.readlink(home / "plugins") == str(source.resolve() / "plugins")


_USER_CONFIG = b'# my settings\nmodel = "gpt-test"\n\n[projects."/home/me/work"]\ntrust_level = "trusted"\n'
_TRUST_ENTRY = b'\n[projects."/tmp/bello-snapshot"]\ntrust_level = "trusted"\n'


@pytest.mark.skipif(os.name == "nt", reason="POSIX homes link the user's Codex home")
@pytest.mark.parametrize("write", ["append", "replace"])
def test_isolated_codex_home_copies_config_so_codex_writes_stay_in_the_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    write: str,
) -> None:
    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", False)
    source = tmp_path / "codex-home"
    source.mkdir()
    (source / "config.toml").write_bytes(_USER_CONFIG)

    isolated = _create_isolated_codex_home(source)
    try:
        config = isolated / "config.toml"
        assert not config.is_symlink() and config.read_bytes() == _USER_CONFIG
        assert config.stat().st_nlink == 1 and config.stat().st_mode & 0o777 == 0o600
        # Codex adds a trust entry for the project it starts in.
        if write == "append":
            with config.open("ab") as stream:
                stream.write(_TRUST_ENTRY)
        else:
            (isolated / "config.toml.tmp").write_bytes(_USER_CONFIG + _TRUST_ENTRY)
            os.replace(isolated / "config.toml.tmp", config)
        assert config.read_bytes() == _USER_CONFIG + _TRUST_ENTRY
        assert sorted(path.name for path in isolated.iterdir()) == ["config.toml", "rules"]
    finally:
        appserver_module._remove_codex_home_tree(isolated)

    assert (source / "config.toml").read_bytes() == _USER_CONFIG


@pytest.mark.skipif(os.name == "nt", reason="POSIX homes link the user's Codex home")
def test_isolated_codex_home_copies_a_linked_user_config_without_touching_its_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", False)
    dotfiles = tmp_path / "dotfiles" / "codex.toml"
    dotfiles.parent.mkdir()
    dotfiles.write_bytes(_USER_CONFIG)
    source = tmp_path / "codex-home"
    source.mkdir()
    (source / "config.toml").symlink_to(dotfiles)

    isolated = _create_isolated_codex_home(source)
    try:
        config = isolated / "config.toml"
        assert not config.is_symlink() and config.read_bytes() == _USER_CONFIG
        with config.open("ab") as stream:
            stream.write(_TRUST_ENTRY)
    finally:
        appserver_module._remove_codex_home_tree(isolated)

    assert dotfiles.read_bytes() == _USER_CONFIG
    assert os.readlink(source / "config.toml") == str(dotfiles)


@pytest.mark.skipif(os.name == "nt", reason="POSIX homes link the user's Codex home")
@pytest.mark.parametrize("missing", ["absent", "dangling"])
def test_isolated_codex_home_without_a_readable_config_file_starts_without_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    missing: str,
) -> None:
    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", False)
    source = tmp_path / "codex-home"
    source.mkdir()
    (source / "auth.json").write_text("{}\n", encoding="utf-8")
    if missing == "dangling":
        (source / "config.toml").symlink_to(tmp_path / "gone.toml")

    isolated = _create_isolated_codex_home(source)
    try:
        config = isolated / "config.toml"
        assert not config.exists() and not config.is_symlink()
        assert (isolated / "auth.json").is_symlink()
    finally:
        appserver_module._remove_codex_home_tree(isolated)


@pytest.mark.skipif(os.name == "nt", reason="POSIX homes link the user's Codex home")
@pytest.mark.parametrize("unusable", ["directory", "unreadable", "oversized"])
def test_isolated_codex_home_refuses_a_config_it_cannot_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    unusable: str,
) -> None:
    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", False)
    source = tmp_path / "codex-home"
    source.mkdir()
    config = source / "config.toml"
    if unusable == "directory":
        config.mkdir()
    else:
        config.write_bytes(_USER_CONFIG)
        if unusable == "unreadable":
            if os.geteuid() == 0:
                pytest.skip("root reads files of any mode")
            config.chmod(0)
        else:
            monkeypatch.setattr(appserver_module, "_CODEX_CONFIG_MAX_BYTES", len(_USER_CONFIG) - 1)
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    try:
        with pytest.raises(AppServerError, match="Codex config"):
            _create_isolated_codex_home(source, scratch_parent=scratch)
    finally:
        if unusable == "unreadable":
            config.chmod(0o600)
    # No half-built home is left, and no link to the user's config either.
    assert list(scratch.iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX homes link the user's Codex home")
def test_persistent_codex_home_replaces_a_linked_config_and_keeps_its_own_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", False)
    source = tmp_path / "codex-home"
    source.mkdir()
    (source / "config.toml").write_bytes(_USER_CONFIG)
    (source / "auth.json").write_text("{}\n", encoding="utf-8")
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    home = appserver_module._prepare_persistent_codex_home(source, state / "codex-home")
    config = home / "config.toml"
    # A home made before configs were copied linked the user's file.
    config.unlink()
    config.symlink_to(source.resolve() / "config.toml")
    auth = (home / "auth.json").lstat()

    assert appserver_module._prepare_persistent_codex_home(source, state / "codex-home") == home
    assert not config.is_symlink() and config.read_bytes() == _USER_CONFIG
    assert config.stat().st_mode & 0o777 == 0o600
    assert (home / "auth.json").lstat().st_ino == auth.st_ino

    # The run's own copy holds what Codex wrote; the next start keeps it.
    with config.open("ab") as stream:
        stream.write(_TRUST_ENTRY)
    (source / "config.toml").write_bytes(_USER_CONFIG + b"# edited later\n")
    assert appserver_module._prepare_persistent_codex_home(source, state / "codex-home") == home
    assert config.read_bytes() == _USER_CONFIG + _TRUST_ENTRY
    assert (source / "config.toml").read_bytes() == _USER_CONFIG + b"# edited later\n"

    # A linked config whose source is gone is dropped, not kept dangling.
    config.unlink()
    config.symlink_to(source.resolve() / "config.toml")
    (source / "config.toml").unlink()
    assert appserver_module._prepare_persistent_codex_home(source, state / "codex-home") == home
    assert not config.exists() and not config.is_symlink()


def test_windows_codex_home_copy_skips_bellos_own_plugin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(appserver_module, "_IS_WINDOWS", True)
    source = _codex_home_with_bello_plugin(tmp_path)
    bello = source / "plugins" / "cache" / "bello-marketplace" / "bello"
    state = tmp_path / "state"
    state.mkdir(mode=0o700)

    home = appserver_module._prepare_persistent_codex_home(source, state / "codex-home")
    copied = home / "plugins" / "cache" / "bello-marketplace" / "bello"
    assert not copied.exists()
    for plugin in ("bello-marketplace/sibling", "openai-bundled/browser"):
        skill = home / "plugins" / "cache" / plugin / "1.0" / "skills" / "tool" / "SKILL.md"
        assert skill.read_text(encoding="utf-8") == f"{plugin}\n"
    assert (home / "skills" / "my-skill" / "SKILL.md").read_text(encoding="utf-8") == "mine\n"
    assert not (home / "plugins").is_symlink()

    # A copy made before this filtering, or reinstalled into the copy, goes at the next start.
    shutil.copytree(bello, copied)
    assert appserver_module._prepare_persistent_codex_home(source, state / "codex-home") == home
    assert not copied.exists()
    assert (bello / "0.8.1" / ".codex-plugin" / "plugin.json").is_file()


async def test_request_times_out_without_appserver_response() -> None:
    class FakeStdin:
        def write(self, data):
            self.data = data

        async def drain(self):
            return None

    class FakeProcess:
        stdin = FakeStdin()

    client = AppServerClient()
    client.process = FakeProcess()  # type: ignore[assignment]

    with pytest.raises(AppServerTimeoutError) as exc_info:
        await client.request("model/list", {}, timeout=0.01)

    assert "app-server RPC model/list response timed out after 0.01s" in str(exc_info.value)


async def test_thread_list_and_turns_list_forward_query_fields() -> None:
    class RecordingClient(AppServerClient):
        def __init__(self) -> None:
            super().__init__()
            self.requests: list[tuple[str, dict, float]] = []

        async def request(self, method, params=None, *, timeout):
            self.requests.append((method, params, timeout))
            return {"data": []}

    client = RecordingClient()

    await client.thread_list(
        {
            "cwd": "/workspace",
            "archived": False,
            "sourceKinds": ["subAgent", "subAgentThreadSpawn"],
            "cursor": "next-page",
        },
        timeout=3.0,
    )
    await client.thread_turns_list(
        "child-1",
        limit=1,
        items_view="summary",
        cursor="older",
        sort_direction="desc",
        timeout=4.0,
    )

    assert client.requests == [
        (
            "thread/list",
            {
                "cwd": "/workspace",
                "archived": False,
                "sourceKinds": ["subAgent", "subAgentThreadSpawn"],
                "cursor": "next-page",
            },
            3.0,
        ),
        (
            "thread/turns/list",
            {
                "threadId": "child-1",
                "limit": 1,
                "itemsView": "summary",
                "cursor": "older",
                "sortDirection": "desc",
            },
            4.0,
        ),
    ]


async def test_reader_reports_oversized_stdout_line_without_hanging() -> None:
    errors: list[BaseException] = []
    reader = asyncio.StreamReader(limit=64)
    reader.feed_data(b'{"method":"notification","params":{"output":"' + (b"x" * 128) + b'"}}\n')
    reader.feed_eof()

    class FakeProcess:
        stdout = reader

    async def on_transport_error(error: BaseException) -> None:
        errors.append(error)

    client = AppServerClient(transport_error_handler=on_transport_error, stdout_limit=64)
    client.process = FakeProcess()  # type: ignore[assignment]
    pending = asyncio.get_running_loop().create_future()
    client._pending[1] = pending

    await asyncio.wait_for(client._read_loop(), timeout=0.5)

    assert len(errors) == 1
    assert isinstance(errors[0], AppServerProtocolError)
    assert "stdout line exceeded stream limit" in str(errors[0])
    assert pending.done()
    with pytest.raises(AppServerProtocolError):
        pending.result()


async def test_stderr_tail_sanitizes_credentials_before_retaining_them() -> None:
    class Chunks:
        def __init__(self):
            self.parts = iter([
                b"\x1b[31mupstream retry: Authorization: Bea",
                b"rer privatecredential\x1b[0m\r\n",
                b"https://name:pass@example.test/path?access_token=secret#private\n",
                b"api_key=hidden-value\nUTF8: \xe2",
                b"\x82\xac\nlast warning",
                b"",
            ])

        async def read(self, size):
            assert size == 4096
            return next(self.parts)

    client = AppServerClient()
    client.process = SimpleNamespace(stderr=Chunks())
    await client._drain_stderr()
    tail = client.stderr_tail
    assert "upstream retry" in tail
    assert "https://[REDACTED]@example.test/path" in tail
    assert "UTF8: €" in tail
    assert tail.endswith("last warning")
    for secret in ("privatecredential", "name:pass", "access_token=secret", "#private", "hidden-value", "\x1b"):
        assert secret not in tail


async def test_stderr_tail_is_bounded_and_drops_oversized_lines_without_stalling() -> None:
    reader = asyncio.StreamReader(limit=64)
    reader.feed_data(b"Authorization: Bearer " + b"s" * 20000 + b"\n")
    reader.feed_data(b"small after oversized\n")
    reader.feed_eof()
    client = AppServerClient()
    client.process = SimpleNamespace(stderr=reader)
    await asyncio.wait_for(client._drain_stderr(), timeout=0.5)
    assert client.stderr_tail == "[oversized stderr line omitted]\nsmall after oversized"
    for index in range(100):
        client._record_stderr_line(f"warning-{index}: " + "x" * 2000)
    assert len(client.stderr_tail) <= appserver_module.APP_SERVER_STDERR_TAIL_CHARS
    assert len(client._stderr_tail) <= appserver_module.APP_SERVER_STDERR_TAIL_LINES
    assert "warning-99:" in client.stderr_tail
    assert "warning-0:" not in client.stderr_tail


async def test_transport_eof_includes_sanitized_tail_without_changing_stdout_dispatch() -> None:
    stdout = asyncio.StreamReader()
    stdout.feed_data(b'{"method":"turn/started","params":{"turn":{"id":"ok"}}}\n')
    stdout.feed_eof()
    stderr = asyncio.StreamReader()
    stderr.feed_data(b"connection reset; api_key=secret-value\n")
    stderr.feed_eof()
    events = []
    errors = []
    client = AppServerClient(notification_handler=events.append, transport_error_handler=errors.append)
    client.process = SimpleNamespace(stdout=stdout, stderr=stderr)
    # Starting stdout first must not discard the last stderr diagnostic on EOF.
    reader_task = asyncio.create_task(client._read_loop())
    client._stderr_task = asyncio.create_task(client._drain_stderr())
    await asyncio.wait_for(reader_task, timeout=0.5)
    await client._stderr_task
    assert [event.raw for event in events] == [
        {"method": "turn/started", "params": {"turn": {"id": "ok"}}}
    ]
    assert len(errors) == 1
    assert str(errors[0]).startswith("app-server stream closed")
    assert "Recent app-server stderr:" in str(errors[0])
    assert "connection reset" in str(errors[0])
    assert "secret-value" not in str(errors[0])


async def test_open_stderr_does_not_delay_transport_failure_indefinitely() -> None:
    stdout = asyncio.StreamReader()
    stdout.feed_eof()
    stderr = asyncio.StreamReader()  # Deliberately never reaches EOF.
    errors = []
    client = AppServerClient(transport_error_handler=errors.append)
    client.process = SimpleNamespace(stdout=stdout, stderr=stderr)
    client._stderr_task = asyncio.create_task(client._drain_stderr())
    try:
        await asyncio.wait_for(client._read_loop(), timeout=0.5)
        assert len(errors) == 1
        assert not client._stderr_task.done()
    finally:
        client._stderr_task.cancel()
        await asyncio.gather(client._stderr_task, return_exceptions=True)


async def test_rpc_timeout_includes_stderr_diagnostics_without_secrets() -> None:
    class Stdin:
        def write(self, data):
            pass

        async def drain(self):
            return None

    client = AppServerClient()
    client.process = SimpleNamespace(stdin=Stdin())
    client._record_stderr_line("retrying upstream; access_token=hidden-secret")
    with pytest.raises(AppServerTimeoutError) as caught:
        await client.request("thread/read", {"threadId": "thread"}, timeout=0.01)
    assert "thread/read response timed out" in str(caught.value)
    assert "retrying upstream" in str(caught.value)
    assert "hidden-secret" not in str(caught.value)


async def test_stderr_does_not_retain_multiline_private_key_payload() -> None:
    stderr = asyncio.StreamReader()
    stderr.feed_data(
        b"failed reading key: -----BEGIN PRIVATE KEY-----\n"
        b"private-base64-first-line\nprivate-base64-second-line\n"
        b"-----END PRIVATE KEY-----\nnext useful warning\n"
    )
    stderr.feed_eof()
    client = AppServerClient()
    client.process = SimpleNamespace(stderr=stderr)
    await client._drain_stderr()
    assert client.stderr_tail == "failed reading key: [REDACTED]\nnext useful warning"
    assert not client._stderr_private_key_open
