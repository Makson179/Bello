"""Glue: reader -> normalizer -> map builder, on a polling thread.

The engine serves the HTTP layer: a map snapshot, map operations after a
cursor (blocking with a timeout for Server-Sent Events), lazy node and agent
details, a few run documents, and replay controls.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from typing import Any

from .mapbuilder import MapBuilder
from .normalize import Normalizer
from .safe_files import RunFiles, UnsafePath
from .sources import RawRecord, ReadBatch, ReplayReader, RunReader

POLL_SECONDS = 0.3
LIVENESS_SECONDS = 2.0
FILE_LIMIT = 512 * 1024
RUN_FILES = {
    "task": None, "goal_map": None, "progress": "PROGRESS.md", "decisions": "DECISIONS.md",
    "final_report": "FINAL_REPORT.md", "handoff": "HANDOFF.md",
}


def pid_alive(pid: Any) -> bool | None:
    """Whether a process exists, without signalling it. ``None`` when unknown."""

    if not isinstance(pid, int) or pid <= 0:
        return None
    if os.name == "nt":  # pragma: no cover - exercised on Windows only
        # Never os.kill on Windows: it terminates the process.
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = wintypes.HANDLE
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return None
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    return True


class Engine:
    def __init__(self, files: RunFiles, *, replay: ReplayReader | None = None, poll_seconds: float = POLL_SECONDS,
                 sample_layout: bool = False):
        self.files = files
        self.replay = replay
        self.reader: RunReader | ReplayReader = replay or RunReader(files)
        self.poll_seconds = poll_seconds
        self.sample_layout = sample_layout
        self.cond = threading.Condition()
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None
        self._loaded = False
        self._final_docs_sent = False
        self._last_liveness = 0.0
        self.builder: MapBuilder
        self.normalizer: Normalizer
        self._new_model()

    # -- model -------------------------------------------------------------------
    def _task_text(self) -> str | None:
        data = self.files.read_project_file("TASK.md")
        if data is None and self.sample_layout:
            # Recorded samples keep the project files under project/.
            sample = RunFiles(self.files.state_dir, project_root=self.files.project_root / "project")
            data = sample.read_project_file("TASK.md")
        return data.decode("utf-8", errors="replace") if data else None

    def _new_model(self) -> None:
        self.normalizer = Normalizer()
        self.builder = MapBuilder(task_text=self._task_text(), project_name=self.files.project_root.name)
        if self.replay is not None:
            self.builder.run["replay"] = self._replay_state()

    @property
    def epoch(self) -> str:
        return self.builder.epoch

    def _replay_state(self) -> dict[str, Any] | None:
        replay = self.replay
        if replay is None:
            return None
        return {"playing": replay.playing and not replay.finished(), "speed": replay.speed, "t": replay.current_ts(),
                "start": replay.start_ts, "end": replay.end_ts, "finished": replay.finished()}

    # -- loop ----------------------------------------------------------------------
    def start(self) -> None:
        self.step()
        self._thread = threading.Thread(target=self._loop, name="bello-map-engine", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopped.set()
        if self._thread is not None:
            self._thread.join(timeout=2)

    def _loop(self) -> None:
        while not self._stopped.is_set():
            try:
                more = self.step()
            except Exception as exc:  # pragma: no cover - keep serving the last good map
                print(f"bello ui: map update failed: {type(exc).__name__}: {exc}", file=sys.stderr)
                more = False
            if not more:
                self._stopped.wait(self.poll_seconds)

    def _read_all(self) -> ReadBatch:
        """First load: read every file to the end, then order it like a replay.

        Documents describe the current state. Identity documents (config with
        its status masked, the thread journal, engine transcripts) come first so
        every record is attributed; the real status and the checkpoint come
        last, after the history they summarize.
        """

        combined = ReadBatch()
        for _ in range(100000):
            batch = self.reader.poll()
            combined.records.extend(batch.records)
            combined.new_run = combined.new_run or batch.new_run
            if not batch.more or self.replay is not None:
                break
        if self.replay is not None:
            combined.records.sort()
            return combined
        docs = [record for record in combined.records if record.source == "doc"]
        history = sorted(record for record in combined.records if record.source != "doc")
        now = time.time()
        first = history[0].ts if history else now
        last = history[-1].ts if history else now
        early, late = [], []
        for record in docs:
            if record.name == "config" and isinstance(record.data, dict):
                early.append(RawRecord(first - 1, record.rank, record.offset, "doc",
                                       {**record.data, "status": "running"}, record.name))
                late.append(RawRecord(last, record.rank, record.offset, "doc", record.data, record.name))
            elif record.name in {"journal", "claude_threads", "sessions"}:
                early.append(RawRecord(first - 1, record.rank, record.offset, "doc", record.data, record.name))
            else:
                late.append(RawRecord(last, record.rank, record.offset, "doc", record.data, record.name))
        combined.records = early + history + late
        return combined

    def step(self) -> bool:
        if not self._loaded:
            batch = self._read_all()
            self._loaded = True
        else:
            batch = self.reader.poll()
        with self.cond:
            if batch.new_run and self.builder.rows and self.replay is None:
                self._new_model()
            events = self.normalizer.feed_all(batch.records)
            self.builder.apply(events)
            if self.replay is not None:
                if self.replay.finished() and not self._final_docs_sent:
                    self._final_docs_sent = True
                    self.builder.apply(self.normalizer.feed_all(self.replay.final_docs()))
                state = self._replay_state()
                if state != self.builder.run.get("replay"):
                    self.builder.run["replay"] = state
                    self.builder.run["clock"] = state["t"] if state else None
                    self.builder._op(["run", {"replay": state, "clock": self.builder.run["clock"]}])
            else:
                self._check_liveness()
            flushed = self.builder.flush()
            if flushed:
                self.cond.notify_all()
        return bool(batch.more)

    def _check_liveness(self) -> None:
        now = time.monotonic()
        if now - self._last_liveness < LIVENESS_SECONDS:
            return
        self._last_liveness = now
        run = self.builder.run
        alive = pid_alive(run.get("pid")) if run.get("live") else None
        if alive != run.get("alive"):
            run["alive"] = alive
            self.builder._op(["run", {"alive": alive}])

    # -- server interface ---------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        with self.cond:
            return self.builder.snapshot()

    def wait_ops(self, epoch: str, cursor: int, timeout: float) -> tuple[str, int, list[Any], bool]:
        with self.cond:
            if epoch != self.builder.epoch:
                return self.builder.epoch, self.builder.cursor, [], True
            batches = self.builder.ops_since(cursor)
            if batches is None:
                return self.builder.epoch, self.builder.cursor, [], True
            if not batches:
                self.cond.wait(timeout)
                if epoch != self.builder.epoch:
                    return self.builder.epoch, self.builder.cursor, [], True
                batches = self.builder.ops_since(cursor)
                if batches is None:
                    return self.builder.epoch, self.builder.cursor, [], True
            if not batches:
                return epoch, cursor, [], False
            ops: list[Any] = []
            for _, batch in batches:
                ops.extend(batch)
            return epoch, batches[-1][0], ops, False

    def node_details(self, node_id: str) -> dict[str, Any] | None:
        with self.cond:
            return self.builder.node_details(node_id)

    def agent_details(self, agent_id: str) -> dict[str, Any] | None:
        with self.cond:
            return self.builder.agent_details(agent_id)

    def run_file(self, name: str) -> dict[str, Any] | None:
        if name not in RUN_FILES:
            return None
        data: bytes | None
        try:
            if name == "task":
                text = self._task_text()
                data = text.encode("utf-8") if text is not None else None
            elif name == "goal_map":
                with self.cond:
                    snapshot_root = self.builder.snapshot_root
                    finished = self.builder.done_node is not None
                data = None if finished else self.files.read_snapshot_goal_map(snapshot_root)
                if data is None:
                    data = self.files.read_project_file("GOAL_MAP.md")
            else:
                data = self.files.read(RUN_FILES[name] or "", limit=FILE_LIMIT)
        except UnsafePath:
            return None
        if data is None:
            return {"name": name, "text": None}
        return {"name": name, "text": data.decode("utf-8", errors="replace"), "truncated": len(data) >= FILE_LIMIT}

    def replay_control(self, action: str, value: Any) -> dict[str, Any] | None:
        replay = self.replay
        if replay is None:
            return None
        with self.cond:
            if action == "play":
                replay.set_playing(True)
            elif action == "pause":
                replay.set_playing(False)
            elif action == "speed":
                try:
                    speed = float(value)
                except (TypeError, ValueError):
                    return {"error": "invalid speed"}
                replay.set_speed(min(max(speed, 0.1), 1000.0))
            elif action == "restart":
                replay.restart()
                self._final_docs_sent = False
                self._new_model()
            else:
                return {"error": "unknown action"}
            state = self._replay_state()
            self.builder.run["replay"] = state
            self.builder._op(["run", {"replay": state}])
            self.builder.flush()
            self.cond.notify_all()
            return {"ok": True, "replay": state}
