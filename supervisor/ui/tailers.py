"""Polling followers for a run's files.

Bello appends to most JSONL files by rewriting them through an atomic replace,
so every appended line produces a new inode. File-system watchers lose track of
such files; a cheap ``stat`` poll that reads from the last offset does not.

* :class:`JsonlTailer` keeps ``(offset, head hash)``. A shrinking file or a
  changed head means the file was truncated or a new run started; the tailer
  reports a reset and starts over from the beginning.
* :class:`DocWatcher` re-reads a whole JSON or Markdown document when its size,
  mtime or inode changes. Atomic replace guarantees a complete document.
* :class:`JournalReader` reads the runtime's SQLite thread journal without ever
  creating files next to it (see the class docstring).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .safe_files import FileIdentity, RunFiles, UnsafePath

HEAD_BYTES = 256
# How much one poll may read from one JSONL file. Larger files are consumed over
# several polls so a 70 MB wake log never blocks the server for long.
DEFAULT_CHUNK_BYTES = 16 * 1024 * 1024
MAX_LINE_BYTES = 8 * 1024 * 1024


@dataclass
class TailBatch:
    reset: bool = False
    reason: str = ""
    # (byte offset of the line, parsed record)
    records: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    invalid_lines: int = 0
    more: bool = False


class JsonlTailer:
    """Follow one JSONL file by offset; detect truncation and replacement."""

    def __init__(self, files: RunFiles, relative: str, *, chunk_bytes: int = DEFAULT_CHUNK_BYTES,
                 keep_line: bool = False, transform=None):
        self.files = files
        self.relative = relative
        self.chunk_bytes = chunk_bytes
        self.keep_line = keep_line
        # Optional per-record reducer (for example: drop huge wake packets early).
        self.transform = transform
        self.offset = 0
        self.head_len = 0
        self.head_hash = ""
        self.identity: FileIdentity | None = None
        self.lines_read = 0
        # Set while the rest of a line longer than one read is being dropped.
        self.skipping = False

    def _reset_state(self) -> None:
        self.offset = 0
        self.head_len = 0
        self.head_hash = ""
        self.identity = None
        self.lines_read = 0
        self.skipping = False

    def _head(self, length: int) -> bytes:
        data = self.files.read(self.relative, limit=length)
        return data or b""

    def poll(self) -> TailBatch:
        batch = TailBatch()
        try:
            metadata = self.files.stat(self.relative)
        except UnsafePath as exc:
            batch.reason = f"unsafe: {exc}"
            return batch
        if metadata is None:
            if self.offset or self.head_len:
                self._reset_state()
                batch.reset = True
                batch.reason = "missing"
            return batch
        identity = FileIdentity.from_stat(metadata)
        if self.identity == identity and identity.size == self.offset:
            return batch
        if identity.size < self.offset:
            self._reset_state()
            batch.reset = True
            batch.reason = "truncated"
        elif self.head_len:
            head = self._head(self.head_len)
            if len(head) < self.head_len or hashlib.sha256(head).hexdigest() != self.head_hash:
                self._reset_state()
                batch.reset = True
                batch.reason = "replaced"
        self.identity = identity
        if identity.size == self.offset:
            return batch
        try:
            data = self.files.read(self.relative, offset=self.offset, limit=self.chunk_bytes)
        except (UnsafePath, OSError) as exc:
            batch.reason = f"read failed: {exc}"
            return batch
        if not data:
            return batch
        if self.head_len < HEAD_BYTES:
            # The head grows with the file until it holds HEAD_BYTES bytes.
            head = data[:HEAD_BYTES] if self.offset == 0 else self._head(min(HEAD_BYTES, identity.size))
            if len(head) > self.head_len:
                self.head_len = len(head)
                self.head_hash = hashlib.sha256(head).hexdigest()
        if self.skipping:
            # Drop the tail of a line that did not fit in one read.
            first = data.find(b"\n")
            if first < 0:
                self.offset += len(data)
                batch.more = self.offset < identity.size
                return batch
            self.skipping = False
            self.offset += first + 1
            data = data[first + 1:]
            if not data:
                batch.more = self.offset < identity.size
                return batch
        end = data.rfind(b"\n")
        if end < 0:
            if len(data) >= min(self.chunk_bytes, MAX_LINE_BYTES):
                # A line longer than one read (or the limit) is skipped rather than buffered forever.
                self.offset += len(data)
                self.skipping = True
                batch.invalid_lines += 1
                batch.more = self.offset < identity.size
            return batch
        complete = data[: end + 1]
        position = self.offset
        for raw in complete.split(b"\n")[:-1]:
            line_offset = position
            position += len(raw) + 1
            if not raw.strip():
                continue
            if len(raw) > MAX_LINE_BYTES:
                batch.invalid_lines += 1
                continue
            try:
                record = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                batch.invalid_lines += 1
                continue
            if isinstance(record, dict):
                if self.keep_line:
                    record["__bytes"] = len(raw)
                if self.transform is not None:
                    record = self.transform(record)
                batch.records.append((line_offset, record))
                self.lines_read += 1
            else:
                batch.invalid_lines += 1
        self.offset += len(complete)
        batch.more = self.offset < identity.size
        return batch

    def read_line_at(self, offset: int, *, limit: int = MAX_LINE_BYTES) -> dict[str, Any] | None:
        """Lazy access to one large record (for example a full wake packet)."""

        data = self.files.read(self.relative, offset=max(0, int(offset)), limit=limit)
        if not data:
            return None
        line = data.split(b"\n", 1)[0]
        try:
            record = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            return None
        return record if isinstance(record, dict) else None


class DocWatcher:
    """Re-read a whole document when it changes."""

    def __init__(self, files: RunFiles, relative: str, *, limit: int = 8 * 1024 * 1024, parse_json: bool = True):
        self.files = files
        self.relative = relative
        self.limit = limit
        self.parse_json = parse_json
        self.identity: FileIdentity | None = None
        self.value: Any = None
        self.missing = True

    def forget(self) -> None:
        """Report the document again on the next poll, even when it did not change."""

        self.identity = None
        self.value = None

    def poll(self) -> tuple[bool, Any]:
        """Return ``(changed, value)``."""

        try:
            metadata = self.files.stat(self.relative)
        except UnsafePath:
            return False, self.value
        if metadata is None:
            changed = not self.missing
            self.missing = True
            self.identity = None
            self.value = None
            return changed, None
        identity = FileIdentity.from_stat(metadata)
        if identity == self.identity:
            return False, self.value
        if identity.size > self.limit:
            # Too large to re-read on every change; keep the previous value.
            self.identity = identity
            return False, self.value
        for attempt in range(2):
            try:
                data = self.files.read(self.relative, limit=self.limit)
            except (UnsafePath, OSError):
                # A Windows sharing violation during os.replace: retry once.
                if attempt == 0:
                    time.sleep(0.05)
                    continue
                return False, self.value
            break
        if data is None:
            return False, self.value
        if self.parse_json:
            try:
                value = json.loads(data) if data.strip() else None
            except (ValueError, UnicodeDecodeError):
                # A torn read is impossible under atomic replace, but tolerate it.
                return False, self.value
        else:
            value = data.decode("utf-8", errors="replace")
        self.identity = identity
        self.missing = False
        changed = value != self.value
        self.value = value
        return changed, value


class JournalReader:
    """Read thread metadata from ``engines/runtime.sqlite3`` strictly read-only.

    Opening a WAL database with ``mode=ro`` makes SQLite create ``-wal`` and
    ``-shm`` files next to it when they are missing, which would write into
    ``.supervisor``. So:

    * when no ``-wal`` file exists (the run is finished or idle), the main file
      is complete and is opened with ``immutable=1``, which creates nothing and
      takes no locks;
    * when a ``-wal`` file exists (a live run), the main file and the WAL are
      copied into a private temporary directory and the copy is read. Copies
      are throttled.

    Recorded samples ship ``runtime.sqlite3.export.json`` instead of the
    database; it is used when no database exists.
    """

    MAX_DB_BYTES = 128 * 1024 * 1024

    def __init__(self, files: RunFiles, *, min_copy_interval: float = 2.0):
        self.files = files
        self.min_copy_interval = min_copy_interval
        self._identity: tuple[Any, ...] | None = None
        self._last_copy = 0.0
        self.threads: dict[str, dict[str, Any]] = {}
        self.tools_by_call: dict[str, dict[str, Any]] = {}

    def forget(self) -> None:
        """Report the threads again on the next poll, even when they did not change."""

        self._identity = None
        self.threads = {}
        self.tools_by_call = {}

    def _db_identity(self) -> tuple[Any, ...] | None:
        main = self.files.stat("engines/runtime.sqlite3")
        if main is None:
            export = self.files.stat("engines/runtime.sqlite3.export.json")
            return ("export", FileIdentity.from_stat(export)) if export is not None else None
        wal = self.files.stat("engines/runtime.sqlite3-wal")
        return ("db", FileIdentity.from_stat(main), FileIdentity.from_stat(wal) if wal else None)

    def poll(self, *, now: float | None = None) -> bool:
        """Refresh when the journal changed; return whether threads changed."""

        now = time.monotonic() if now is None else now
        try:
            identity = self._db_identity()
        except UnsafePath:
            return False
        if identity is None or identity == self._identity:
            return False
        live = identity[0] == "db" and identity[2] is not None
        if live and now - self._last_copy < self.min_copy_interval and self._identity is not None:
            return False
        try:
            threads, tools = self._load(identity)
        except (sqlite3.Error, OSError, UnsafePath, ValueError):
            return False
        self._identity = identity
        if live:
            self._last_copy = now
        changed = threads != self.threads
        self.threads = threads
        self.tools_by_call = tools
        return changed

    def _load(self, identity: tuple[Any, ...]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        if identity[0] == "export":
            data = self.files.read("engines/runtime.sqlite3.export.json", limit=64 * 1024 * 1024) or b"{}"
            payload = json.loads(data)
            raw_threads = payload.get("threads") if isinstance(payload, dict) else None
            threads = {}
            if isinstance(raw_threads, dict):
                for thread_id, value in raw_threads.items():
                    if isinstance(thread_id, str) and isinstance(value, dict):
                        threads[thread_id] = _thread_summary(value)
            tools = {}
            for row in (payload.get("tools") or []) if isinstance(payload, dict) else []:
                if isinstance(row, dict) and isinstance(row.get("call_id"), str):
                    tools[row["call_id"]] = {"thread_id": row.get("thread_id"), "status": row.get("status")}
            return threads, tools
        main_path = self.files.path("engines/runtime.sqlite3")
        if identity[1].size > self.MAX_DB_BYTES:
            raise ValueError("journal too large")
        if identity[2] is None:
            uri = "file:" + _sqlite_uri_path(main_path) + "?mode=ro&immutable=1"
            connection = sqlite3.connect(uri, uri=True, timeout=0.2)
            try:
                return _query_journal(connection)
            finally:
                connection.close()
        workdir = tempfile.mkdtemp(prefix="bello-ui-journal-")
        try:
            copy = Path(workdir) / "journal.sqlite3"
            data = self.files.read("engines/runtime.sqlite3", limit=self.MAX_DB_BYTES) or b""
            copy.write_bytes(data)
            wal = self.files.read("engines/runtime.sqlite3-wal", limit=self.MAX_DB_BYTES)
            if wal:
                (Path(workdir) / "journal.sqlite3-wal").write_bytes(wal)
            connection = sqlite3.connect(str(copy), timeout=0.2)
            try:
                return _query_journal(connection)
            finally:
                connection.close()
        finally:
            shutil.rmtree(workdir, ignore_errors=True)


def _sqlite_uri_path(path: Path) -> str:
    text = path.as_posix()
    if os.name == "nt" and not text.startswith("/"):
        text = "/" + text
    # "%" first: SQLite decodes %HH in URI paths.
    return text.replace("%", "%25").replace("?", "%3f").replace("#", "%23")


def _query_journal(connection: sqlite3.Connection) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    threads: dict[str, dict[str, Any]] = {}
    for thread_id, data in connection.execute("SELECT id, data FROM threads"):
        try:
            value = json.loads(data)
        except (TypeError, ValueError):
            continue
        if isinstance(thread_id, str) and isinstance(value, dict):
            threads[thread_id] = _thread_summary(value)
    tools: dict[str, dict[str, Any]] = {}
    try:
        for thread_id, call_id, status in connection.execute("SELECT thread_id, call_id, status FROM tools"):
            if isinstance(call_id, str):
                tools[call_id] = {"thread_id": thread_id, "status": status}
    except sqlite3.Error:
        pass
    return threads, tools


def _thread_summary(value: dict[str, Any]) -> dict[str, Any]:
    """Keep only identity fields; never the instructions or the transcript."""

    def text(key: str, limit: int = 200) -> str | None:
        item = value.get(key)
        return item[:limit] if isinstance(item, str) and item else None

    return {
        "engine": text("engine", 40),
        "model": text("qualifiedModel") or text("model"),
        "effort": text("effort", 40),
        "role": text("belloRole", 60),
        "parent": text("parentThreadId", 80),
        "closed": bool(value.get("closed")),
        "ephemeral": bool(value.get("ephemeral")),
        "last_turn_status": text("lastTurnStatus", 40),
    }
