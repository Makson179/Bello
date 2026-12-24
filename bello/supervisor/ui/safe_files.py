"""Read-only, allowlisted, bounded access to a run's files for the run map.

The map server never writes into ``.supervisor``, never takes Bello's lock
files and never follows a link. Every read goes through :class:`RunFiles`,
which accepts only names from a fixed allowlist, opens regular files only and
caps how many bytes one read may return. Paths such as
``engines/codex/codex-home`` (credentials) or ``controller/snapshot*.json``
(git configuration bytes) can never be requested: they are not on the list.
"""
from __future__ import annotations

import errno
import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from supervisor.filesystem_safety import is_link_or_reparse

STATE_DIR_NAME = ".supervisor"

# Files under ``.supervisor`` the map may read. Patterns are matched against the
# POSIX-style relative path and must match completely.
_EXACT = frozenset({
    "config.json",
    "run_checkpoint.json",
    "HEALTH.json",
    "runtime_metrics.json",
    "PROGRESS.md",
    "DECISIONS.md",
    "LAST_ACTION.md",
    "HANDOFF.md",
    "FINAL_REPORT.md",
    "events.jsonl",
    "log.jsonl",
    "runtime_trace.jsonl",
    "supervisor_wakes.jsonl",
    "activity.jsonl",
    "narration.jsonl",
    "engines/runtime.sqlite3",
    "engines/runtime.sqlite3-wal",
    # Exported journal used by recorded samples instead of the SQLite file.
    "engines/runtime.sqlite3.export.json",
    "engines/claude/threads.json",
    "engines/commands/sessions.json",
})
_PATTERNS = (
    re.compile(r"engines/pi/threads/[A-Za-z0-9._-]{1,200}\.json"),
    re.compile(r"previous_runs/run[0-9]{1,6}/(task\.md|FINAL_REPORT\.md)"),
    # A task given as text (supervisor/task_text.py).
    re.compile(r"controller/task/TASK-[0-9a-f]{12}\.md"),
)
# Never readable, even if a future edit widens the allowlist by mistake.
_DENIED = (
    re.compile(r"(^|/)codex-home(/|$)"),
    re.compile(r"^engines/codex(/|$)"),
    re.compile(r"^controller/snapshot[^/]*$"),
    re.compile(r"\.lock$"),
)

DEFAULT_READ_LIMIT = 8 * 1024 * 1024
MAX_READ_LIMIT = 96 * 1024 * 1024


class UnsafePath(ValueError):
    """The requested path is not on the allowlist or is not a plain file."""


def is_allowed_state_path(relative: str) -> bool:
    if not relative or relative.startswith("/") or "\\" in relative:
        return False
    parts = relative.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return False
    if any(pattern.search(relative) for pattern in _DENIED):
        return False
    return relative in _EXACT or any(pattern.fullmatch(relative) for pattern in _PATTERNS)


@dataclass(frozen=True)
class FileIdentity:
    """What a poller compares to decide whether a file changed."""

    size: int
    mtime_ns: int
    inode: int
    device: int

    @classmethod
    def from_stat(cls, metadata: os.stat_result) -> "FileIdentity":
        return cls(metadata.st_size, metadata.st_mtime_ns, metadata.st_ino, metadata.st_dev)


def _open_regular(path: Path) -> tuple[int, os.stat_result]:
    """Open *path* read-only without following a final link; require a plain file."""

    try:
        before = path.lstat()
    except FileNotFoundError:
        raise
    if is_link_or_reparse(path, stat_result=before) or not stat.S_ISREG(before.st_mode):
        raise UnsafePath(f"not a regular file: {path.name}")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        after = os.fstat(fd)
        if not stat.S_ISREG(after.st_mode):
            raise UnsafePath(f"not a regular file: {path.name}")
        # The same file must have been opened (no swap between lstat and open).
        if (after.st_ino, after.st_dev) != (before.st_ino, before.st_dev) and os.name != "nt":
            raise UnsafePath(f"file changed while opening: {path.name}")
    except BaseException:
        os.close(fd)
        raise
    return fd, after


def read_regular_file(path: Path, *, offset: int = 0, limit: int = DEFAULT_READ_LIMIT) -> tuple[bytes, os.stat_result]:
    """Return up to *limit* bytes of a plain file starting at *offset*."""

    limit = max(0, min(int(limit), MAX_READ_LIMIT))
    fd, metadata = _open_regular(path)
    try:
        if offset:
            os.lseek(fd, offset, os.SEEK_SET)
        chunks: list[bytes] = []
        remaining = limit
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1024 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks), metadata
    finally:
        os.close(fd)


def stat_regular_file(path: Path) -> os.stat_result | None:
    """``lstat`` that returns ``None`` for a missing file and rejects links."""

    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:  # pragma: no cover - permission problems are reported as missing
        if exc.errno in {errno.EACCES, errno.EPERM}:
            return None
        raise
    if is_link_or_reparse(path, stat_result=metadata) or not stat.S_ISREG(metadata.st_mode):
        raise UnsafePath(f"not a regular file: {path.name}")
    return metadata


def _check_directory(path: Path) -> None:
    metadata = path.lstat()
    if is_link_or_reparse(path, stat_result=metadata) or not stat.S_ISDIR(metadata.st_mode):
        raise UnsafePath(f"not a plain directory: {path}")


