"""Old runtime versions are removed only when no Bello can be using them, and only inside the runtime folder.

Every test uses a temporary BELLO_RUNTIME_DIR with made-up version directories.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import time

from click.testing import CliRunner
import pytest

from supervisor.main import cli
from supervisor.runtime import claude_cli, native_codex_install, runtime_versions as versions
from supervisor.state import FileLock

OLD = "1" * 64
OTHER = "2" * 64
DAY = 86400


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    monkeypatch.setenv("BELLO_RUNTIME_DIR", str(root))
    return root


def _version(root: Path, component: str, name: str, *, used_days_ago: float | None, payload: int = 4096) -> Path:
    # Private folders, as Bello creates them: Windows installers refuse an inherited, shared ACL.
    native_codex_install._private_directory(root, parents=True)
    native_codex_install._private_directory(root / component)
    directory = root / component / name
    (directory / "bin").mkdir(parents=True, mode=0o700)
    (directory / "bin" / "tool").write_bytes(b"x" * payload)
    if used_days_ago is not None:
        marker = directory.parent / f".{name}.last-used"
        marker.touch()
        stamp = time.time() - used_days_ago * DAY
        os.utime(marker, (stamp, stamp))
    return directory


def _by_name(outcomes):
    return {outcome.name: outcome for outcome in outcomes}


def test_nothing_to_clean_reports_nothing(runtime):
    assert versions.remove_unused_versions() == []
    (runtime / "native-codex").mkdir(parents=True)
    assert versions.remove_unused_versions() == []


def test_an_old_unused_version_is_removed_and_the_pinned_one_kept(runtime):
    current = next(iter(native_codex_install.BUNDLES.values())).archive_sha256
    old = _version(runtime, "native-codex", OLD, used_days_ago=30)
    pinned = _version(runtime, "native-codex", current, used_days_ago=30)
    outcomes = _by_name(versions.remove_unused_versions())
    assert outcomes[OLD].removed and outcomes[OLD].size >= 4096 and not old.exists()
    assert not outcomes[current].removed and outcomes[current].reason == "this Bello's version"
    assert pinned.is_dir()
    # Lock and marker files stay; no set-aside copy is left behind.
    assert sorted(path.name for path in (runtime / "native-codex").iterdir()) == sorted(
        [current, f".{current}.last-used", f".{OLD}.last-used", f".{OLD}.lock"])


def test_a_recently_used_version_is_kept_until_it_ages(runtime):
    _version(runtime, "claude-code", OLD, used_days_ago=2)
    outcome, = versions.remove_unused_versions(["claude-code"])
    assert not outcome.removed and outcome.reason.startswith("last used ")
    later = time.time() + 6 * DAY
    outcome, = versions.remove_unused_versions(["claude-code"], now=later)
    assert outcome.removed


def test_a_version_without_a_marker_gets_one_and_a_full_grace_period(runtime):
    directory = _version(runtime, "pi", "a" * 20, used_days_ago=None)
    old = time.time() - 90 * DAY
    os.utime(directory, (old, old))  # installed long ago by a Bello that wrote no marker
    outcome, = versions.remove_unused_versions(["pi"])
    assert not outcome.removed and outcome.reason.startswith("no use recorded yet")
    assert (runtime / "pi" / f".{'a' * 20}.last-used").is_file() and directory.is_dir()
    outcome, = versions.remove_unused_versions(["pi"], now=time.time() + 3 * DAY)
    assert not outcome.removed and outcome.reason.startswith("no use recorded since ")
    outcome, = versions.remove_unused_versions(["pi"], now=time.time() + 8 * DAY)
    assert outcome.removed and not directory.exists()


def test_a_use_after_first_sight_counts_as_use(runtime):
    directory = _version(runtime, "native-codex", OLD, used_days_ago=None)
    versions.remove_unused_versions(["native-codex"])  # first sight
    versions.mark_in_use(directory)
    versions.release_all()
    outcome, = versions.remove_unused_versions(["native-codex"], now=time.time() + 3 * DAY)
    assert not outcome.removed and outcome.reason.startswith("last used ")


def test_a_version_in_use_by_a_running_bello_is_kept_however_old(runtime):
    directory = _version(runtime, "claude-code", OLD, used_days_ago=30)
    holder = subprocess.Popen(
        [sys.executable, "-c",
         "import sys, time; from pathlib import Path; from supervisor.runtime import runtime_versions as v; "
         "v.mark_in_use(Path(sys.argv[1])); print('held', flush=True); time.sleep(60)", str(directory)],
        stdout=subprocess.PIPE, text=True, env={**os.environ})
    try:
        assert holder.stdout.readline().strip() == "held"
        marker = runtime / "claude-code" / f".{OLD}.last-used"
        stamp = time.time() - 30 * DAY  # even with an old timestamp, the lock decides
        os.utime(marker, (stamp, stamp))
        outcome, = versions.remove_unused_versions(["claude-code"])
        assert not outcome.removed and outcome.reason == "in use by a running Bello" and directory.is_dir()
    finally:
        holder.kill()
        holder.wait()
    deadline = time.monotonic() + 30  # Windows releases a killed process's locks a moment later
    while True:
        outcome, = versions.remove_unused_versions(["claude-code"], now=time.time() + 30 * DAY)
        if outcome.removed or time.monotonic() > deadline:
            break
        time.sleep(0.1)
    assert outcome.removed and not directory.exists()


def test_a_version_marked_by_this_process_is_kept(runtime):
    directory = _version(runtime, "native-codex", OLD, used_days_ago=None)
    versions.mark_in_use(directory)
    versions.mark_in_use(directory)  # idempotent
    outcome, = versions.remove_unused_versions(["native-codex"], now=time.time() + 30 * DAY)
    assert not outcome.removed and outcome.reason == "in use by a running Bello"


def test_a_version_being_installed_is_kept(runtime):
    directory = _version(runtime, "native-codex", OLD, used_days_ago=30)
    with FileLock(runtime / "native-codex" / f".{OLD}.lock"):
        outcome, = versions.remove_unused_versions(["native-codex"])
    assert not outcome.removed and outcome.reason == "being installed or checked right now"
    assert directory.is_dir()


def test_a_directory_that_cannot_be_set_aside_is_kept(runtime, monkeypatch):
    directory = _version(runtime, "native-codex", OLD, used_days_ago=30)
    def refuse(*_args):
        raise PermissionError("in use")  # what Windows reports for a running executable inside
    monkeypatch.setattr(versions.os, "rename", refuse)
    outcome, = versions.remove_unused_versions(["native-codex"])
    assert not outcome.removed and outcome.reason == "in use (a file in it is open)" and directory.is_dir()


def test_nothing_outside_the_runtime_folder_or_its_patterns_is_touched(runtime, tmp_path):
    outside = tmp_path / "outside"
    (outside / "bin").mkdir(parents=True)
    (outside / "bin" / "precious").write_text("made-up file outside the runtime folder")
    folder = runtime / "native-codex"
    folder.mkdir(parents=True)
    try:
        (folder / OLD).symlink_to(outside, target_is_directory=True)  # a link with a version name
    except OSError:
        pytest.skip("this Windows account may not create symbolic links")
    (folder / f".{OLD}.last-used").touch()
    stamp = time.time() - 30 * DAY
    os.utime(folder / f".{OLD}.last-used", (stamp, stamp))
    (folder / "notes").mkdir()                          # not a version name
    (folder / ("3" * 63)).mkdir()                       # wrong length
    (runtime / "other" / OTHER).mkdir(parents=True)     # not a component folder
    (runtime / "claude-code").symlink_to(outside, target_is_directory=True)  # a linked component folder
    assert versions.remove_unused_versions(now=time.time() + 365 * DAY) == []
    assert (outside / "bin" / "precious").is_file() and (folder / OLD).is_symlink()
    assert (folder / "notes").is_dir() and (folder / ("3" * 63)).is_dir() and (runtime / "other" / OTHER).is_dir()


def test_stale_staging_is_removed_and_fresh_staging_kept(runtime):
    folder = runtime / "claude-code"
    stale, fresh, trash = folder / ".download-abc123", folder / ".download-def456", folder / f".trash-{OLD}-0f0f"
    for directory in (stale, fresh, trash):
        directory.mkdir(parents=True)
        (directory / "bundle.archive").write_bytes(b"partial")
    for directory in (stale, trash):
        stamp = time.time() - 2 * DAY
        os.utime(directory, (stamp, stamp))
    outcomes = _by_name(versions.remove_unused_versions(["claude-code"]))
    assert outcomes[stale.name].removed and outcomes[trash.name].removed and fresh.name not in outcomes
    assert not stale.exists() and not trash.exists() and fresh.is_dir()


def test_a_fresh_native_install_removes_old_helpers(runtime, monkeypatch, tmp_path):
    contents = {name: f"made-up {name}".encode() for name in native_codex_install._FILES
                if name != "selection-manifest.json"}
    files = {name: hashlib.sha256(value).hexdigest() for name, value in contents.items()}
    contents["selection-manifest.json"] = json.dumps({
        "binary_sha256": files["bin/codex"], "files": files, "feature": "bello_native_selection",
        "protocol": 1, "version": "0.0.0", "transport_timeout_seconds": 315}).encode()
    archive = tmp_path / "helper.tar.gz"
    with tarfile.open(archive, "w:gz") as stream:
        for name, value in contents.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(value)
            stream.addfile(entry, io.BytesIO(value))
    bundle = native_codex_install.NativeBundle(
        "https://github.com/Makson179/Bello/releases/download/test/helper.tar.gz",
        native_codex_install._sha256(archive),
        hashlib.sha256(contents["selection-manifest.json"]).hexdigest())
    monkeypatch.delenv("BELLO_CODEX_BINARY", raising=False)
    monkeypatch.delenv("BELLO_CODEX_SELECTION_MANIFEST", raising=False)
    monkeypatch.setattr(native_codex_install.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(native_codex_install.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(native_codex_install, "BUNDLES", {("Darwin", "arm64"): bundle})
    monkeypatch.setattr(native_codex_install, "ASYNC_BUNDLES", {("Darwin", "arm64"): bundle})
    monkeypatch.setattr(native_codex_install, "_download", lambda spec, target: shutil.copyfile(archive, target))
    old = _version(runtime, "native-codex", OLD, used_days_ago=30)
    recent = _version(runtime, "native-codex", OTHER, used_days_ago=1)
    command, _ = native_codex_install.ensure_native_selection()
    assert Path(command[0]).is_file() and not old.exists() and recent.is_dir()
    marker = runtime / "native-codex" / f".{bundle.archive_sha256}.last-used"
    assert marker.is_file() and str(marker) in versions._held  # held for this process's lifetime


def test_a_fresh_claude_code_install_removes_old_builds(runtime):
    payload = b"made-up official CLI bytes"
    release = claude_cli.OfficialCliRelease(
        cli_version="9.9.9", sdk_version="0.0.1", platform="linux-x64", binary="claude", size=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(), sdk_bundled_cli_version="9.9.8")
    old = _version(runtime, "claude-code", OLD, used_days_ago=30)
    installed = claude_cli._install(release, lambda spec, target: target.write_bytes(payload))
    assert installed.read_bytes() == payload and not old.exists()
    assert (runtime / "claude-code" / f".{release.sha256}.last-used").is_file()


def test_a_failed_install_removes_nothing(runtime):
    release = claude_cli.OfficialCliRelease(
        cli_version="9.9.9", sdk_version="0.0.1", platform="linux-x64", binary="claude", size=3,
        sha256="0" * 64, sdk_bundled_cli_version="9.9.8")
    old = _version(runtime, "claude-code", OLD, used_days_ago=30)
    with pytest.raises(claude_cli.ClaudeCliError):
        claude_cli._install(release, lambda spec, target: target.write_bytes(b"bad"))
    assert old.is_dir() and not (runtime / "claude-code" / f".{'0' * 64}.last-used").exists()


def test_a_fresh_pi_install_removes_old_runtimes(runtime, monkeypatch):
    from supervisor.runtime import install as pi_install

    destination = runtime / "pi" / ("b" * 20)
    ready = []
    monkeypatch.setattr(pi_install, "worker_directory", lambda: destination)
    monkeypatch.setattr(pi_install, "_installation_inputs", lambda: ("node", destination, destination))
    monkeypatch.setattr(pi_install, "_worker_ready", lambda node, path: bool(ready))
    monkeypatch.setattr(pi_install, "_install_worker",
                        lambda node, source, path: ready.append(path.mkdir(parents=True) or path) or path)
    old = _version(runtime, "pi", "a" * 20, used_days_ago=30)
    assert pi_install.ensure_worker() == destination
    assert not old.exists() and destination.is_dir()


def test_runtime_clean_prints_what_it_removed_kept_and_freed(runtime):
    _version(runtime, "native-codex", OLD, used_days_ago=30, payload=2_000_000)
    _version(runtime, "claude-code", OTHER, used_days_ago=1)
    result = CliRunner().invoke(cli, ["runtime", "clean"])
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert any(line.startswith(f"Removed native-codex {OLD[:12]}") for line in lines)
    assert any(line.startswith(f"Kept claude-code {OTHER[:12]}") and "last used" in line for line in lines)
    assert lines[-1].startswith("Freed ") and lines[-1].endswith(" MB.") and lines[-1] != "Freed 0.0 MB."
    assert not (runtime / "native-codex" / OLD).exists()


def test_runtime_clean_with_nothing_to_remove(runtime):
    result = CliRunner().invoke(cli, ["runtime", "clean"])
    assert result.exit_code == 0 and result.output.strip() == "Nothing to remove; freed 0.0 MB."


def _programs(monkeypatch, listed):
    """What `bello runtime clean --now` sees running (made-up command lines; None: cannot be listed)."""
    calls = []
    monkeypatch.setattr(versions, "running_programs", lambda: calls.append(1) or listed)
    return calls


def test_now_removes_versions_with_no_recorded_use_at_once(runtime, monkeypatch):
    calls = _programs(monkeypatch, [(4242, "/usr/bin/python3 -m http.server")])
    never_marked = _version(runtime, "native-codex", OLD, used_days_ago=None)
    first_seen = _version(runtime, "pi", "a" * 20, used_days_ago=None)
    versions.remove_unused_versions(["pi"])  # first sight: no use recorded since today
    outcomes = _by_name(versions.remove_unused_versions(at_once=True))
    assert outcomes[OLD].removed and outcomes["a" * 20].removed
    assert not never_marked.exists() and not first_seen.exists()
    assert calls == [1]  # listed once per cleanup


def test_now_keeps_the_wait_for_a_recent_recorded_use(runtime, monkeypatch):
    _programs(monkeypatch, [])
    directory = _version(runtime, "claude-code", OLD, used_days_ago=2)
    outcome, = versions.remove_unused_versions(["claude-code"], at_once=True)
    assert not outcome.removed and outcome.reason.startswith("last used ") and directory.is_dir()


def test_without_now_the_running_programs_are_never_listed(runtime, monkeypatch):
    calls = _programs(monkeypatch, [])
    _version(runtime, "native-codex", OLD, used_days_ago=None)
    outcome, = versions.remove_unused_versions(["native-codex"])
    assert not outcome.removed and outcome.reason.startswith("no use recorded yet") and calls == []


@pytest.mark.parametrize(("listed", "reason"), [
    ([(4242, f"/home/someone/.bello/runtime/native-codex/{OLD}/bin/codex app-server --listen stdio://")],
     "since a running program uses it (process 4242)"),
    ([(4243, f"C:\\Users\\someone\\.bello\\runtime\\native-codex\\{OLD}\\bin\\codex.exe app-server")],
     "since a running program uses it (process 4243)"),
    ([(4244, "/opt/venv/bin/python /opt/venv/bin/bello --task TASK.md")],
     "since Bello is running (process 4244)"),
    ([(4245, "/opt/venv/bin/python -m supervisor.process_fence")], "since Bello is running (process 4245)"),
    ([(4246, "/opt/venv/bin/python /opt/venv/bin/bello config")], "since Bello is running (process 4246)"),
    (None, "since the running programs could not be listed"),
])
def test_now_never_removes_what_may_still_be_in_use(runtime, monkeypatch, listed, reason):
    _programs(monkeypatch, listed)
    directory = _version(runtime, "native-codex", OLD, used_days_ago=None)
    outcome, = versions.remove_unused_versions(["native-codex"], at_once=True)
    assert not outcome.removed and directory.is_dir()
    assert outcome.reason.startswith("no use recorded yet (an older Bello may still use it); kept despite --now, ")
    assert reason in outcome.reason and "removable from " in outcome.reason


def test_now_still_keeps_a_version_a_running_bello_marks_or_installs(runtime, monkeypatch):
    _programs(monkeypatch, [])
    if versions.fcntl is not None:  # a mark that keeps the first-seen note, as a mark racing the note would
        marked = _version(runtime, "native-codex", OLD, used_days_ago=None)
        versions.remove_unused_versions(["native-codex"])  # first sight
        held = os.open(runtime / "native-codex" / f".{OLD}.last-used", os.O_RDWR)
        try:
            versions.fcntl.flock(held, versions.fcntl.LOCK_SH)
            outcome, = versions.remove_unused_versions(["native-codex"], at_once=True)
        finally:
            os.close(held)
        assert not outcome.removed and outcome.reason == "in use by a running Bello" and marked.is_dir()
    installing = _version(runtime, "claude-code", OTHER, used_days_ago=None)
    with FileLock(runtime / "claude-code" / f".{OTHER}.lock"):
        outcome, = versions.remove_unused_versions(["claude-code"], at_once=True)
    assert not outcome.removed and outcome.reason == "being installed or checked right now" and installing.is_dir()


def test_runtime_clean_now_removes_and_reports(runtime, monkeypatch):
    _programs(monkeypatch, [])
    _version(runtime, "native-codex", OLD, used_days_ago=None, payload=2_000_000)
    result = CliRunner().invoke(cli, ["runtime", "clean", "--now"])
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert any(line.startswith(f"Removed native-codex {OLD[:12]}") for line in lines)
    assert lines[-1].startswith("Freed ") and lines[-1] != "Freed 0.0 MB."
    assert "--now" in CliRunner().invoke(cli, ["runtime", "clean", "--help"]).output


@pytest.mark.parametrize(("command", "run"), [
    ("/usr/bin/python3 /home/someone/.local/bin/bello --task TASK.md", True),
    ("/Users/Some One/venv/bin/python /Users/Some One/venv/bin/bello", True),
    ('C:\\Users\\someone\\venv\\Scripts\\bello.exe "fix the login"', True),
    ("/opt/venv/bin/python -m supervisor.main --task TASK.md", True),
    ("/opt/venv/bin/python -m supervisor.process_fence", True),
    ("/opt/venv/bin/python /opt/venv/bin/bello describe /tmp/project", True),
    ("/opt/venv/bin/python /opt/venv/bin/bello ui /tmp/project --no-open", False),
    ("/opt/venv/bin/python /opt/venv/bin/bello runtime clean --now", False),
    ("/opt/venv/bin/python -m supervisor.main doctor", False),
    ("/opt/venv/bin/python -P -m supervisor.describer follow /tmp/project", False),
    ("vim notes-about-bello.md", False),
    ("echo Bello, the supervisor", False),
])
def test_a_bello_that_may_start_a_version_is_told_by_its_program_not_by_a_word(command, run):
    assert versions.may_start_versions(command) is run


def test_listed_programs_are_read_by_number_and_never_guessed():
    assert versions._numbered_lines([" 12 /bin/zsh", "345 /usr/bin/python3 -m x", ""], separator=None) == [
        (12, "/bin/zsh"), (345, "/usr/bin/python3 -m x")]
    assert versions._numbered_lines(["12\tC:\\Windows\\explorer.exe"], separator="\t") == [
        (12, "C:\\Windows\\explorer.exe")]
    assert versions._numbered_lines(["PID COMMAND", "12 /bin/zsh"], separator=None) is None
    assert versions._numbered_lines([], separator=None) is None


def test_this_computer_s_programs_can_be_listed_without_this_process():
    listed = versions.running_programs()
    if listed is None:
        pytest.skip("no process listing here")
    assert listed and all(isinstance(pid, int) and pid != os.getpid() for pid, _command in listed)
