"""Run map file access: the allowlist, the polling tailers, the thread journal,
live following in the engine, replay pacing, and the promise that the UI never
writes into a run folder.

Run folders are written by Bello's real writers (``StateStore`` and
``ActivityLog``, through ``tests.support.activity_story``) or byte by byte where a
test needs an exact layout. The engine is always driven by calling ``step()``.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import sqlite3
import stat
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from supervisor import state as state_module
from supervisor.activity import ActivityLog
from supervisor.state import ACTIVITY, StateStore
from supervisor.ui.engine import RUN_FILES, Engine
from supervisor.ui.safe_files import FileIdentity, RunFiles, UnsafePath, is_allowed_state_path
from supervisor.ui.sources import ReplayReader, RunReader
from supervisor.ui.tailers import HEAD_BYTES, DocWatcher, JournalReader, JsonlTailer
from tests.support import activity_story
from tests.support.activity_story import CODER, START, write_run

try:  # POSIX only; used to prove the UI never takes a lock
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

pytestmark = pytest.mark.filterwarnings("ignore:Pydantic serializer warnings")
symlinks = pytest.mark.skipif(os.name == "nt", reason="symlinks need extra privileges on Windows")

TURN = "turn-live-1"
SECRET = "SECRET-INSTRUCTIONS-0451"
SUMMARY_KEYS = {"engine", "model", "effort", "role", "parent", "closed", "ephemeral", "last_turn_status"}
JOURNAL_THREADS = {
    CODER: {
        "engine": "codex", "qualifiedModel": "openai-codex/gpt-6.2-sol", "model": "gpt-6.2-sol", "effort": "high",
        "belloRole": "coder", "parentThreadId": None, "lastTurnStatus": "completed",
        "instructions": SECRET, "developerInstructions": SECRET, "baseInstructions": SECRET,
        "transcript": [{"role": "user", "content": SECRET}],
        "turns": [{"id": "t1", "items": [{"type": "agentMessage", "text": SECRET}]}],
    },
    activity_story.SUB1: {
        "engine": "claude-code", "qualifiedModel": "claude-code/claude-sonnet-5", "effort": "medium",
        "belloRole": "subagent", "parentThreadId": CODER, "ephemeral": True, "closed": True,
        "messages": [{"role": "assistant", "content": SECRET}], "systemPrompt": SECRET,
    },
}
JOURNAL_SUMMARIES = {
    CODER: {"engine": "codex", "model": "openai-codex/gpt-6.2-sol", "effort": "high", "role": "coder", "parent": None,
            "closed": False, "ephemeral": False, "last_turn_status": "completed"},
    activity_story.SUB1: {"engine": "claude-code", "model": "claude-code/claude-sonnet-5", "effort": "medium",
                        "role": "subagent", "parent": CODER, "closed": True, "ephemeral": True, "last_turn_status": None},
}
JOURNAL_TOOLS = [(CODER, "call-1", "completed"), (activity_story.SUB1, "call-2", "running")]


# --------------------------------------------------------------------------- helpers

@pytest.fixture(autouse=True)
def private_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The journal reader's private copies land here, inside tmp_path."""

    path = tmp_path / "systmp"
    path.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(path))
    return path


@pytest.fixture
def run(tmp_path: Path) -> SimpleNamespace:
    project = tmp_path / "proj"
    state = project / ".supervisor"
    state.mkdir(parents=True)
    return SimpleNamespace(project=project, state=state, files=RunFiles.for_project(project))


def _premise(condition: bool, message: str) -> None:
    """A broken premise is an error, never a quiet pass."""

    if not condition:
        raise RuntimeError(f"test premise failed: {message}")


def _jsonl(*records: dict[str, Any]) -> bytes:
    return b"".join(json.dumps(record).encode("utf-8") + b"\n" for record in records)


def _offsets(data: bytes) -> list[int]:
    """Byte offset of every complete line."""

    out, position = [], 0
    for line in data.split(b"\n")[:-1]:
        out.append(position)
        position += len(line) + 1
    return out


def _pin_mtime(path: Path, seconds: int) -> None:
    ns = seconds * 1_000_000_000
    os.utime(path, ns=(ns, ns))


def _read_or_refused(files: RunFiles, relative: str) -> bytes | str | None:
    try:
        return files.read(relative)
    except UnsafePath:
        return "refused"


def _tree(root: Path, *, skip: frozenset[str] = frozenset()) -> dict[str, tuple[Any, ...]]:
    """Every entry under *root*: kind, size, mtime, inode and (for files) a content hash."""

    entries: dict[str, tuple[Any, ...]] = {}
    info = root.lstat()
    entries["."] = ("d", info.st_mtime_ns, info.st_ino)
    for directory, dirnames, filenames in os.walk(root):
        here = Path(directory)
        dirnames[:] = sorted(name for name in dirnames if not (here == root and name in skip))
        for name in [*dirnames, *sorted(filenames)]:
            path = here / name
            info = path.lstat()
            relative = path.relative_to(root).as_posix()
            if stat.S_ISREG(info.st_mode):
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                entries[relative] = ("f", info.st_size, info.st_mtime_ns, info.st_ino, digest)
            else:
                entries[relative] = (stat.filemode(info.st_mode)[0], info.st_mtime_ns, info.st_ino)
    return entries


def _changes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    return {key: (before.get(key), after.get(key)) for key in sorted(before.keys() | after.keys())
            if before.get(key) != after.get(key)}


def _journal(state: Path, threads: dict[str, dict[str, Any]], *, tools=JOURNAL_TOOLS,
             keep_open: bool = False) -> sqlite3.Connection | None:
    """A WAL-mode runtime journal like the runtime's ``engines/runtime.sqlite3``."""

    engines = state / "engines"
    engines.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(engines / "runtime.sqlite3")
    try:
        _premise(connection.execute("PRAGMA journal_mode=wal").fetchone()[0] == "wal", "the journal is in WAL mode")
        connection.execute("CREATE TABLE threads(id TEXT PRIMARY KEY, data TEXT)")
        connection.execute("CREATE TABLE tools(thread_id TEXT, call_id TEXT PRIMARY KEY, status TEXT)")
        connection.executemany("INSERT INTO threads VALUES (?, ?)", [(key, json.dumps(value)) for key, value in threads.items()])
        connection.executemany("INSERT INTO tools VALUES (?, ?, ?)", list(tools))
        connection.commit()
    except BaseException:
        connection.close()
        raise
    if keep_open:
        return connection
    connection.close()
    return None


class _FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class _RunClock:
    """The writer clock of tests.support.activity_story: seconds after START."""

    def __init__(self, seconds: float = 0.0) -> None:
        self.now = START + seconds

    def __call__(self) -> float:
        return self.now


def _attach(project: Path, store: StateStore, *, at: float, **meta: Any) -> activity_story.Writer:
    """A real writer continuing an existing folder (after a resume or a fresh init)."""

    writer = activity_story.Writer.__new__(activity_story.Writer)
    writer.project = project
    writer.store = store
    writer.clock = _RunClock(at)
    writer.activity = ActivityLog(store.path(ACTIVITY), enabled=True, clock=writer.clock)
    writer.seq = store.max_event_sequence()
    writer.activity.arm(**meta)
    return writer


def _coder_starts(writer: activity_story.Writer, thread: str = CODER, *, at: float = 1, turn: str = TURN) -> None:
    writer.at(at)
    writer.thread(thread, model="openai-codex/gpt-6.2-sol", effort="high", role="coder")
    writer.activity.bind("coder", thread, generation=0)
    writer.note("turn/started", {"threadId": thread, "turnId": turn, "turn": {"id": turn, "status": "inProgress"}},
                thread=thread, turn=turn)


def _command(item_id: str, *, done: bool) -> dict[str, Any]:
    item = {"id": item_id, "type": "commandExecution", "command": "/bin/zsh -lc 'npm test'", "cwd": "/w"}
    if done:
        item.update(status="completed", exitCode=0, durationMs=3000, aggregatedOutput="# tests 4\n# pass 4\n# fail 0\n")
    else:
        item["status"] = "inProgress"
    return item


class _Client:
    """The page's model (static/model.js ``apply``) for rows, edges, agents and now markers."""

    def __init__(self, snapshot: dict[str, Any]) -> None:
        snapshot = copy.deepcopy(snapshot)
        self.rows = snapshot["rows"]
        self.by_id = {row["id"]: row for row in self.rows}
        self.edges = snapshot["edges"]
        self.now = snapshot["now"]
        self.agents = {agent["id"]: agent for agent in snapshot["agents"]}

    def apply(self, ops: list[Any]) -> None:
        for op in copy.deepcopy(ops):
            kind = op[0]
            if kind == "row":
                if op[1]["id"] in self.by_id:
                    raise RuntimeError(f"row {op[1]['id']} was sent twice")
                self.rows.append(op[1])
                self.by_id[op[1]["id"]] = op[1]
            elif kind == "upd" and op[1] in self.by_id:
                self.by_id[op[1]].update(op[2])
            elif kind == "edge":
                self.edges.append(op[1])
            elif kind == "agent":
                self.agents.setdefault(op[1]["id"], {}).update(op[1])
            elif kind == "now":
                self.now = op[1]


def _row_ops(ops: list[Any]) -> list[str]:
    return [op[1]["id"] for op in ops if op[0] == "row"]


# =========================================================================== 1. safe_files

