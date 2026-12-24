"""A task given as text in the command: `bello "fix the login"`.

How the text is told apart from a file name and a command, where Bello keeps it,
and how the coder's workspace, resume, the run map and the reports use it.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import click
import pytest
from click.testing import CliRunner

from supervisor.main import cli
from supervisor.task_text import (TASK_TEXT_DIR, WORKSPACE_PATH, TaskTextError, is_task_text, is_task_text_relative,
                                  last_task_text, task_text_bytes, task_text_label, task_text_path, task_text_report,
                                  write_task_text)

TEXT = "fix the login"


# --------------------------------------------------------------------------- where the text is kept
def test_the_text_is_kept_once_under_its_own_hash_in_the_state_folder(tmp_path):
    path = write_task_text(tmp_path, "  fix the login \n\n")
    assert path == task_text_path(tmp_path, TEXT)
    assert path.parent == tmp_path / ".supervisor" / "controller" / "task"
    digest = hashlib.sha256(b"fix the login\n").hexdigest()
    assert path.name == f"TASK-{digest[:12]}.md" and path.read_bytes() == b"fix the login\n"
    # The same text finds the same file and leaves it alone; another text gets its own.
    before = path.stat().st_mtime_ns
    assert write_task_text(tmp_path, TEXT) == path and path.stat().st_mtime_ns == before
    other = write_task_text(tmp_path, "fix the logout")
    assert other != path and path.read_bytes() == b"fix the login\n"
    # Nothing in the project outside Bello's state folder.
    assert sorted(entry.name for entry in tmp_path.iterdir()) == [".supervisor"]
    assert not list(path.parent.glob(".*.tmp"))


@pytest.mark.parametrize("text", ["", "   ", "\n\t", "fix\x00it"])
def test_unusable_text_is_refused(tmp_path, text):
    with pytest.raises(TaskTextError):
        task_text_bytes(text)


def test_task_text_paths_are_recognised_only_in_their_folder(tmp_path):
    path = write_task_text(tmp_path, TEXT)
    assert is_task_text(tmp_path, path) and is_task_text_relative(path.relative_to(tmp_path))
    for relative in ("TASK.md", ".supervisor/TASK-0123456789ab.md", ".supervisor/controller/task/TASK.md",
                     ".supervisor/controller/task/TASK-0123456789AB.md", "x/.supervisor/controller/task/TASK-0123456789ab.md",
                     ".supervisor/controller/task/sub/TASK-0123456789ab.md"):
        assert not is_task_text_relative(relative), relative
    assert TASK_TEXT_DIR == Path(".supervisor/controller/task") and WORKSPACE_PATH == ".bello/TASK.md"
    assert not is_task_text(None, path) and not is_task_text(tmp_path, None)


def test_labels_quote_the_text_on_one_short_line(tmp_path):
    assert task_text_label("fix the login") == '"fix the login"'
    assert task_text_label('fix "the"\nlogin  now') == "\"fix 'the' login now\""
    long = task_text_label("word " * 40)
    assert len(long) == 62 and long.endswith('…"')
    path = write_task_text(tmp_path, TEXT)
    assert task_text_report(tmp_path, path, TEXT) == (
        f'"fix the login" (given in the command; kept in .supervisor/controller/task/{path.name})')


def test_a_plain_run_finds_the_last_task_text(tmp_path):
    assert last_task_text(tmp_path) is None
    path = write_task_text(tmp_path, TEXT)
    record = tmp_path / ".supervisor" / "controller" / "run.json"
    record.write_text(json.dumps({"task_path": str(path)}), encoding="utf-8")
    assert last_task_text(tmp_path) == path
    (tmp_path / "TASK.md").write_text("# Task\n", encoding="utf-8")
    record.write_text(json.dumps({"task_path": str(tmp_path / "TASK.md")}), encoding="utf-8")
    assert last_task_text(tmp_path) is None  # the last run had a task file: nothing changes
    record.write_text("{broken", encoding="utf-8")
    assert last_task_text(tmp_path) is None
    record.write_text(json.dumps({"task_path": str(path)}), encoding="utf-8")
    path.unlink()
    assert last_task_text(tmp_path) is None


# --------------------------------------------------------------------------- the command line
@pytest.fixture
def root(monkeypatch, tmp_path) -> SimpleNamespace:
    """The root command with the run body replaced by a recorder, in an empty project."""

    state = SimpleNamespace(calls=[])

    def run_body(ctx: click.Context, **kwargs: Any) -> None:
        state.calls.append(kwargs)

    monkeypatch.setattr("supervisor.process_fence.configure_worker", lambda: None)
    monkeypatch.setattr("supervisor.main._run_cli_body", run_body)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    state.project = project
    state.invoke = lambda *args: CliRunner().invoke(cli, list(args))
    return state


def test_text_with_a_space_is_the_task_and_options_may_follow_it(root):
    result = root.invoke(TEXT, "--no-ui", "--start-over")
    assert result.exit_code == 0, result.output
    call = root.calls[0]
    assert call["task_text"] == TEXT and call["task_path"] is None and call["start_over"] is True
    # Nothing is written while the command is read: the run keeps the text once it owns the folder.
    assert not (root.project / ".supervisor").exists()


def test_a_bare_switch_before_the_text_keeps_its_meaning(root):
    result = root.invoke("--start-over", TEXT, "--clean", "false")
    assert result.exit_code == 0, result.output
    assert root.calls[0]["start_over"] is True and root.calls[0]["clean"] is False
    assert root.calls[0]["task_text"] == TEXT


def test_text_after_a_double_dash_is_the_task(root):
    result = root.invoke("--no-ui", "--", "--fix the login")
    assert result.exit_code == 0, result.output
    assert root.calls[0]["task_text"] == "--fix the login"


def test_the_name_of_an_existing_file_is_the_task_file(root):
    (root.project / "TASK.md").write_text("# Task\n", encoding="utf-8")
    (root.project / "my task.md").write_text("# Task\n", encoding="utf-8")
    assert root.invoke("TASK.md", "--no-ui").exit_code == 0
    assert root.calls[-1]["task_path"] == Path("TASK.md") and root.calls[-1]["task_text"] is None
    # Even with a space in its name: an existing file wins over text.
    assert root.invoke("my task.md").exit_code == 0
    assert root.calls[-1]["task_path"] == Path("my task.md") and root.calls[-1]["task_text"] is None


@pytest.mark.parametrize("word", ["refactor", "TASK.md", "notes/task.md"])
def test_a_single_word_that_is_no_file_stays_an_unknown_command(root, word):
    result = root.invoke(word)
    assert result.exit_code == 2 and f"No such command '{word}'." in result.output
    assert 'bello "fix the login"' in result.output and root.calls == []


def test_a_long_text_is_a_task_whatever_the_file_system_says(root, monkeypatch):
    long_text = "fix " + "the login page " * 40
    assert root.invoke(long_text).exit_code == 0
    assert root.calls[-1]["task_text"] == long_text

    def refuse(self):
        raise OSError(63, "File name too long")

    # Python before 3.14 raises for such a name instead of answering False.
    monkeypatch.setattr(Path, "is_file", refuse)
    assert root.invoke(TEXT).exit_code == 0 and root.calls[-1]["task_text"] == TEXT


def test_a_mistyped_command_still_gets_its_suggestion(root):
    result = root.invoke("confg")
    assert result.exit_code == 2 and "Did you mean 'config'?" in result.output
    assert "at least two words" not in result.output


def test_commands_stay_commands(root):
    for args in (["ui", "--help"], ["config", "--help"], ["doctor", "--help"], ["runtime", "models", "--help"],
                 ["--no-ui", "update", "--help"]):
        result = root.invoke(*args)
        assert result.exit_code == 0, (args, result.output)
    assert root.calls == []


@pytest.mark.parametrize(("args", "message"), [
    (("fix", "the", "login"), "Give the task as one argument"),
    (("",), "the task text is empty"),
    (("   ",), "the task text is empty"),
    (("--task", "OTHER.md", TEXT), "either as text or with --task"),
    (("fix\x00 it",), "NUL"),
])
def test_unclear_task_arguments_are_refused_before_anything_starts(root, args, message):
    result = root.invoke(*args)
    assert result.exit_code == 2 and message in result.output
    assert root.calls == []


def test_a_task_file_named_twice_must_be_the_same_file(root):
    (root.project / "A.md").write_text("# A\n", encoding="utf-8")
    (root.project / "B.md").write_text("# B\n", encoding="utf-8")
    result = root.invoke("--task", "A.md", "B.md")
    assert result.exit_code == 2 and "Give the task once" in result.output
    assert root.invoke("--task", str(root.project / "A.md"), "A.md").exit_code == 0


def test_a_restart_names_the_task_text_s_own_file_with_task(root):
    stored = task_text_path(root.project, TEXT)
    # The watchdog restarts with the original arguments plus --task <the run's task file>.
    result = root.invoke(TEXT, "--start-over", "false", "--clean", "false", "--task", str(stored))
    assert result.exit_code == 0, result.output
    assert root.calls[0]["task_text"] == TEXT and root.calls[0]["task_path"] == stored


def test_help_names_both_forms():
    text = " ".join(CliRunner().invoke(cli, ["--help"]).output.split())
    assert '"TASK TEXT"' in text and "TASK.md" in text


# --------------------------------------------------------------------------- the run keeps the text
@pytest.fixture
def run_settings(monkeypatch, tmp_path) -> SimpleNamespace:
    """Run the root command in-process up to the controller; record the settings it gets."""

    state = SimpleNamespace(settings=[])
    monkeypatch.setattr("supervisor.process_fence.configure_worker", lambda: None)
    monkeypatch.setattr("supervisor.main._startup_update_gate", lambda: None)

    async def fake_run(settings):
        state.settings.append(settings)
        return 0

    monkeypatch.setattr("supervisor.main._run_bello", fake_run)
    monkeypatch.setattr("supervisor.main._run_async_cleanly", asyncio.run)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    state.project = project
    state.invoke = lambda *args: CliRunner().invoke(cli, ["--no-ui", *args])
    return state


def test_the_run_uses_the_kept_text_as_its_task_file(run_settings):
    result = run_settings.invoke(TEXT)
    assert result.exit_code == 0, result.output
    stored = task_text_path(run_settings.project, TEXT)
    assert run_settings.settings[0].task_path == stored and stored.read_text() == "fix the login\n"
    # Only Bello's state folder exists in the project.
    assert sorted(entry.name for entry in run_settings.project.iterdir()) == [".supervisor"]


def test_a_plain_run_resumes_the_last_task_text_and_an_explicit_task_wins(run_settings):
    stored = write_task_text(run_settings.project, TEXT)
    (run_settings.project / ".supervisor" / "controller" / "run.json").write_text(
        json.dumps({"task_path": str(stored)}), encoding="utf-8")
    assert run_settings.invoke().exit_code == 0
    assert run_settings.settings[-1].task_path == stored
    (run_settings.project / "TASK.md").write_text("# Task\n", encoding="utf-8")
    assert run_settings.invoke("--task", "TASK.md").exit_code == 0
    assert run_settings.settings[-1].task_path == Path("TASK.md")
    assert run_settings.invoke("fix the logout").exit_code == 0
    assert run_settings.settings[-1].task_path == task_text_path(run_settings.project, "fix the logout")


# --------------------------------------------------------------------------- the coder's workspace
def _init_repo(root: Path) -> None:
    from tests.test_workspace_snapshot import _init_repo as init

    init(root)


def test_the_coder_gets_a_read_only_copy_that_is_never_exported(tmp_path):
    from supervisor.workspace_snapshot import apply_snapshot_patch, create_workspace_snapshot

    (tmp_path / "app.py").write_text("value = 1\n", encoding="utf-8")
    _init_repo(tmp_path)
    source = write_task_text(tmp_path, TEXT)
    snapshot = create_workspace_snapshot(tmp_path, source)
    try:
        copy = snapshot.snapshot_root / WORKSPACE_PATH
        assert snapshot.task_path == copy.absolute() and snapshot.task_relative_path == WORKSPACE_PATH
        assert snapshot.task_source_relative_path == source.relative_to(tmp_path).as_posix()
        assert copy.is_file() and not copy.is_symlink() and copy.read_text() == "fix the login\n"
        assert copy.resolve().is_relative_to(snapshot.snapshot_root)
        if snapshot.runtime_exposure_mode == "symlink":
            assert stat.S_IMODE(copy.stat().st_mode) == 0o444
        assert snapshot.task_integrity_issue() is None and snapshot.runtime_integrity_issue() is None
        # The coder's work comes back; the copy never does.
        (snapshot.snapshot_root / "app.py").write_text("value = 2\n", encoding="utf-8")
        result = apply_snapshot_patch(snapshot)
        assert result.applied is True and set(result.changed_paths) == {"app.py"}
        assert not (tmp_path / ".bello").exists()
        assert (tmp_path / "app.py").read_text() == "value = 2\n"
    finally:
        snapshot.cleanup()


def test_a_changed_copy_is_restored_and_reported(tmp_path, monkeypatch):
    from supervisor import workspace_snapshot
    from supervisor.workspace_snapshot import create_workspace_snapshot

    # Windows also holds the copy open against writes; these checks are for a write that gets through.
    monkeypatch.setattr(workspace_snapshot, "_native_windows_runtime_controls_enabled", lambda: False)
    _init_repo(tmp_path)
    source = write_task_text(tmp_path, TEXT)
    snapshot = create_workspace_snapshot(tmp_path, source)
    try:
        copy = snapshot.snapshot_root / WORKSPACE_PATH
        copy.chmod(0o644)
        copy.write_text("do something else\n", encoding="utf-8")
        assert snapshot.task_integrity_issue() == "the coder workspace replaced or modified the isolated task copy"
        assert snapshot.restore_runtime_links() == ("task",)
        assert copy.read_text() == "fix the login\n" and snapshot.task_integrity_issue() is None
        assert snapshot.runtime_integrity_issue() == "the coder modified the isolated task copy during an action"
        copy.unlink()
        assert "task" in snapshot.restore_runtime_links() and copy.read_text() == "fix the login\n"
        # The kept text itself must not change during the run.
        source.write_text("other\n", encoding="utf-8")
        assert snapshot.task_integrity_issue() == "the original task text changed after the run started"
        source.unlink()
        assert snapshot.task_integrity_issue() == "the original task text is missing or unreadable"
    finally:
        snapshot.cleanup()


def test_the_copy_cannot_be_patched_into_the_project(tmp_path, monkeypatch):
    from supervisor import workspace_snapshot
    from supervisor.workspace_snapshot import SnapshotPatchError, apply_snapshot_patch, create_workspace_snapshot

    # As above: Windows' own guard would refuse the forged write before the patch could carry it.
    monkeypatch.setattr(workspace_snapshot, "_native_windows_runtime_controls_enabled", lambda: False)
    _init_repo(tmp_path)
    snapshot = create_workspace_snapshot(tmp_path, write_task_text(tmp_path, TEXT))
    try:
        copy = snapshot.snapshot_root / WORKSPACE_PATH
        copy.chmod(0o644)
        copy.write_text("forged\n", encoding="utf-8")
        with pytest.raises(SnapshotPatchError, match="task file is immutable"):
            apply_snapshot_patch(snapshot)
        assert not (tmp_path / ".bello").exists()
    finally:
        snapshot.cleanup()


def test_a_project_with_its_own_copy_path_is_refused(tmp_path):
    from supervisor.workspace_snapshot import WorkspaceSnapshotError, create_workspace_snapshot

    (tmp_path / ".bello").mkdir()
    (tmp_path / ".bello" / "TASK.md").write_text("mine\n", encoding="utf-8")
    with pytest.raises(WorkspaceSnapshotError, match="has its own .bello/TASK.md"):
        create_workspace_snapshot(tmp_path, write_task_text(tmp_path, TEXT))


def test_other_files_in_the_state_folder_stay_refused_as_tasks(tmp_path):
    from supervisor.workspace_snapshot import WorkspaceSnapshotError, create_workspace_snapshot

    for relative in (".supervisor/TASK.md", ".supervisor/controller/task/TASK.md",
                     ".supervisor/controller/TASK-0123456789ab.md"):
        task = tmp_path / relative
        task.parent.mkdir(parents=True, exist_ok=True)
        task.write_text("# Task\n", encoding="utf-8")
        with pytest.raises(WorkspaceSnapshotError, match="task path cannot be inside"):
            create_workspace_snapshot(tmp_path, task)


def test_verification_copies_check_the_task_copy(tmp_path):
    from supervisor.workspace_snapshot import create_verification_workspace_snapshot, create_workspace_snapshot

    _init_repo(tmp_path)
    coder = create_workspace_snapshot(tmp_path, write_task_text(tmp_path, TEXT))
    try:
        verification = create_verification_workspace_snapshot(coder.snapshot_root, source_snapshot=coder)
        try:
            assert (verification.snapshot_root / WORKSPACE_PATH).read_text() == "fix the login\n"
        finally:
            verification.cleanup()
    finally:
        coder.cleanup()


def test_the_recovery_record_keeps_where_the_text_lives(tmp_path):
    from supervisor import snapshot_recovery
    from supervisor.controller_recovery import RunOwner
    from supervisor.workspace_snapshot import WorkspaceSnapshotError, create_workspace_snapshot

    _init_repo(tmp_path)
    source = write_task_text(tmp_path, TEXT)
    with RunOwner(tmp_path):
        snapshot = create_workspace_snapshot(tmp_path, source)
        try:
            run_id = str(uuid4())
            authority = tmp_path / ".supervisor" / "controller" / "snapshot.json"
            digest = snapshot_recovery.persist_snapshot_authority(snapshot, authority, run_id=run_id)
            record = json.loads(authority.read_text(encoding="utf-8"))
            assert record["task_relative_path"] == WORKSPACE_PATH
            assert record["task_source_relative_path"] == source.relative_to(tmp_path).as_posix()
            restored = snapshot_recovery.restore_snapshot_authority(
                authority, run_id=run_id, expected_digest=digest, project_root=tmp_path)
            try:
                assert restored.task_source_relative_path == snapshot.task_source_relative_path
                assert restored.task_integrity_issue() is None
            finally:
                restored.close_windows_runtime_controls()
            source.write_text("changed\n", encoding="utf-8")
            with pytest.raises(WorkspaceSnapshotError, match="original task changed"):
                snapshot_recovery.restore_snapshot_authority(
                    authority, run_id=run_id, expected_digest=digest, project_root=tmp_path)
        finally:
            snapshot.cleanup()


# --------------------------------------------------------------------------- the run map
def _state(project: Path, task_hash: str | None) -> None:
    state = project / ".supervisor"
    state.mkdir(exist_ok=True)
    (state / "config.json").write_text(json.dumps({"task_hash": task_hash}), encoding="utf-8")


def test_the_map_reads_the_task_text_by_the_run_s_task_hash(tmp_path):
    from supervisor.ui.safe_files import RunFiles, is_allowed_state_path

    path = write_task_text(tmp_path, TEXT)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    files = RunFiles.for_project(tmp_path)
    assert is_allowed_state_path(f"controller/task/{path.name}")
    assert not is_allowed_state_path("controller/task/TASK.md")
    assert not is_allowed_state_path("controller/run.json")
    assert files.read_task_text(digest) == b"fix the login\n"
    assert files.read_task_text("0" * 64) is None and files.read_task_text(None) is None
    assert files.read_task_text(digest[:12]) is None
    # A file that does not match its name's hash is not shown.
    path.write_text("other\n", encoding="utf-8")
    assert files.read_task_text(digest) is None


def test_the_map_shows_a_task_text_that_appears_after_it_started(tmp_path):
    from supervisor.ui.engine import Engine
    from supervisor.ui.safe_files import RunFiles

    (tmp_path / ".supervisor").mkdir()
    engine = Engine(RunFiles.for_project(tmp_path))
    assert engine.builder.task_text is None and engine.run_file("task") == {"name": "task", "text": None}
    path = write_task_text(tmp_path, TEXT)
    _state(tmp_path, hashlib.sha256(path.read_bytes()).hexdigest())
    engine.step()
    assert engine.builder.task_text == "fix the login\n" and engine.builder.task_from_command is True
    assert engine.builder.run["task"]
    assert engine.run_file("task")["text"] == "fix the login\n"
    # A project TASK.md is still the task when the run's task is no task text.
    other = tmp_path / "other"
    (other / ".supervisor").mkdir(parents=True)
    # The map shows the file as it is: written in text mode on Windows, it would end in \r\n.
    (other / "TASK.md").write_bytes(b"# File task\n")
    plain = Engine(RunFiles.for_project(other))
    assert plain.builder.task_text == "# File task\n" and plain.builder.task_from_command is False


def test_the_map_follows_a_new_task_text_in_the_same_folder(tmp_path):
    from supervisor.ui.engine import Engine
    from supervisor.ui.safe_files import RunFiles

    first = write_task_text(tmp_path, TEXT)
    _state(tmp_path, hashlib.sha256(first.read_bytes()).hexdigest())
    engine = Engine(RunFiles.for_project(tmp_path))
    assert engine.builder.task_text == "fix the login\n" and engine.builder.task_from_command
    # The next run in the folder (a resume of the map) gives another text.
    second = write_task_text(tmp_path, "fix the logout")
    _state(tmp_path, hashlib.sha256(second.read_bytes()).hexdigest())
    engine.step()
    assert engine.builder.task_text == "fix the logout\n"
    assert engine.run_file("task")["text"] == "fix the logout\n"
    # A run with a task file leaves the heading alone.
    _state(tmp_path, "0" * 64)
    engine.step()
    assert engine.builder.task_text == "fix the logout\n"


def test_the_coder_panel_names_the_command_as_the_task_s_source():
    from supervisor.ui.mapbuilder import MapBuilder

    builder = MapBuilder(task_text=None, project_name="p")
    builder.set_task_text("fix the login\n", from_command=True)
    assert builder.task_from_command and builder.task_text == "fix the login\n"
    assert builder.task_hash == hashlib.sha256(b"fix the login\n").hexdigest()[:16]
    assert ["run", {"task": builder.run["task"]}] in builder._pending


# --------------------------------------------------------------------------- the reports
def _controller(project: Path, task: Path):
    from supervisor.controller import BelloController
    from supervisor.project_config import ProjectConfig

    return BelloController(project, task_path=task, project_config=ProjectConfig())


def test_the_settings_line_and_the_final_report_quote_the_text(tmp_path):
    path = write_task_text(tmp_path, TEXT)
    controller = _controller(tmp_path, path)
    controller.initialize_state()
    assert 'task="fix the login" ' in controller._runtime_settings_summary()
    assert controller._service("shutdown")._report_task() == (
        f'"fix the login" (given in the command; kept in .supervisor/controller/task/{path.name})')
    # The text is never saved as the folder's default task.
    saved = json.loads((tmp_path / ".supervisor" / "config.json").read_text(encoding="utf-8"))
    assert not saved.get("task") and saved["task_hash"] == hashlib.sha256(path.read_bytes()).hexdigest()
    (tmp_path / "TASK.md").write_text("# Task\n", encoding="utf-8")
    plain = _controller(tmp_path, tmp_path / "TASK.md")
    assert "task=TASK.md " in plain._runtime_settings_summary()
    assert plain._service("shutdown")._report_task() == str(tmp_path / "TASK.md")