class RunFiles:
    """Allowlisted view of one run folder (``<project>/.supervisor``)."""

    def __init__(self, state_dir: Path, *, project_root: Path | None = None):
        self.state_dir = Path(os.path.abspath(state_dir))
        self.project_root = Path(os.path.abspath(project_root)) if project_root else self.state_dir.parent

    @classmethod
    def for_project(cls, project: Path) -> "RunFiles":
        project = Path(os.path.abspath(project))
        if project.name == STATE_DIR_NAME:
            return cls(project, project_root=project.parent)
        return cls(project / STATE_DIR_NAME, project_root=project)

    def exists(self) -> bool:
        try:
            _check_directory(self.state_dir)
        except (FileNotFoundError, UnsafePath):
            return False
        return True

    def path(self, relative: str) -> Path:
        if not is_allowed_state_path(relative):
            raise UnsafePath(f"not an allowed run file: {relative}")
        _check_directory(self.state_dir)
        current = self.state_dir
        for part in relative.split("/")[:-1]:
            current = current / part
            try:
                _check_directory(current)
            except FileNotFoundError:
                return self.state_dir / relative
        return self.state_dir / relative

    def stat(self, relative: str) -> os.stat_result | None:
        try:
            return stat_regular_file(self.path(relative))
        except FileNotFoundError:
            return None

    def read(self, relative: str, *, offset: int = 0, limit: int = DEFAULT_READ_LIMIT) -> bytes | None:
        try:
            data, _ = read_regular_file(self.path(relative), offset=offset, limit=limit)
        except FileNotFoundError:
            return None
        return data

    def _plain_directory(self, *parts: str) -> Path:
        """``.supervisor/<parts>`` when the state folder and every folder below it are plain folders."""

        current = self.state_dir
        _check_directory(current)
        for part in parts:
            current = current / part
            _check_directory(current)
        return current

    def list_pi_threads(self) -> list[str]:
        try:
            directory = self._plain_directory("engines", "pi", "threads")
            names = sorted(entry.name for entry in os.scandir(directory) if entry.name.endswith(".json"))
        except (FileNotFoundError, UnsafePath, NotADirectoryError):
            return []
        return [f"engines/pi/threads/{name}" for name in names[:500]
                if is_allowed_state_path(f"engines/pi/threads/{name}")]

    def list_previous_runs(self) -> list[str]:
        try:
            directory = self._plain_directory("previous_runs")
            names = [entry.name for entry in os.scandir(directory) if re.fullmatch(r"run[0-9]{1,6}", entry.name)]
        except (FileNotFoundError, UnsafePath, NotADirectoryError):
            return []
        return sorted(names, key=lambda name: int(name[3:]))[:1000]

    # Project files the spec allows: the task file and the Goal map, plus the
    # Goal map inside the snapshot root that Bello logged for this run.
    def read_project_file(self, name: str, *, limit: int = 512 * 1024) -> bytes | None:
        if name not in {"TASK.md", "GOAL_MAP.md"}:
            raise UnsafePath(f"not an allowed project file: {name}")
        try:
            _check_directory(self.project_root)
            data, _ = read_regular_file(self.project_root / name, limit=limit)
        except (FileNotFoundError, UnsafePath, NotADirectoryError):
            return None
        return data

    def read_task_text(self, task_hash: str | None, *, limit: int = 512 * 1024) -> bytes | None:
        """A task given as text: kept under the first 12 hex digits of its sha256, read only if it matches."""

        if not isinstance(task_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", task_hash):
            return None
        try:
            data = self.read(f"controller/task/TASK-{task_hash[:12]}.md", limit=limit)
        except (UnsafePath, NotADirectoryError):
            return None
        if data is None or hashlib.sha256(data).hexdigest() != task_hash:
            return None
        return data

    def read_task_file(self, task_path: str | None, *, limit: int = 512 * 1024) -> bytes | None:
        """Read the configured task file only when it is a plain file inside the project."""

        if not task_path:
            return self.read_project_file("TASK.md", limit=limit)
        candidate = Path(task_path)
        if not candidate.is_absolute():
            candidate = self.project_root / candidate
        candidate = Path(os.path.abspath(candidate))
        try:
            candidate.relative_to(self.project_root)
        except ValueError:
            return None
        # Case-insensitive file systems (macOS, Windows) open ".Supervisor" as ".supervisor".
        if any(part.casefold() == STATE_DIR_NAME.casefold() for part in candidate.relative_to(self.project_root).parts):
            return None
        try:
            # Every parent between the project root and the file must be a plain directory.
            current = self.project_root
            for part in candidate.relative_to(self.project_root).parts[:-1]:
                current = current / part
                _check_directory(current)
            data, _ = read_regular_file(candidate, limit=limit)
        except (FileNotFoundError, UnsafePath, NotADirectoryError, OSError):
            return None
        return data

    def read_snapshot_goal_map(self, snapshot_root: str | None, *, limit: int = 512 * 1024) -> bytes | None:
        if not snapshot_root or not os.path.isabs(snapshot_root):
            return None
        root = Path(os.path.abspath(snapshot_root))
        try:
            _check_directory(root)
            data, _ = read_regular_file(root / "GOAL_MAP.md", limit=limit)
        except (FileNotFoundError, UnsafePath, NotADirectoryError, OSError):
            return None
        return data