ALLOWED_STATE_PATHS = [
    "config.json", "run_checkpoint.json", "HEALTH.json", "runtime_metrics.json", "PROGRESS.md", "DECISIONS.md",
    "LAST_ACTION.md", "HANDOFF.md", "FINAL_REPORT.md", "events.jsonl", "log.jsonl", "runtime_trace.jsonl",
    "supervisor_wakes.jsonl", "activity.jsonl", "engines/runtime.sqlite3", "engines/runtime.sqlite3-wal",
    "engines/runtime.sqlite3.export.json", "engines/claude/threads.json", "engines/commands/sessions.json",
    "engines/pi/threads/thread-1.json", "engines/pi/threads/019a.B_c-d.json",
    "previous_runs/run1/task.md", "previous_runs/run1/FINAL_REPORT.md", "previous_runs/run123456/task.md",
]
REFUSED_STATE_PATHS = [
    # credentials and git configuration bytes
    "engines/codex/codex-home/auth.json", "engines/codex/codex-home", "engines/codex", "engines/codex/threads.json",
    "engines/codex/sessions/rollout.jsonl", "codex-home/auth.json", "engines/pi/threads/../../codex/codex-home/auth.json",
    "controller/snapshot.json", "controller/snapshot-apply.json", "controller/snapshot",
    # Bello's lock files
    "events.jsonl.lock", "config.json.lock", "activity.jsonl.lock", "controller/lifetime.lock",
    "engines/pi/threads/x.json.lock",
    # traversal, absolute paths, Windows separators, empty or odd parts
    "../x", "../.supervisor/config.json", "..", ".", "./config.json", "engines/./claude/threads.json",
    "engines//claude/threads.json", "config.json/", "/abs", "/etc/passwd", "/config.json",
    "engines\\claude\\threads.json", "engines/claude\\threads.json", "..\\x", "",
    # not on the list
    "agent-settings.json", "engines/runtime.sqlite3-shm", "engines/pi/threads/sub/x.json", "engines/pi/threads/.json",
    "engines/pi/threads/bad name.json", "previous_runs/run1/TASK.md", "previous_runs/runX/task.md",
    "previous_runs/run1234567/task.md", "previous_runs/run1/notes.md", "recovery/run1/events.jsonl",
    "CONFIG.JSON", "config.json\x00", "TASK.md", "GOAL_MAP.md",
]


@pytest.mark.parametrize("relative", ALLOWED_STATE_PATHS)
def test_allowlist_accepts_the_documented_run_files(relative: str) -> None:
    assert is_allowed_state_path(relative)


@pytest.mark.parametrize("relative", REFUSED_STATE_PATHS)
def test_allowlist_refuses_everything_else(relative: str) -> None:
    assert not is_allowed_state_path(relative)


def test_refused_files_cannot_be_read_even_when_they_exist(run: SimpleNamespace) -> None:
    present = {
        "engines/codex/codex-home/auth.json": b'{"OPENAI_API_KEY": "sk-secret"}',
        "engines/codex/threads.json": b'{"secret": 1}',
        "controller/snapshot.json": b'{"git": "secret"}',
        "controller/snapshot-apply.json": b'{"git": "secret"}',
        "events.jsonl.lock": b"",
        "agent-settings.json": b"{}",
    }
    for relative, data in present.items():
        path = run.state / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    for relative in [*present, "../proj/.supervisor/agent-settings.json", "/etc/hosts",
                     "engines\\codex\\codex-home\\auth.json", ""]:
        for call in (run.files.read, run.files.stat, run.files.path):
            with pytest.raises(UnsafePath):
                call(relative)


def test_read_honors_offset_and_limit(run: SimpleNamespace) -> None:
    data = b"0123456789abcdef" * (160 * 1024)  # 2.5 MiB: more than one internal read
    (run.state / "events.jsonl").write_bytes(data)
    files = run.files
    assert files.read("events.jsonl") == data
    assert files.read("events.jsonl", limit=10) == data[:10]
    assert files.read("events.jsonl", offset=100, limit=7) == data[100:107]
    span = 2 * 1024 * 1024 + 3
    assert files.read("events.jsonl", offset=1, limit=span) == data[1:1 + span]
    assert files.read("events.jsonl", offset=len(data) - 4) == data[-4:]
    assert files.read("events.jsonl", offset=len(data) + 10) == b""
    assert files.read("events.jsonl", limit=0) == b""
    assert files.read("events.jsonl", limit=-5) == b""
    assert files.read("events.jsonl", limit=10**12) == data  # clamped to the maximum, not an error
    assert files.stat("events.jsonl").st_size == len(data)
    # Allowed but absent, also below a missing directory.
    assert files.read("log.jsonl") is None and files.stat("log.jsonl") is None
    assert files.read("engines/claude/threads.json") is None


def test_exists_requires_a_plain_state_directory(tmp_path: Path) -> None:
    project = tmp_path / "p"
    project.mkdir()
    assert RunFiles.for_project(project).exists() is False
    (project / ".supervisor").write_text("not a folder", encoding="utf-8")
    assert RunFiles.for_project(project).exists() is False
    (project / ".supervisor").unlink()
    (project / ".supervisor").mkdir()
    assert RunFiles.for_project(project).exists() is True
    by_state = RunFiles.for_project(project / ".supervisor")
    assert (by_state.state_dir, by_state.project_root) == (project / ".supervisor", project)


@symlinks
def test_a_symlinked_run_file_never_yields_its_target(run: SimpleNamespace, tmp_path: Path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_bytes(b'{"secret": "TARGET-BYTES"}\n')
    refused = run.state / "engines" / "codex" / "codex-home" / "auth.json"
    refused.parent.mkdir(parents=True)
    refused.write_bytes(b'{"secret": "TARGET-BYTES"}\n')
    # Links to a file outside, and allowed names aliasing a refused file inside the run folder.
    links = {"events.jsonl": outside, "config.json": outside, "FINAL_REPORT.md": outside,
             "HANDOFF.md": refused, "activity.jsonl": refused}
    for name, target in links.items():
        os.symlink(target, run.state / name)

    for name in links:
        assert _read_or_refused(run.files, name) in ("refused", None, b"")
    batch = JsonlTailer(run.files, "events.jsonl").poll()
    assert batch.records == [] and batch.reason.startswith("unsafe")
    assert DocWatcher(run.files, "config.json").poll() == (False, None)
    records = RunReader(run.files).poll().records
    assert all("TARGET-BYTES" not in json.dumps(record.data) for record in records)
    engine = Engine(run.files)
    engine.step()
    views = [engine.snapshot(), *(engine.run_file(name) for name in RUN_FILES)]
    assert "TARGET-BYTES" not in json.dumps(views)


@symlinks
def test_a_symlinked_directory_inside_the_run_folder_is_refused(run: SimpleNamespace, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "claude").mkdir(parents=True)
    (elsewhere / "claude" / "threads.json").write_text('{"secret": "TARGET-BYTES"}', encoding="utf-8")
    (elsewhere / "run1").mkdir()
    (elsewhere / "run1" / "task.md").write_text("TARGET-BYTES", encoding="utf-8")
    os.symlink(elsewhere, run.state / "engines", target_is_directory=True)
    (run.state / "previous_runs").mkdir()
    os.symlink(elsewhere / "run1", run.state / "previous_runs" / "run1", target_is_directory=True)

    for relative in ("engines/claude/threads.json", "previous_runs/run1/task.md"):
        with pytest.raises(UnsafePath):
            run.files.read(relative)
    assert DocWatcher(run.files, "engines/claude/threads.json").poll() == (False, None)
    assert JournalReader(run.files).poll() is False


@symlinks
def test_a_symlinked_state_dir_is_not_a_run(tmp_path: Path) -> None:
    real = tmp_path / "real-state"
    real.mkdir()
    (real / "events.jsonl").write_bytes(_jsonl({"sequence": 1, "timestamp": "2026-10-31T13:14:00+00:00"}))
    (real / "config.json").write_text('{"status": "running"}', encoding="utf-8")
    project = tmp_path / "proj"
    project.mkdir()
    os.symlink(real, project / ".supervisor", target_is_directory=True)
    for files in (RunFiles.for_project(project), RunFiles.for_project(project / ".supervisor")):
        assert files.exists() is False
        with pytest.raises(UnsafePath):
            files.read("events.jsonl")
        assert RunReader(files).poll().records == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes on this platform")
def test_special_files_are_refused_without_blocking(run: SimpleNamespace) -> None:
    fifo = run.state / "log.jsonl"
    os.mkfifo(fifo)
    (run.state / "events.jsonl").mkdir()  # a directory under an allowed file name
    outcome: dict[str, Any] = {}

    def attempt() -> None:
        outcome["read"] = _read_or_refused(run.files, "log.jsonl")
        outcome["tail"] = JsonlTailer(run.files, "log.jsonl").poll().reason

    worker = threading.Thread(target=attempt, daemon=True)
    worker.start()
    worker.join(5)
    if worker.is_alive():  # unblock a reader stuck opening the pipe, then fail
        os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        worker.join(5)
        pytest.fail("reading a named pipe blocked")
    assert outcome["read"] == "refused"
    assert outcome["tail"].startswith("unsafe")
    assert _read_or_refused(run.files, "events.jsonl") == "refused"
    with pytest.raises(UnsafePath):
        run.files.stat("events.jsonl")


def test_read_task_file_stays_inside_the_project_and_out_of_the_state_dir(run: SimpleNamespace, tmp_path: Path) -> None:
    project, state, files = run.project, run.state, run.files
    (project / "TASK.md").write_bytes(b"# Task\n")
    (project / "docs").mkdir()
    (project / "docs" / "task.md").write_text("docs task", encoding="utf-8")
    (state / "PROGRESS.md").write_text("state file", encoding="utf-8")
    auth = state / "engines" / "codex" / "codex-home" / "auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_text("secret", encoding="utf-8")
    (tmp_path / "outside.md").write_text("outside", encoding="utf-8")

    assert files.read_task_file(None) == b"# Task\n"
    assert files.read_task_file("") == b"# Task\n"
    assert files.read_task_file("TASK.md") == b"# Task\n"
    assert files.read_task_file("TASK.md", limit=3) == b"# T"
    assert files.read_task_file("docs/task.md") == b"docs task"
    assert files.read_task_file(str(project / "docs" / "task.md")) == b"docs task"
    assert files.read_task_file("docs/../TASK.md") == b"# Task\n"
    for refused in ("../outside.md", str(tmp_path / "outside.md"), "docs/../../outside.md",
                    ".supervisor/PROGRESS.md", str(state / "PROGRESS.md"), "docs/../.supervisor/PROGRESS.md",
                    ".supervisor/engines/codex/codex-home/auth.json", str(auth), ".supervisor",
                    "docs", "missing.md"):
        assert files.read_task_file(refused) is None, refused


@symlinks
def test_read_task_file_refuses_links(run: SimpleNamespace, tmp_path: Path) -> None:
    (tmp_path / "outside.md").write_text("outside", encoding="utf-8")
    (run.state / "PROGRESS.md").write_text("state file", encoding="utf-8")
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "task.md").write_text("elsewhere", encoding="utf-8")
    os.symlink(tmp_path / "outside.md", run.project / "linked-task.md")
    os.symlink(run.state / "PROGRESS.md", run.project / "progress-link.md")
    os.symlink(tmp_path / "elsewhere", run.project / "linked-dir", target_is_directory=True)
    for name in ("linked-task.md", "progress-link.md", "linked-dir/task.md"):
        assert run.files.read_task_file(name) is None, name


