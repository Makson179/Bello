"""Glue: reader -> normalizer -> map builder, on a polling thread.

The engine serves the HTTP layer: a map snapshot, map operations after a
cursor (blocking with a timeout for Server-Sent Events), lazy node and agent
details, a few run documents, and replay controls.
"""
from __future__ import annotations

import json
import math
import os
import sys
import threading
import time
from typing import Any

from .mapbuilder import TERMINAL, MapBuilder
from .normalize import Normalizer
from .safe_files import RunFiles, UnsafePath
from .sources import RawRecord, ReadBatch, ReplayReader, RunReader
from .stats import StatsLedger
from .wire import json_bytes

POLL_SECONDS = 0.3
LIVENESS_SECONDS = 2.0
# How long the controller must be gone before the map says the run stopped: Bello's watchdog restarts a
# crashed controller after 1, 2 or 4 s (watchdog.py), and the new one writes run.meta before anything else.
STOPPED_AFTER_SECONDS = 15.0
FILE_LIMIT = 512 * 1024
RUN_FILES = {
    "task": None, "goal_map": None, "progress": "PROGRESS.md", "decisions": "DECISIONS.md",
    "final_report": "FINAL_REPORT.md", "handoff": "HANDOFF.md",
}


def _bounded(value: Any, *, depth: int = 0) -> Any:
    """Cap strings, lists and nesting so one large packet stays readable and small."""

    if depth > 6:
        return "…"
    if isinstance(value, str):
        return value if len(value) <= 2000 else value[:2000] + f"… [{len(value) - 2000:,} more characters]"
    if isinstance(value, list):
        items = [_bounded(item, depth=depth + 1) for item in value[:40]]
        if len(value) > 40:
            items.append(f"… [{len(value) - 40} more items]")
        return items
    if isinstance(value, dict):
        return {str(key): _bounded(item, depth=depth + 1) for key, item in list(value.items())[:80]}
    return value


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
        self._gone_since: float | None = None
        self.builder: MapBuilder
        self.normalizer: Normalizer
        self.stats: StatsLedger
        self._new_model()

    # -- model -------------------------------------------------------------------
    def _project_file(self, name: str) -> bytes | None:
        data = self.files.read_project_file(name)
        if data is None and self.sample_layout:
            # Recorded samples keep the project files under project/.
            sample = RunFiles(self.files.state_dir, project_root=self.files.project_root / "project")
            data = sample.read_project_file(name)
        return data

    def _task_text(self) -> str | None:
        data = self.files.read_task_text(self._config_task_hash())
        if data is None:
            data = self._project_file("TASK.md")
        return data.decode("utf-8", errors="replace") if data else None

    def _config_task_hash(self) -> str | None:
        """The hash of the run's task in config.json (it finds a task given as text in the command)."""
        try:
            raw = self.files.read("config.json", limit=2 * 1024 * 1024)
            value = json.loads(raw).get("task_hash") if raw else None
        except (OSError, ValueError, AttributeError, UnsafePath):
            return None
        return value if isinstance(value, str) else None

    def _refresh_task(self) -> None:
        # A task given as text is kept once the run owns the folder, after the map started, and a
        # later run in the folder may give another: follow the run's task_hash.
        if self.replay is not None:
            return
        task_hash = self._config_task_hash()
        if task_hash == self._seen_task_hash:
            return
        self._seen_task_hash = task_hash
        data = self.files.read_task_text(task_hash)
        if data is not None:
            self.builder.set_task_text(data.decode("utf-8", errors="replace"), from_command=True)

    def _new_model(self) -> None:
        self.normalizer = Normalizer()
        self._seen_task_hash = self._config_task_hash()
        given = self.files.read_task_text(self._seen_task_hash)
        task = given if given is not None else self._project_file("TASK.md")
        self.builder = MapBuilder(task_text=task.decode("utf-8", errors="replace") if task else None,
                                  project_name=self.files.project_root.name)
        self.builder.task_from_command = given is not None
        self.stats = StatsLedger()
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
        # Descriptions come after everything they describe; they never set the run's times.
        narration = sorted(record for record in combined.records if record.source == "narration")
        history = sorted(record for record in combined.records if record.source not in {"doc", "narration"})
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
        combined.records = early + history + late + narration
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
            self._refresh_task()
            events = self.normalizer.feed_all(batch.records)
            self.builder.apply(events)
            self.stats.apply(events)
            if self.replay is not None:
                if self.replay.finished() and not self._final_docs_sent:
                    self._final_docs_sent = True
                    final = self.normalizer.feed_all(self.replay.final_docs())
                    self.builder.apply(final)
                    self.stats.apply(final)
                    if pid_alive(self.builder.run.get("pid")) is False:
                        # The recording ends where the run stopped: its controller is gone, no end was recorded.
                        self.builder.note_stopped()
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
        if alive is False:
            self._gone_since = self._gone_since if self._gone_since is not None else now
            if now - self._gone_since >= STOPPED_AFTER_SECONDS:
                self.builder.note_stopped()
        else:
            self._gone_since = None

    # -- server interface ---------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        with self.cond:
            return self.builder.snapshot()

    def locked_snapshot(self) -> tuple[str, int, bytes]:
        """``(epoch, cursor, JSON)`` of the snapshot, serialized while the engine is locked.

        Node dicts change in place as the run moves, so they are never handed
        to another thread unserialized.
        """

        with self.cond:
            snapshot = self.builder.snapshot()
            return snapshot["epoch"], int(snapshot["cursor"]), json_bytes(snapshot)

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

    def runtime_model(self) -> str | None:
        """The model this run's runtime supervisor ran on, as the run's own record names it; None when it names none.

        The models a run got from ``--runtime-mod`` and the other model flags are not saved in the project's config:
        the saved runtime model may be one this run never used, of a provider this account cannot reach. Whatever
        asks a model about a run after it (the mascot's answers, ``bello describe``) follows the run.
        """

        with self.cond:
            models = [info.get("model") for info in self.normalizer.threads.values()
                      if isinstance(info, dict) and info.get("bello_role") == "runtime"]
        for model in reversed(models):  # the latest runtime thread: the run that is in the folder now
            if isinstance(model, str) and model.strip() and len(model) <= 200:
                return model.strip()
        return None

    def stats_view(self, *, ledger: bool = False) -> bytes:
        """Savings and checks as of the run's present moment (stats.py), serialized while the engine is locked."""

        with self.cond:
            run = self.builder.run
            ended = run.get("status") in TERMINAL or bool(run.get("ended"))
            if self.replay is not None:
                now = self.replay.current_ts()
            elif run.get("ended"):
                now = run["ended"]
            elif ended or not run.get("live") or run.get("alive") is False:
                now = run.get("lastTs") or time.time()
            else:
                now = max(time.time(), run.get("lastTs") or 0)
            view = self.stats.view(now=float(now), started=run.get("started"), config=self.normalizer.config, ended=ended,
                                   accepted=run.get("status") == "complete" if run.get("status") in TERMINAL else None, ledger=ledger)
            return json_bytes(view)

    def node_details(self, node_id: str) -> dict[str, Any] | None:
        with self.cond:
            detail = self.builder.node_details(node_id)
            node = self.builder.nodes.get(node_id.partition("#")[0])
            latest_restart = self.builder.latest_restart
            latest_end = self.builder.end_node
        if detail is None or node is None:
            return detail
        if node.get("k") == "end" and node_id == latest_end:
            # The end vertex: Bello's own report of this run (an earlier end in the folder had its own).
            block = self._document_block("final_report", "Final report (FINAL_REPORT.md)", keep="start")
            if block:
                detail["blocks"].append(block)
        elif node.get("k") == "task":
            # The run's own notes, as Bello keeps them while the run goes on.
            for name, label, empty in (("progress", "Progress notes (PROGRESS.md)", "No progress notes yet."),
                                       ("decisions", "Decisions (DECISIONS.md)", "No decisions recorded in this run.")):
                block = self._document_block(name, label)
                detail["blocks"].append(block or {"type": "partial", "text": f"{label.split(' (')[1].rstrip(')')}: {empty}"})
        elif node.get("k") == "restart" and node_id == latest_restart:
            # Bello keeps only the latest handoff: it belongs to the latest restart.
            block = self._document_block("handoff", "Handoff to the new coder (HANDOFF.md)", mono=True, keep="start")
            if block:
                detail["blocks"].append(block)
        return detail

    _TEMPLATES = {"progress": "# Progress\n\n- Current step: not started\n- Completed steps: none\n- Known issues: none",
                  "decisions": "# Decisions"}

    def _document_block(self, name: str, label: str, *, mono: bool = False, limit: int = 20000,
                        keep: str = "end") -> dict[str, Any] | None:
        """A run document for a panel: None when it is missing or still Bello's empty template.

        ``keep``: the part a long document keeps; a report starts with its result, notes grow at the end.
        """

        document = self.run_file(name) or {}
        text = (document.get("text") or "").strip()
        if not text or text == self._TEMPLATES.get(name):
            return None
        if document.get("truncated"):
            keep = "start"  # the map read only the start of a file larger than it reads
        part = text[:limit] if keep == "start" else text[-limit:]
        block: dict[str, Any] = {"type": "output" if mono else "quote", "label": label, "text": part}
        if document.get("truncated"):
            block["note"] = f"The first {len(part):,} characters: the file is larger than the map reads ({FILE_LIMIT // 1024:,} KiB)."
        elif len(text) > limit:
            block["note"] = (f"The first {limit:,} of {len(text):,} characters." if keep == "start"
                             else f"The last {limit:,} of {len(text):,} characters.")
        return block

    def agent_details(self, agent_id: str) -> dict[str, Any] | None:
        with self.cond:
            detail = self.builder.agent_details(agent_id)
            goal = bool(self.builder.run.get("goal"))
        if detail is not None and goal and agent_id in {"coder", "revision"}:
            goal_map = self.run_file("goal_map") or {}
            if goal_map.get("text"):
                detail["blocks"].append({"type": "quote", "label": "Goal map (GOAL_MAP.md, as the coder keeps it)",
                                         "text": goal_map["text"][:20000]})
        return detail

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
                    # Once the run ended, the copy is gone (or preserved for recovery): the project's file counts.
                    finished = self.builder.done_node is not None or self.builder.run.get("status") in TERMINAL
                data = None if finished else self.files.read_snapshot_goal_map(snapshot_root)
                if data is None:
                    data = self._project_file("GOAL_MAP.md")
            else:
                data = self.files.read(RUN_FILES[name] or "", limit=FILE_LIMIT)
        except UnsafePath:
            return None
        if data is None:
            return {"name": name, "text": None}
        return {"name": name, "text": data.decode("utf-8", errors="replace"), "truncated": len(data) >= FILE_LIMIT}

    def wake_record(self, offset: int) -> dict[str, Any] | None:
        """One full wake record, read lazily and bounded (only offsets the map recorded)."""

        with self.cond:
            known = offset in set(self.normalizer.wake_offsets.values())
        if not known:
            return None
        try:
            record = self.reader.read_wake(offset)
        except (UnsafePath, OSError):
            return None
        if record is None:
            return None
        return {"offset": offset, "use_case": record.get("use_case"), "wake": record.get("wake_sequence"),
                "status": record.get("status"), "packet": _bounded(record.get("packet")),
                "decision": _bounded(record.get("decision"))}

    def replay_control(self, action: str, value: Any) -> dict[str, Any] | None:
        replay = self.replay
        if replay is None:
            return None
        with self.cond:
            if action == "play" and replay.finished():
                action = "restart"  # Play at the end plays the replay again
            if action == "play":
                replay.set_playing(True)
            elif action == "pause":
                replay.set_playing(False)
            elif action == "speed":
                try:
                    speed = float(value)
                except (TypeError, ValueError, OverflowError):
                    return {"error": "invalid speed"}
                if math.isnan(speed):
                    # NaN passes min/max untouched; infinities clamp like any other number.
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