def _case_insensitive(directory: Path) -> bool:
    probe = directory / "Case-Probe.tmp"
    probe.write_text("x", encoding="utf-8")
    try:
        return (directory / "case-probe.TMP").exists()
    finally:
        probe.unlink()


def test_read_task_file_refuses_the_state_dir_in_another_spelling(run: SimpleNamespace) -> None:
    if not _case_insensitive(run.project):
        pytest.skip("case-sensitive filesystem: another spelling is another folder")
    auth = run.state / "engines" / "codex" / "codex-home" / "auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_text('{"OPENAI_API_KEY": "sk-secret"}', encoding="utf-8")
    (run.state / "PROGRESS.md").write_text("state file", encoding="utf-8")
    _premise(run.files.read_task_file(".supervisor/PROGRESS.md") is None, "the exact spelling is refused")
    leaked = {name: run.files.read_task_file(name) for name in
              (".Supervisor/engines/codex/codex-home/auth.json", ".SUPERVISOR/PROGRESS.md")}
    assert leaked == {name: None for name in leaked}


def test_read_project_file_allows_only_the_task_and_the_goal_map(run: SimpleNamespace) -> None:
    for name, text in (("TASK.md", "task"), ("GOAL_MAP.md", "goal"), ("README.md", "readme")):
        (run.project / name).write_text(text, encoding="utf-8")
    (run.state / "config.json").write_text("{}", encoding="utf-8")
    files = run.files
    assert files.read_project_file("TASK.md") == b"task"
    assert files.read_project_file("GOAL_MAP.md") == b"goal"
    assert files.read_project_file("TASK.md", limit=2) == b"ta"
    for name in ("README.md", "task.md", "goal_map.md", "../TASK.md", "./TASK.md", "docs/TASK.md",
                 ".supervisor/config.json", "/etc/hosts", "", "TASK.md/"):
        with pytest.raises(UnsafePath):
            files.read_project_file(name)
    (run.project / "GOAL_MAP.md").unlink()
    assert files.read_project_file("GOAL_MAP.md") is None
    (run.project / "GOAL_MAP.md").mkdir()
    assert files.read_project_file("GOAL_MAP.md") is None


@symlinks
def test_read_project_file_refuses_a_linked_task(run: SimpleNamespace, tmp_path: Path) -> None:
    (tmp_path / "outside.md").write_text("outside", encoding="utf-8")
    os.symlink(tmp_path / "outside.md", run.project / "TASK.md")
    assert run.files.read_project_file("TASK.md") is None


def test_read_snapshot_goal_map_reads_only_the_goal_map_at_that_root(run: SimpleNamespace, tmp_path: Path) -> None:
    snapshot = tmp_path / "snapshot"
    (snapshot / "sub").mkdir(parents=True)
    (snapshot / "GOAL_MAP.md").write_text("goal at root", encoding="utf-8")
    (snapshot / "secret.txt").write_text("secret", encoding="utf-8")
    (snapshot / "sub" / "GOAL_MAP.md").write_text("nested", encoding="utf-8")
    read = run.files.read_snapshot_goal_map
    assert read(str(snapshot)) == b"goal at root"
    assert read(str(snapshot / "sub" / "..")) == b"goal at root"
    assert read(str(snapshot), limit=4) == b"goal"
    assert read(str(snapshot / "sub")) == b"nested"  # whichever root was logged: only its GOAL_MAP.md
    for refused in (None, "", "snapshot", "./snapshot", str(snapshot / "secret.txt"), str(snapshot / "GOAL_MAP.md"),
                    str(tmp_path / "missing")):
        assert read(refused) is None, refused
    (snapshot / "GOAL_MAP.md").unlink()
    assert read(str(snapshot)) is None
    (snapshot / "GOAL_MAP.md").mkdir()
    assert read(str(snapshot)) is None


@symlinks
def test_read_snapshot_goal_map_refuses_links(run: SimpleNamespace, tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "GOAL_MAP.md").write_text("goal", encoding="utf-8")
    os.symlink(real, tmp_path / "linked-root", target_is_directory=True)
    linked_file = tmp_path / "root-with-linked-file"
    linked_file.mkdir()
    os.symlink(real / "GOAL_MAP.md", linked_file / "GOAL_MAP.md")
    assert run.files.read_snapshot_goal_map(str(real)) == b"goal"
    assert run.files.read_snapshot_goal_map(str(tmp_path / "linked-root")) is None
    assert run.files.read_snapshot_goal_map(str(linked_file)) is None


def test_listing_helpers_return_only_allowlisted_names(run: SimpleNamespace) -> None:
    threads = run.state / "engines" / "pi" / "threads"
    threads.mkdir(parents=True)
    for name in ("b.json", "a.json", "notes.txt", "bad name.json", "c.json.lock"):
        (threads / name).write_text("{}", encoding="utf-8")
    for name in ("run10", "run2", "runX", "other", "run1234567"):
        (run.state / "previous_runs" / name).mkdir(parents=True)
    assert run.files.list_pi_threads() == ["engines/pi/threads/a.json", "engines/pi/threads/b.json"]
    assert run.files.list_previous_runs() == ["run2", "run10"]


@symlinks
def test_listing_helpers_do_not_follow_a_symlinked_parent(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    (outside / "engines" / "pi" / "threads").mkdir(parents=True)
    (outside / "engines" / "pi" / "threads" / "leaked.json").write_text("{}", encoding="utf-8")
    (outside / "previous_runs" / "run7").mkdir(parents=True)
    linked_state = tmp_path / "linked-state"
    linked_state.mkdir()
    os.symlink(outside, linked_state / ".supervisor", target_is_directory=True)
    linked_engines = tmp_path / "linked-engines"
    (linked_engines / ".supervisor").mkdir(parents=True)
    os.symlink(outside / "engines", linked_engines / ".supervisor" / "engines", target_is_directory=True)
    _premise(RunFiles.for_project(linked_state).exists() is False, "a symlinked .supervisor is not a run")
    listed = {
        "list_previous_runs, symlinked .supervisor": RunFiles.for_project(linked_state).list_previous_runs(),
        "list_pi_threads, symlinked .supervisor": RunFiles.for_project(linked_state).list_pi_threads(),
        "list_pi_threads, symlinked engines/": RunFiles.for_project(linked_engines).list_pi_threads(),
    }
    assert listed == {key: [] for key in listed}


# =========================================================================== 2. JsonlTailer

def test_tailer_reads_complete_lines_only(run: SimpleNamespace) -> None:
    path = run.state / "events.jsonl"
    path.write_bytes(b'{"n": 1}\n{"n": 2')
    tailer = JsonlTailer(run.files, "events.jsonl")
    assert tailer.poll().records == [(0, {"n": 1})]
    assert tailer.offset == 9
    assert tailer.poll().records == []  # the partial line waits for its newline
    assert tailer.offset == 9
    with path.open("ab") as handle:
        handle.write(b', "late": true}\n')
    batch = tailer.poll()
    assert batch.records == [(9, {"n": 2, "late": True})]
    assert (batch.reset, batch.invalid_lines, batch.more) == (False, 0, False)
    assert tailer.poll().records == []


@pytest.mark.parametrize("inode_numbers", ["as reported", "reused"])
def test_tailer_follows_appends_made_by_atomic_replace(run: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
                                                       inode_numbers: str) -> None:
    store = StateStore(run.project)
    path = run.state / "events.jsonl"
    # Inode numbers cannot show the replacement: ext4 hands a freed number to the next file,
    # APFS does not, Windows numbers are not stable. Count the replacements instead.
    replaced: list[tuple[str, Path]] = []
    real_replace = state_module._atomic_replace

    def counting_replace(source: str, destination: Path) -> None:
        if Path(destination).name == "events.jsonl":
            replaced.append((source, Path(destination)))
        real_replace(source, destination)

    monkeypatch.setattr(state_module, "_atomic_replace", counting_replace)
    if inode_numbers == "reused":
        # Every replacement gets the number of the file it replaced (what ext4 can do).
        monkeypatch.setattr(FileIdentity, "from_stat", classmethod(
            lambda cls, metadata: cls(metadata.st_size, metadata.st_mtime_ns, 1, metadata.st_dev)))
    tailer = JsonlTailer(run.files, "events.jsonl")
    assert tailer.poll().records == []  # not created yet: nothing, and no reset
    seen: list[tuple[int, Any]] = []
    appends = 0
    for index in range(40):  # well past HEAD_BYTES of history
        store.append_text_locked("events.jsonl", json.dumps({"sequence": index, "pad": "x" * (index % 9)}) + "\n")
        appends += 1
        if index % 4 == 3:  # sometimes two appends land between polls
            store.append_text_locked("events.jsonl", json.dumps({"sequence": index, "extra": True}) + "\n")
            appends += 1
        batch = tailer.poll()
        assert (batch.reset, batch.reason, batch.invalid_lines) == (False, "", 0)
        assert batch.records
        seen.extend(batch.records)
        assert tailer.poll().records == []  # nothing new until the next append
    _premise(len(replaced) == appends and len({source for source, _ in replaced}) == appends
             and all(source != str(path) for source, _ in replaced),
             "every append writes a new temporary file and replaces events.jsonl with it")
    data = path.read_bytes()
    assert [offset for offset, _ in seen] == _offsets(data)
    assert [record for _, record in seen] == [json.loads(line) for line in data.splitlines()]
    assert tailer.head_len == HEAD_BYTES


def test_tailer_resets_on_truncation_and_rereads_from_the_start(run: SimpleNamespace) -> None:
    path = run.state / "events.jsonl"
    path.write_bytes(_jsonl({"run": 1, "n": 1}, {"run": 1, "n": 2}, {"run": 1, "n": 3}))
    tailer = JsonlTailer(run.files, "events.jsonl")
    assert len(tailer.poll().records) == 3
    path.write_bytes(_jsonl({"run": 2}))  # shorter than what was already read
    batch = tailer.poll()
    assert (batch.reset, batch.reason) == (True, "truncated")
    assert batch.records == [(0, {"run": 2})]
    path.write_bytes(b"")
    batch = tailer.poll()
    assert (batch.reset, batch.reason, batch.records) == (True, "truncated", [])
    path.write_bytes(_jsonl({"run": 3}))
    batch = tailer.poll()
    assert (batch.reset, batch.records) == (False, [(0, {"run": 3})])


def test_tailer_resets_when_a_different_larger_file_replaces_it(run: SimpleNamespace) -> None:
    path = run.state / "events.jsonl"
    path.write_bytes(_jsonl({"run": 1, "n": 1}, {"run": 1, "n": 2}))
    tailer = JsonlTailer(run.files, "events.jsonl")
    assert len(tailer.poll().records) == 2
    replacement = _jsonl(*({"run": 2, "n": n, "pad": "y" * 20} for n in range(5)))
    _premise(len(replacement) > path.stat().st_size, "the replacement is larger")
    staged = run.state / ".events.jsonl.next"
    staged.write_bytes(replacement)
    os.replace(staged, path)
    batch = tailer.poll()
    assert (batch.reset, batch.reason) == (True, "replaced")
    assert [offset for offset, _ in batch.records] == _offsets(replacement)
    assert [record["n"] for _, record in batch.records] == [0, 1, 2, 3, 4]
    assert tailer.poll().records == []


def test_tailer_reports_a_deleted_file_as_missing(run: SimpleNamespace) -> None:
    path = run.state / "events.jsonl"
    tailer = JsonlTailer(run.files, "events.jsonl")
    batch = tailer.poll()  # never existed: quiet
    assert (batch.reset, batch.reason) == (False, "")
    path.write_bytes(_jsonl({"n": 1}))
    assert len(tailer.poll().records) == 1
    path.unlink()
    batch = tailer.poll()
    assert (batch.reset, batch.reason, batch.records) == (True, "missing", [])
    assert tailer.poll().reset is False  # reported once
    path.write_bytes(_jsonl({"n": 2}))
    batch = tailer.poll()
    assert (batch.reset, batch.records) == (False, [(0, {"n": 2})])


def test_tailer_counts_and_skips_invalid_lines(run: SimpleNamespace) -> None:
    data = (b'{"a": 1}\n'
            b'not json\n'
            b'[1, 2]\n'
            b'"just a string"\n'
            b'\x80\x81\x82\n'
            b'\n'
            b'   \n'
            b'{"b": 2}\r\n'
            b'{"c": \n')
    (run.state / "log.jsonl").write_bytes(data)
    tailer = JsonlTailer(run.files, "log.jsonl")
    batch = tailer.poll()
    assert [record for _, record in batch.records] == [{"a": 1}, {"b": 2}]
    assert batch.invalid_lines == 5  # blank lines are not counted
    assert tailer.lines_read == 2
    assert tailer.offset == len(data)


def test_tailer_reads_in_chunks_and_yields_each_record_once(run: SimpleNamespace) -> None:
    records = [{"n": n, "pad": "z" * (n % 23)} for n in range(150)]
    data = _jsonl(*records)
    _premise(max(len(line) for line in data.splitlines()) < 100, "every line fits in one chunk")
    (run.state / "events.jsonl").write_bytes(data)
    tailer = JsonlTailer(run.files, "events.jsonl", chunk_bytes=100)
    seen, more = [], []
    for _ in range(len(data)):  # bounded
        batch = tailer.poll()
        seen.extend(batch.records)
        more.append(batch.more)
        if not batch.more:
            break
    assert len(more) > 10
    assert all(more[:-1]) and more[-1] is False
    assert [offset for offset, _ in seen] == _offsets(data)
    assert [record for _, record in seen] == records
    assert tailer.poll().records == []


def test_tailer_with_a_small_chunk_gets_past_a_longer_line(run: SimpleNamespace) -> None:
    data = _jsonl({"big": "y" * 300}, {"small": 1})
    (run.state / "log.jsonl").write_bytes(data)
    tailer = JsonlTailer(run.files, "log.jsonl", chunk_bytes=64)
    seen = []
    for _ in range(50):
        seen.extend(record for _, record in tailer.poll().records)
    assert {"small": 1} in seen
    assert tailer.offset == len(data)


def test_read_line_at_returns_the_full_record_at_a_recorded_offset(run: SimpleNamespace) -> None:
    wakes = [{"use_case": "runtime_monitor", "wake_sequence": n, "packet": {"huge": "h" * 5000}, "raw_text": "r" * 3000}
             for n in range(4)]
    data = _jsonl(wakes[0], wakes[1]) + b"[1, 2, 3]\n" + _jsonl(wakes[2], wakes[3])
    (run.state / "supervisor_wakes.jsonl").write_bytes(data)
    tailer = JsonlTailer(run.files, "supervisor_wakes.jsonl", keep_line=True)
    batch = tailer.poll()
    assert [record["wake_sequence"] for _, record in batch.records] == [0, 1, 2, 3]
    lengths = dict(zip(_offsets(data), (len(line) for line in data.splitlines())))
    for offset, record in batch.records:
        assert tailer.read_line_at(offset) == wakes[record["wake_sequence"]]
        assert record["__bytes"] == lengths[offset]
    first, second = batch.records[0][0], batch.records[1][0]
    assert tailer.read_line_at(_offsets(data)[2]) is None  # not an object
    assert tailer.read_line_at(first + 1) is None  # not the start of a line
    assert tailer.read_line_at(len(data)) is None  # end of file
    assert tailer.read_line_at(-3) == wakes[0]  # clamped to the start
    assert tailer.read_line_at(second, limit=20) is None  # cut short


def test_transform_hook_is_applied_to_each_parsed_record(run: SimpleNamespace) -> None:
    (run.state / "log.jsonl").write_bytes(b'{"n": 1}\nnot json\n{"n": 2}\n[3]\n')
    calls = []

    def transform(record: dict[str, Any]) -> dict[str, Any]:
        calls.append(dict(record))
        return {"double": record["n"] * 2, "size": record["__bytes"]}

    tailer = JsonlTailer(run.files, "log.jsonl", keep_line=True, transform=transform)
    batch = tailer.poll()
    assert batch.records == [(0, {"double": 2, "size": 8}), (18, {"double": 4, "size": 8})]
    assert calls == [{"n": 1, "__bytes": 8}, {"n": 2, "__bytes": 8}]  # never called for invalid lines
    assert batch.invalid_lines == 2


def test_run_reader_slims_wakes_and_reads_the_full_record_lazily(run: SimpleNamespace) -> None:
    wake = {"timestamp": "2026-10-31T13:14:00+00:00", "use_case": "runtime_monitor", "wake_sequence": 9,
            "status": "decision", "thread_id": "t-runtime",
            "decision": {"decision": "intervene", "reason": "repeat", "message_to_coder": "look"},
            "packet": {"current_summary": "S" * 2000, "triggering_item_id": "c-1", "recent_events": ["e" * 40] * 500},
            "raw_text": "R" * 4000}
    (run.state / "supervisor_wakes.jsonl").write_bytes(_jsonl(wake))
    reader = RunReader(run.files)
    [record] = [record for record in reader.poll().records if record.source == "wakes"]
    assert "raw_text" not in record.data and "recent_events" not in record.data["packet"]
    assert record.data["__bytes"] == len(json.dumps(wake))
    assert reader.read_wake(record.offset) == wake


# =========================================================================== 3. DocWatcher

def test_doc_watcher_detects_size_mtime_and_inode_changes(run: SimpleNamespace) -> None:
    path = run.state / "config.json"
    watcher = DocWatcher(run.files, "config.json")
    path.write_bytes(b'{"a": 1}')
    _pin_mtime(path, 1_700_000_000)
    assert watcher.poll() == (True, {"a": 1})
    assert watcher.poll() == (False, {"a": 1})

    # Only the mtime differs (same inode, same size).
    before = path.stat()
    with path.open("r+b") as handle:
        handle.write(b'{"a": 2}')
    _pin_mtime(path, 1_700_000_010)
    after = path.stat()
    _premise((after.st_ino, after.st_size) == (before.st_ino, before.st_size), "only the mtime changed")
    assert watcher.poll() == (True, {"a": 2})

    # Only the size differs (same inode, same mtime).
    before = path.stat()
    path.write_bytes(b'{"a": 333}')
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.stat()
    _premise((after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns) and after.st_size != before.st_size,
             "only the size changed")
    assert watcher.poll() == (True, {"a": 333})

    # Only the inode differs (atomic replace, same size and mtime).
    before = path.stat()
    staged = run.state / ".config.json.next"
    staged.write_bytes(b'{"a": 444}')
    os.utime(staged, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.replace(staged, path)
    after = path.stat()
    _premise((after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns) and after.st_ino != before.st_ino,
             "only the inode changed")
    assert watcher.poll() == (True, {"a": 444})

    # A rewrite to the same value is not a change.
    path.write_bytes(b'{"a":444}')
    _pin_mtime(path, 1_700_000_020)
    assert watcher.poll() == (False, {"a": 444})


def test_doc_watcher_keeps_the_previous_value_when_a_document_is_torn(run: SimpleNamespace) -> None:
    path = run.state / "config.json"
    watcher = DocWatcher(run.files, "config.json")
    path.write_bytes(b'{"status": "running"}')
    _pin_mtime(path, 1_700_000_000)
    assert watcher.poll() == (True, {"status": "running"})
    path.write_bytes(b'{"status": "comp')
    _pin_mtime(path, 1_700_000_010)
    assert watcher.poll() == (False, {"status": "running"})
    assert watcher.poll() == (False, {"status": "running"})  # retried, still torn
    path.write_bytes(b'\xff\xfe{')
    _pin_mtime(path, 1_700_000_020)
    assert watcher.poll() == (False, {"status": "running"})
    path.write_bytes(b'{"status": "complete"}')
    _pin_mtime(path, 1_700_000_030)
    assert watcher.poll() == (True, {"status": "complete"})
    assert watcher.value == {"status": "complete"}


def test_doc_watcher_reports_missing_documents(run: SimpleNamespace) -> None:
    path = run.state / "run_checkpoint.json"
    watcher = DocWatcher(run.files, "run_checkpoint.json")
    assert watcher.poll() == (False, None)  # never existed
    assert watcher.missing is True
    path.write_bytes(b'{"phase": "coding"}')
    assert watcher.poll() == (True, {"phase": "coding"})
    assert watcher.missing is False
    path.unlink()
    assert watcher.poll() == (True, None)
    assert (watcher.missing, watcher.value) == (True, None)
    assert watcher.poll() == (False, None)
    path.write_bytes(b'{"phase": "coding"}')
    assert watcher.poll() == (True, {"phase": "coding"})


def test_doc_watcher_text_documents_and_the_size_limit(run: SimpleNamespace) -> None:
    (run.state / "FINAL_REPORT.md").write_bytes(b"# Report\n\xff")
    assert DocWatcher(run.files, "FINAL_REPORT.md", parse_json=False).poll() == (True, "# Report\n�")
    (run.state / "HEALTH.json").write_bytes(json.dumps({"errors": list(range(20))}).encode())
    assert DocWatcher(run.files, "HEALTH.json", limit=16).poll() == (False, None)  # too large to re-read


# =========================================================================== 4. JournalReader

def test_journal_reads_a_finished_wal_database_without_touching_its_folder(run: SimpleNamespace, private_tmp: Path) -> None:
    _journal(run.state, JOURNAL_THREADS)
    engines = run.state / "engines"
    _premise(sorted(os.listdir(engines)) == ["runtime.sqlite3"], "the writer closed: no -wal or -shm left")
    before = _tree(engines)
    reader = JournalReader(run.files)
    assert reader.poll() is True
    assert reader.threads == JOURNAL_SUMMARIES
    assert reader.tools_by_call == {"call-1": {"thread_id": CODER, "status": "completed"},
                                    "call-2": {"thread_id": activity_story.SUB1, "status": "running"}}
    assert _changes(before, _tree(engines)) == {}
    assert reader.poll() is False  # unchanged journal: no reload
    assert _changes(before, _tree(engines)) == {}
    assert list(private_tmp.iterdir()) == []  # a finished journal needs no private copy


def test_journal_reads_a_live_database_through_a_private_copy(run: SimpleNamespace, private_tmp: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    connection = _journal(run.state, JOURNAL_THREADS, keep_open=True)
    engines = run.state / "engines"
    try:
        main = engines / "runtime.sqlite3"
        _premise((engines / "runtime.sqlite3-wal").exists(), "a live writer keeps a -wal file")
        immutable = sqlite3.connect(f"file:{main.as_posix()}?mode=ro&immutable=1", uri=True)
        try:
            in_main = immutable.execute("SELECT name FROM sqlite_master").fetchall()
        finally:
            immutable.close()
        _premise(in_main == [], "the rows live only in the -wal file")
        copies: list[Path] = []
        real_mkdtemp = tempfile.mkdtemp

        def mkdtemp(*args: Any, **kwargs: Any) -> str:
            path = real_mkdtemp(*args, **kwargs)
            copies.append(Path(path))
            return path

        monkeypatch.setattr(tempfile, "mkdtemp", mkdtemp)
        state_before = _tree(run.state)
        reader = JournalReader(run.files)
        assert reader.poll(now=100.0) is True
        assert reader.threads == JOURNAL_SUMMARIES
        assert set(reader.tools_by_call) == {"call-1", "call-2"}
        assert _changes(state_before, _tree(run.state)) == {}
        assert copies and all(not path.exists() for path in copies)  # the private copy is removed
        assert all(path.parent == private_tmp for path in copies)  # and never made next to the journal
        assert list(private_tmp.iterdir()) == []

        # A new thread lands in the WAL; refreshes of a live journal are throttled.
        connection.execute("INSERT INTO threads VALUES (?, ?)",
                           ("thread-new", json.dumps({"engine": "pi", "qualifiedModel": "openrouter/x", "belloRole": "coder"})))
        connection.commit()
        names = sorted(os.listdir(engines))
        assert reader.poll(now=100.5) is False
        assert "thread-new" not in reader.threads
        assert reader.poll(now=103.0) is True
        assert reader.threads["thread-new"]["model"] == "openrouter/x"
        assert sorted(os.listdir(engines)) == names
        assert list(private_tmp.iterdir()) == []
    finally:
        connection.close()


def test_journal_uses_the_export_when_there_is_no_database(run: SimpleNamespace) -> None:
    engines = run.state / "engines"
    engines.mkdir()
    export = {"threads": JOURNAL_THREADS, "tools": [{"call_id": "call-9", "thread_id": CODER, "status": "completed"},
                                                    {"call_id": 5}, "junk"]}
    (engines / "runtime.sqlite3.export.json").write_text(json.dumps(export), encoding="utf-8")
    reader = JournalReader(run.files)
    assert reader.poll() is True
    assert reader.threads == JOURNAL_SUMMARIES
    assert reader.tools_by_call == {"call-9": {"thread_id": CODER, "status": "completed"}}
    assert reader.poll() is False
    # A real database, once there, wins over the export.
    _journal(run.state, {"thread-db": {"engine": "codex", "qualifiedModel": "openai-codex/gpt-5.6-luna"}}, tools=[])
    assert reader.poll() is True
    assert set(reader.threads) == {"thread-db"}


@pytest.mark.parametrize("source", ["sqlite", "export"])
def test_journal_summaries_never_carry_instructions_or_transcripts(run: SimpleNamespace, source: str) -> None:
    if source == "sqlite":
        _journal(run.state, JOURNAL_THREADS)
    else:
        (run.state / "engines").mkdir()
        (run.state / "engines" / "runtime.sqlite3.export.json").write_text(json.dumps({"threads": JOURNAL_THREADS}),
                                                                           encoding="utf-8")
    reader = JournalReader(run.files)
    assert reader.poll() is True
    assert all(set(summary) == SUMMARY_KEYS for summary in reader.threads.values())
    assert SECRET not in json.dumps([reader.threads, reader.tools_by_call])


def test_journal_secrets_never_reach_the_map(tmp_path: Path) -> None:
    project = write_run(tmp_path / "proj")
    _journal(project / ".supervisor", JOURNAL_THREADS)
    engine = Engine(RunFiles.for_project(project))
    engine.step()
    snapshot = engine.snapshot()
    _premise(len(snapshot["rows"]) > 10, "the run has a map")
    views: list[Any] = [snapshot, engine.wait_ops(engine.epoch, -1, 0.01)]
    views += [engine.node_details(row["id"]) for row in snapshot["rows"]]
    views += [engine.agent_details(agent["id"]) for agent in snapshot["agents"]]
    assert SECRET not in json.dumps(views)


def test_journal_in_a_project_whose_path_contains_a_percent_escape(tmp_path: Path) -> None:
    project = tmp_path / "proj%41x"  # a URI decoder turns %41 into "A"
    _journal(project / ".supervisor", {"thread-real": {"engine": "codex", "qualifiedModel": "openai-codex/gpt-6.2-sol"}})
    _journal(tmp_path / "projAx" / ".supervisor", {"thread-decoy": {"engine": "pi", "qualifiedModel": "openrouter/decoy"}})
    reader = JournalReader(RunFiles.for_project(project))
    loaded = reader.poll()
    assert (loaded, sorted(reader.threads)) == (True, ["thread-real"])


# =========================================================================== 5. live following

def test_engine_follows_new_lines_and_wait_ops_returns_only_newer_ops(tmp_path: Path) -> None:
    writer = activity_story.Writer(tmp_path / "proj")
    engine = Engine(RunFiles.for_project(writer.project))
    engine.step()
    epoch = engine.epoch
    assert engine.snapshot()["rows"] == []  # nothing has happened yet

    _coder_starts(writer)
    engine.step()
    first = copy.deepcopy(engine.snapshot())
    assert [row["k"] for row in first["rows"]][:1] == ["task"]
    client = _Client(first)

    # An agent message: one new row; the ops since the cursor carry exactly that row.
    writer.message(CODER, TURN, "m-1", "Reading the task first.", 4)
    engine.step()
    second = copy.deepcopy(engine.snapshot())
    known = {row["id"] for row in first["rows"]}
    new = [row for row in second["rows"] if row["id"] not in known]
    assert [(row["k"], row["a"], row["t0"]) for row in new] == [("think", "coder", START + 4)]
    got_epoch, cursor, ops, reset = engine.wait_ops(epoch, first["cursor"], 0.01)
    assert (got_epoch, cursor, reset) == (epoch, second["cursor"], False)
    assert cursor > first["cursor"]
    assert _row_ops(ops) == [new[0]["id"]]
    client.apply(ops)
    assert (client.rows, client.edges, client.now) == (second["rows"], second["edges"], second["now"])

    # A command starts: a running node.
    writer.at(6)
    writer.note("item/started", {"threadId": CODER, "turnId": TURN, "item": _command("c-1", done=False)},
                thread=CODER, turn=TURN, item="c-1")
    engine.step()
    third = copy.deepcopy(engine.snapshot())
    [command] = [row for row in third["rows"] if row["id"] not in {row["id"] for row in second["rows"]}]
    assert (command["k"], command["a"], command["st"], command["t0"]) == ("exec", "coder", "run", START + 6)
    _, cursor, ops, reset = engine.wait_ops(epoch, second["cursor"], 0.01)
    assert (cursor, reset) == (third["cursor"], False)
    assert _row_ops(ops) == [command["id"]]  # the message row is not sent again
    client.apply(ops)
    assert (client.rows, client.edges, client.now) == (third["rows"], third["edges"], third["now"])

    # The command completes: the same node is updated, no new row.
    writer.at(9)
    writer.note("item/completed", {"threadId": CODER, "turnId": TURN, "item": _command("c-1", done=True)},
                thread=CODER, turn=TURN, item="c-1")
    engine.step()
    fourth = copy.deepcopy(engine.snapshot())
    assert [row["id"] for row in fourth["rows"]] == [row["id"] for row in third["rows"]]
    finished = next(row for row in fourth["rows"] if row["id"] == command["id"])
    assert (finished["st"], finished["t1"]) == ("ok", START + 9)
    _, cursor, ops, reset = engine.wait_ops(epoch, third["cursor"], 0.01)
    assert (cursor, reset) == (fourth["cursor"], False)
    assert _row_ops(ops) == []
    assert any(op[0] == "upd" and op[1] == command["id"] and op[2].get("st") == "ok" for op in ops)
    client.apply(ops)
    assert (client.rows, client.edges, client.now) == (fourth["rows"], fourth["edges"], fourth["now"])

    # Nothing new: wait_ops waits out its timeout and returns nothing.
    started = time.monotonic()
    assert engine.wait_ops(epoch, cursor, 0.05) == (epoch, cursor, [], False)
    assert time.monotonic() - started >= 0.02
    # A client from another epoch is told to reset.
    assert engine.wait_ops("not-this-epoch", 0, 0.01) == (epoch, cursor, [], True)


def test_an_idle_poll_adds_no_ops(tmp_path: Path) -> None:
    engine = Engine(RunFiles.for_project(write_run(tmp_path / "proj")))
    engine.step()
    epoch, cursor = engine.epoch, engine.snapshot()["cursor"]
    _premise(engine.wait_ops(epoch, cursor, 0.01) == (epoch, cursor, [], False), "caught up")
    for _ in range(3):
        engine.step()  # nothing was written in between
    assert engine.wait_ops(epoch, cursor, 0.01) == (epoch, cursor, [], False)


def test_a_page_following_ops_sees_the_same_agents_as_a_snapshot(tmp_path: Path) -> None:
    writer = activity_story.Writer(tmp_path / "proj")
    _coder_starts(writer)
    engine = Engine(RunFiles.for_project(writer.project))
    engine.step()
    start = engine.snapshot()
    client = _Client(start)
    writer.message(CODER, TURN, "m-1", "Checking the table.", 4)
    writer.message(CODER, TURN, "m-2", "Checking the table.", 5)
    engine.step()
    _, _, ops, _ = engine.wait_ops(engine.epoch, start["cursor"], 0.01)
    client.apply(ops)
    snapshot = engine.snapshot()
    _premise(client.rows == snapshot["rows"] and len(client.rows) == len(start["rows"]) + 2, "rows follow")
    assert {key: agent["nodes"] for key, agent in client.agents.items()} == {
        agent["id"]: agent["nodes"] for agent in snapshot["agents"]}
    assert client.agents == {agent["id"]: agent for agent in snapshot["agents"]}


@pytest.mark.parametrize("poll_between", [True, False], ids=["poll-after-clear", "poll-after-new-lines"])
def test_engine_starts_a_new_map_for_a_fresh_run(tmp_path: Path, poll_between: bool) -> None:
    writer = activity_story.Writer(tmp_path / "proj")
    project, state = writer.project, writer.project / ".supervisor"
    _coder_starts(writer)
    writer.message(CODER, TURN, "m-1", "First run: reading the task.", 4)
    writer.item(CODER, TURN, "c-1", _command("c-1", done=True), start=6, end=9)
    engine = Engine(RunFiles.for_project(project))
    engine.step()
    old = engine.snapshot()
    _premise(len(old["rows"]) >= 4, "the first run has a map")

    # A fresh run: a new coder thread, a cleared folder, a new activity log.
    second_coder = "aaaaaaaa-0000-4000-8000-00000000000a"
    config = writer.store.get_bello_config().model_copy(update={"coder_thread_id": second_coder})
    writer.store.initialize_bello(config, mode="fresh")
    _premise(not (state / ACTIVITY).exists() and (state / "events.jsonl").read_bytes() == b"", "fresh init clears")
    if poll_between:
        engine.step()
        assert engine.epoch != old["epoch"]
        assert engine.snapshot()["rows"] == []
    reset_epoch = engine.epoch
    second = _attach(project, writer.store, at=600, run_id="run-two", mode="fresh", generation=0, first_seq=0)
    _coder_starts(second, second_coder, at=600, turn="turn-two")
    second.message(second_coder, "turn-two", "m-2", "Second run: reading the task.", 605)
    engine.step()

    snapshot = engine.snapshot()
    assert snapshot["epoch"] != old["epoch"]
    if poll_between:
        assert snapshot["epoch"] == reset_epoch  # one reset, not two
    assert snapshot["run"]["id"] == "run-two"
    assert snapshot["run"]["status"] == "running"
    assert {"coder", "runtime", "completion"} <= {agent["id"] for agent in snapshot["agents"]}
    assert all(row["t0"] >= START + 600 for row in snapshot["rows"])  # nothing of the first run is left
    assert [(row["k"], row["t0"]) for row in snapshot["rows"] if row["k"] == "think"] == [("think", START + 605)]
    # A page still on the old epoch is told to reload.
    assert engine.wait_ops(old["epoch"], old["cursor"], 0.01) == (snapshot["epoch"], snapshot["cursor"], [], True)


def test_a_new_map_after_a_reset_still_gets_the_unchanged_config(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    first = activity_story.Writer(project)
    _coder_starts(first)
    first.message(CODER, TURN, "m-1", "First run.", 4)
    engine = Engine(RunFiles.for_project(project))
    engine.step()
    old = engine.snapshot()
    _premise(old["run"]["status"] == "running" and "runtime" in {a["id"] for a in old["agents"]}, "config applied")
    second = activity_story.Writer(project)  # the same run started again: fresh init with the same config
    _coder_starts(second, at=600)
    second.message(CODER, TURN, "m-2", "Second run.", 605)
    engine.step()
    new = engine.snapshot()
    _premise(new["epoch"] != old["epoch"], "the reset itself happened")
    seen = (new["run"]["status"], {"runtime", "triage", "completion", "adversary"} <= {a["id"] for a in new["agents"]})
    assert seen == ("running", True)


def test_engine_keeps_the_map_across_a_resume(tmp_path: Path) -> None:
    project = write_run(tmp_path / "proj")
    state = project / ".supervisor"
    engine = Engine(RunFiles.for_project(project))
    engine.step()
    epoch = engine.epoch
    old = copy.deepcopy(engine.snapshot())
    old_ids = [row["id"] for row in old["rows"]]
    _premise(old["run"]["status"] == "complete" and len(old_ids) > 20, "a finished first generation")

    store = StateStore(project)
    kept = {name: (state / name).read_bytes() for name in ("events.jsonl", ACTIVITY, "log.jsonl")}
    config = store.get_bello_config().model_copy(update={"status": "running", "generation": 1, "restart_count": 1})
    store.initialize_bello(config, mode="resume")
    _premise(all((state / name).read_bytes() == data for name, data in kept.items()), "resume keeps the history")
    engine.step()
    assert engine.epoch == epoch
    assert [row["id"] for row in engine.snapshot()["rows"]] == old_ids
    assert engine.snapshot()["run"]["status"] == "running"

    resumed = _attach(project, store, at=3000, run_id=activity_story.RUN_ID, mode="resume",
                      generation=1, first_seq=store.max_event_sequence())
    resumed.message(CODER, "turn-coder-3", "m-resume", "Picking up where the run stopped.", 3005)
    engine.step()
    snapshot = engine.snapshot()
    assert snapshot["epoch"] == epoch
    ids = [row["id"] for row in snapshot["rows"]]
    assert ids[: len(old_ids)] == old_ids
    added = snapshot["rows"][len(old_ids):]
    assert "restart" in [row["k"] for row in added]  # the resume divider
    assert ("think", "coder", START + 3005) in [(row["k"], row["a"], row["t0"]) for row in added]
    _, cursor, ops, reset = engine.wait_ops(epoch, old["cursor"], 0.01)
    assert (cursor, reset) == (snapshot["cursor"], False)
    assert _row_ops(ops) == [row["id"] for row in added]


# =========================================================================== 6. read-only

def _decorate(project: Path, state: Path) -> None:
    """Every other document kind the map reads."""

    (project / "GOAL_MAP.md").write_text("# Goal map\n\n- [ ] ship\n", encoding="utf-8", newline="\n")
    (state / "PROGRESS.md").write_text("# Progress\n\n- one step\n", encoding="utf-8", newline="\n")
    (state / "engines" / "claude").mkdir(parents=True, exist_ok=True)
    (state / "engines" / "claude" / "threads.json").write_text(json.dumps({"threads": {activity_story.SUB1: {
        "model": "claude-sonnet-5", "turns": [{"items": [{"type": "agentMessage", "id": "s1-final", "text": "done"}]}]}}}),
        encoding="utf-8")
    (state / "engines" / "commands").mkdir(parents=True, exist_ok=True)
    (state / "engines" / "commands" / "sessions.json").write_text(json.dumps({"sessions": [
        {"callId": "c-1", "status": "completed", "exitCode": 0, "duration": 1.5, "threadId": CODER}]}), encoding="utf-8")
    (state / "engines" / "pi" / "threads").mkdir(parents=True, exist_ok=True)
    (state / "engines" / "pi" / "threads" / "pi-thread.json").write_text("{}", encoding="utf-8")
    (state / "previous_runs" / "run1").mkdir(parents=True, exist_ok=True)
    (state / "previous_runs" / "run1" / "task.md").write_text("old task", encoding="utf-8")
    (state / "previous_runs" / "run1" / "FINAL_REPORT.md").write_text("old report", encoding="utf-8")


def _inside(path: str, root: Path) -> bool:
    try:
        Path(os.path.abspath(path)).relative_to(root)
    except ValueError:
        return False
    return True


@pytest.mark.parametrize("scenario", ["finished", "live"])
def test_the_ui_never_writes_into_the_run_folder(tmp_path: Path, private_tmp: Path, monkeypatch: pytest.MonkeyPatch,
                                                 scenario: str) -> None:
    project = tmp_path / "proj"
    state = project / ".supervisor"
    snapshot_root = tmp_path / "snapshot-root"
    snapshot_root.mkdir()
    (snapshot_root / "GOAL_MAP.md").write_text("# Snapshot goal map\n", encoding="utf-8", newline="\n")
    connection = None
    if scenario == "finished":
        write_run(project)
        _journal(state, JOURNAL_THREADS)
    else:  # a run in progress: a snapshot root is logged and the journal writer is still open
        writer = activity_story.Writer(project)
        _coder_starts(writer)
        writer.message(CODER, TURN, "m-1", "Reading the task.", 4)
        writer.item(CODER, TURN, "c-1", _command("c-1", done=True), start=6, end=9)
        writer.log({"type": "coder_workspace_snapshot_created", "snapshot_root": str(snapshot_root)})
        writer.wake("runtime_monitor", 7, activity_story.RUNTIME, {"decision": "noop", "reason": "fine"},
                    {"current_summary": "Runtime trigger", "triggering_item_id": "c-1"})
        connection = _journal(state, JOURNAL_THREADS, keep_open=True)
    _decorate(project, state)
    _premise(any(path.name.endswith(".lock") for path in state.iterdir()), "Bello's writers left their lock files")
    if connection is not None:
        _premise({"runtime.sqlite3-wal", "runtime.sqlite3-shm"} <= set(os.listdir(state / "engines")), "a live journal")
    wake_offsets = _offsets((state / "supervisor_wakes.jsonl").read_bytes())
    _premise(bool(wake_offsets), "the run has wake records")
    before = _tree(tmp_path, skip=frozenset({"systmp"}))

    opened: list[tuple[str, int]] = []
    locks: list[str] = []
    flocks: list[int] = []
    real_open = os.open

    def spy_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if not isinstance(path, int):
            opened.append((os.fsdecode(os.fspath(path)), flags))
        return real_open(path, flags, *args, **kwargs)

    def no_lock(lock: Any) -> Any:
        locks.append(str(lock.path))
        raise AssertionError(f"the UI took a Bello lock: {lock.path}")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(os, "open", spy_open)
            patch.setattr(state_module.FileLock, "__enter__", no_lock)
            if fcntl is not None:
                real_flock = fcntl.flock
                patch.setattr(fcntl, "flock", lambda fd, operation: flocks.append(operation) or real_flock(fd, operation))
            files = RunFiles.for_project(project)
            engine = Engine(files)
            for _ in range(6):
                engine.step()
            snapshot = engine.snapshot()
            for row in snapshot["rows"]:
                engine.node_details(row["id"])
                for index, _member in enumerate((row.get("g") or {}).get("m") or []):
                    engine.node_details(f"{row['id']}#{index}")
            engine.node_details("n999999")
            for agent in snapshot["agents"]:
                engine.agent_details(agent["id"])
            texts = {name: engine.run_file(name) for name in RUN_FILES}
            refused = [engine.run_file(name) for name in ("../config.json", "events.jsonl", "auth", "codex-home")]
            engine.wait_ops(engine.epoch, -1, 0.01)
            engine.wait_ops("stale", 0, 0.01)
            wakes = [engine.reader.read_wake(offset) for offset in wake_offsets]
            reader = RunReader(files)
            reader.poll()
            reader.poll()
            journal = JournalReader(files, min_copy_interval=0)
            journal.poll()
            files.list_pi_threads()
            files.list_previous_runs()
            files.read_task_file("TASK.md")
            for relative in ("previous_runs/run1/task.md", "previous_runs/run1/FINAL_REPORT.md",
                             "engines/pi/threads/pi-thread.json", "engines/runtime.sqlite3-wal"):
                files.read(relative)
            replay = Engine(files, replay=ReplayReader(files, speed=0))
            for _ in range(3):
                replay.step()
            replay.snapshot()
            for action, value in (("restart", None), ("speed", 5), ("pause", None), ("play", None)):
                replay.replay_control(action, value)
                replay.step()
        after = _tree(tmp_path, skip=frozenset({"systmp"}))  # taken while the journal writer is still open
    finally:
        if connection is not None:
            connection.close()

    assert _changes(before, after) == {}
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
    reads = [(path, flags) for path, flags in opened if _inside(path, project)]
    assert reads, "the spy saw the UI's reads"
    assert [(path, flags) for path, flags in reads if flags & write_flags] == []
    assert [path for path, _ in opened if path.endswith(".lock")] == []
    assert not any("codex-home" in path or "/controller/" in path.replace("\\", "/") for path, _ in opened)
    assert (locks, flocks) == ([], [])
    assert list(private_tmp.iterdir()) == []  # private journal copies are removed again
    # The map did read what it was given.
    assert texts["task"]["text"] == activity_story.TASK
    expected_goal = "# Goal map\n\n- [ ] ship\n" if scenario == "finished" else "# Snapshot goal map\n"
    assert texts["goal_map"]["text"] == expected_goal
    assert texts["progress"]["text"] == "# Progress\n\n- one step\n"
    assert refused == [None] * 4
    assert len(wakes) == len(wake_offsets) and all(isinstance(wake, dict) and wake.get("use_case") for wake in wakes)
    assert engine.reader.journal.threads == JOURNAL_SUMMARIES  # the engine read the journal itself
    assert journal.threads == JOURNAL_SUMMARIES


# =========================================================================== 7. ReplayReader

def _history(files: RunFiles) -> list[Any]:
    reader = RunReader(files)
    records: list[Any] = []
    for _ in range(100):
        batch = reader.poll()
        records += [record for record in batch.records if record.source != "doc"]
        if not batch.more:
            break
    return sorted(records)


@pytest.fixture
def recorded(tmp_path: Path) -> RunFiles:
    return RunFiles.for_project(write_run(tmp_path / "recorded"))


def test_replay_at_speed_zero_releases_everything_at_once(recorded: RunFiles) -> None:
    history = _history(recorded)
    replay = ReplayReader(recorded, speed=0, clock=_FakeClock())
    batch = replay.poll()
    released = [record for record in batch.records if record.source != "doc"]
    assert batch.new_run is True
    assert [(r.ts, r.source, r.offset) for r in released] == [(r.ts, r.source, r.offset) for r in history]
    assert len(released) == len(replay.records) > 100
    assert (batch.more, replay.finished()) == (False, True)
    assert replay.current_ts() == replay.end_ts
    assert replay.poll().records == []  # nothing left, documents are not sent twice


def test_replay_releases_records_in_time_order_at_the_chosen_speed(recorded: RunFiles) -> None:
    clock = _FakeClock(1000.0)
    replay = ReplayReader(recorded, speed=10, clock=clock)
    start = replay.start_ts
    first = replay.poll()
    released = [record for record in first.records if record.source != "doc"]
    assert released == [record for record in replay.records if record.ts <= start]
    for wall_seconds in (0.5, 1, 2, 5, 10, 30, 60, 120):
        clock.now += wall_seconds
        batch = replay.poll()
        assert all(record.source != "doc" for record in batch.records)  # documents come first, once
        released += batch.records
        due = start + (clock.now - 1000.0) * 10
        assert released == [record for record in replay.records if record.ts <= due]
        assert replay.current_ts() == pytest.approx(min(due, replay.end_ts))
        assert batch.more is False  # the clock releases records; the engine sleeps until its next poll
    assert replay.finished()
    assert released == replay.records
    assert [record.ts for record in released] == sorted(record.ts for record in released)


def test_replay_pause_and_speed_changes_keep_the_position(recorded: RunFiles) -> None:
    clock = _FakeClock(1000.0)
    replay = ReplayReader(recorded, speed=10, clock=clock)
    replay.poll()
    clock.now += 5
    replay.poll()
    assert replay.position == pytest.approx(50)
    replay.set_playing(False)
    clock.now += 100
    assert replay.poll().records == []
    assert replay.position == pytest.approx(50)
    replay.set_playing(True)
    clock.now += 1
    replay.poll()
    assert replay.position == pytest.approx(60)
    replay.set_speed(100)
    clock.now += 1
    replay.poll()
    assert replay.position == pytest.approx(160)
    assert replay.records[: replay.index] == [r for r in replay.records if r.ts <= replay.start_ts + 160]


def test_replay_until_stops_and_stays_paused_there(recorded: RunFiles) -> None:
    clock = _FakeClock(1000.0)
    replay = ReplayReader(recorded, speed=10, until=100, clock=clock)
    start = replay.start_ts
    replay.poll()
    clock.now += 1000  # far past the stop
    replay.poll()
    assert replay.playing is False
    assert replay.current_ts() == pytest.approx(start + 100)
    assert replay.records[: replay.index] == [record for record in replay.records if record.ts <= start + 100]
    assert not replay.finished()
    clock.now += 1000
    assert replay.poll().records == []
    assert replay.current_ts() == pytest.approx(start + 100)

    engine_clock = _FakeClock(1000.0)
    engine = Engine(recorded, replay=ReplayReader(recorded, speed=10, until=100, clock=engine_clock))
    engine.step()
    engine_clock.now += 1000
    engine.step()
    run = engine.snapshot()["run"]
    assert (run["replay"]["playing"], run["replay"]["finished"]) == (False, False)
    assert run["replay"]["t"] == pytest.approx(start + 100)
    assert run["status"] == "running"  # the outcome stays hidden


def test_until_opens_the_replay_paused_at_that_moment(recorded: RunFiles) -> None:
    clock = _FakeClock(1000.0)
    replay = ReplayReader(recorded, speed=1, until=100, clock=clock)
    start = replay.start_ts
    _premise(replay.end_ts - start > 100, "the recording is longer than 100 s")
    released = [record for record in replay.poll().records if record.source != "doc"]  # no time has passed
    assert released == [record for record in replay.records if record.ts <= start + 100]
    assert replay.playing is False and replay.current_ts() == pytest.approx(start + 100)
    beyond = ReplayReader(recorded, speed=1, until=10 ** 6, clock=clock)
    beyond.poll()
    assert beyond.finished() and beyond.current_ts() == pytest.approx(beyond.end_ts)

    engine = Engine(recorded, replay=ReplayReader(recorded, speed=1, until=100, clock=_FakeClock(1000.0)))
    engine.step()
    snapshot = engine.snapshot()
    assert snapshot["run"]["replay"]["playing"] is False
    assert snapshot["run"]["replay"]["t"] == pytest.approx(start + 100)
    assert snapshot["rows"] and max(row["t0"] for row in snapshot["rows"] if row.get("t0") is not None) <= start + 100


def test_play_after_the_until_stop_continues_the_replay(recorded: RunFiles) -> None:
    clock = _FakeClock(1000.0)
    replay = ReplayReader(recorded, speed=10, until=100, clock=clock)
    start = replay.start_ts
    replay.poll()
    clock.now += 1000
    replay.poll()
    assert replay.playing is False and replay.current_ts() == pytest.approx(start + 100)
    replay.set_playing(True)
    clock.now += 2
    replay.poll()
    assert replay.playing is True and replay.until is None
    assert replay.current_ts() == pytest.approx(min(start + 120, replay.end_ts))


def test_replay_restart_starts_over(recorded: RunFiles) -> None:
    clock = _FakeClock(1000.0)
    replay = ReplayReader(recorded, speed=10, clock=clock)
    first = replay.poll()
    clock.now += 60
    replay.poll()
    _premise(replay.index > len([r for r in first.records if r.source != "doc"]), "the replay moved on")
    replay.restart()
    assert (replay.index, replay.position, replay.playing) == (0, 0.0, True)
    again = replay.poll()
    assert again.new_run is True
    assert [(r.source, r.name, r.ts, r.offset) for r in again.records] == [(r.source, r.name, r.ts, r.offset)
                                                                            for r in first.records]
    # The engine rebuilds its map from the beginning.
    engine = Engine(recorded, replay=ReplayReader(recorded, speed=0))
    engine.step()
    titles = [row["t"] for row in engine.snapshot()["rows"]]
    epoch = engine.epoch
    result = engine.replay_control("restart", None)
    assert result["ok"] is True and result["replay"]["playing"] is True
    assert engine.epoch != epoch
    assert engine.snapshot()["rows"] == []
    engine.step()
    assert [row["t"] for row in engine.snapshot()["rows"]] == titles
    assert engine.snapshot()["run"]["status"] == "complete"


def test_restart_of_a_replay_opened_with_until_plays_to_the_end(recorded: RunFiles) -> None:
    clock = _FakeClock(1000.0)
    replay = ReplayReader(recorded, speed=10, until=100, clock=clock)
    replay.poll()
    replay.restart()  # without pressing Play first
    clock.now += 10 ** 5
    replay.poll()
    assert replay.finished() and replay.current_ts() == pytest.approx(replay.end_ts)


def test_play_at_the_end_of_a_replay_plays_it_again(recorded: RunFiles) -> None:
    engine = Engine(recorded, replay=ReplayReader(recorded, speed=10, until=10 ** 6, clock=_FakeClock(1000.0)))
    engine.step()
    _premise(engine.snapshot()["run"]["replay"]["finished"] is True, "the replay opened at its end")
    epoch = engine.epoch
    result = engine.replay_control("play", None)
    assert result["ok"] is True and result["replay"]["playing"] is True and result["replay"]["finished"] is False
    assert engine.epoch != epoch  # started over, like Restart


def test_replay_hides_the_outcome_until_the_final_docs(recorded: RunFiles) -> None:
    state = recorded.state_dir
    on_disk = json.loads((state / "config.json").read_text(encoding="utf-8"))
    _premise(on_disk["status"] == "complete", "the recorded run finished")
    clock = _FakeClock(1000.0)
    replay = ReplayReader(recorded, speed=10, clock=clock)
    early = {record.name: record for record in replay.poll().records if record.source == "doc"}
    assert early["config"].data["status"] == "running"
    assert {k: v for k, v in early["config"].data.items() if k != "status"} == {k: v for k, v in on_disk.items()
                                                                                if k != "status"}
    assert not {"checkpoint", "health", "metrics", "final_report", "handoff"} & set(early)
    assert all(record.ts < replay.start_ts for record in early.values())
    final = {record.name: record for record in replay.final_docs()}
    assert final["config"].data == on_disk  # the real status, and the mask did not touch the document
    assert final["health"].data == json.loads((state / "HEALTH.json").read_text(encoding="utf-8"))
    assert {"checkpoint", "metrics", "final_report", "handoff"} <= set(final)
    assert all(record.ts == replay.end_ts for record in final.values())

    engine_clock = _FakeClock(1000.0)
    engine = Engine(recorded, replay=ReplayReader(recorded, speed=10, clock=engine_clock))
    engine.step()
    assert engine.snapshot()["run"]["status"] == "running"
    engine_clock.now += 120  # 1200 s of a 2262 s run
    engine.step()
    assert engine.snapshot()["run"]["status"] == "running"
    engine_clock.now += 1000
    engine.step()
    run = engine.snapshot()["run"]
    assert (run["status"], run["replay"]["finished"], run["replay"]["playing"]) == ("complete", True, False)
