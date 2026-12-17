"""Readers that turn a run folder into an ordered stream of raw records.

:class:`RunReader` follows a live (or finished) ``.supervisor`` folder with the
polling tailers. :class:`ReplayReader` loads a recorded folder once and hands
out its records over time, so a finished run can be watched as if it were live.

A raw record is ``(ts, rank, offset, source, data)``. ``ts`` is epoch seconds,
``rank`` breaks ties between sources, ``offset`` keeps file order. Documents
(``config.json``, ``run_checkpoint.json``, engine files, the thread journal)
are delivered as ``source="doc"`` records whenever they change.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .safe_files import RunFiles, UnsafePath
from .tailers import DocWatcher, JournalReader, JsonlTailer

# Lower rank first when two records share a timestamp.
SOURCE_RANK = {"events": 0, "activity": 1, "trace": 2, "log": 3, "wakes": 4, "doc": 5, "narration": 6}
JSONL_SOURCES = (
    ("events", "events.jsonl"),
    ("activity", "activity.jsonl"),
    ("trace", "runtime_trace.jsonl"),
    ("log", "log.jsonl"),
    ("wakes", "supervisor_wakes.jsonl"),
    # The describer's texts (supervisor/ui/narration.py). They describe the run, they are
    # not part of it: they never move its clock and a replay hands them out up front.
    ("narration", "narration.jsonl"),
)
DOCS = (
    ("config", "config.json", True, 2 * 1024 * 1024),
    ("checkpoint", "run_checkpoint.json", True, 8 * 1024 * 1024),
    ("health", "HEALTH.json", True, 1024 * 1024),
    ("metrics", "runtime_metrics.json", True, 1024 * 1024),
    ("claude_threads", "engines/claude/threads.json", True, 48 * 1024 * 1024),
    ("sessions", "engines/commands/sessions.json", True, 16 * 1024 * 1024),
    ("final_report", "FINAL_REPORT.md", False, 1024 * 1024),
    ("handoff", "HANDOFF.md", False, 512 * 1024),
)


def parse_ts(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


@dataclass(order=True)
class RawRecord:
    ts: float
    rank: int
    offset: int
    source: str = field(compare=False)
    data: Any = field(compare=False)
    name: str = field(default="", compare=False)


def record_ts(source: str, data: dict[str, Any]) -> float | None:
    if source in {"activity", "narration"}:
        return parse_ts(data.get("ts"))
    return parse_ts(data.get("timestamp"))


@dataclass
class ReadBatch:
    records: list[RawRecord] = field(default_factory=list)
    new_run: bool = False
    resets: list[str] = field(default_factory=list)
    more: bool = False


_PACKET_FIELDS = ("current_summary", "triggering_item_id", "completion_attempt_count", "last_readiness_marker_sequence",
                  "latest_event_sequence", "generation")
_DECISION_LIMIT = 4000


def slim_wake(record: dict[str, Any]) -> dict[str, Any]:
    """Keep what the map needs from a wake record; the full packet stays on disk.

    Wake records reach hundreds of kilobytes each. The map shows the decision
    and a few packet facts, and ``/api/wake`` reads the full record lazily.
    """

    packet = record.get("packet") if isinstance(record.get("packet"), dict) else {}
    slim_packet = {key: packet.get(key) for key in _PACKET_FIELDS if key in packet}
    if isinstance(slim_packet.get("current_summary"), str):
        slim_packet["current_summary"] = slim_packet["current_summary"][:600]
    approval = packet.get("approval_context")
    if isinstance(approval, dict):
        slim_packet["approval_context"] = {key: approval.get(key) for key in ("command", "server_request_id", "method", "cwd")}
        if isinstance(slim_packet["approval_context"].get("command"), str):
            slim_packet["approval_context"]["command"] = slim_packet["approval_context"]["command"][:1200]
    decision = record.get("decision")
    if isinstance(decision, dict):
        decision = {key: (value[:_DECISION_LIMIT] if isinstance(value, str) else value) for key, value in decision.items()
                    if key in {"decision", "reason", "message_to_coder", "advisory_to_coder", "forward_to_coder", "report_to_coder",
                               "behavior_surface", "files_reviewed", "uncovered_behaviors", "validation_gaps", "claim_evidence_mismatches",
                               "approval_decision"}}
        for key in ("behavior_surface", "uncovered_behaviors", "validation_gaps", "claim_evidence_mismatches"):
            if isinstance(decision.get(key), list):
                decision[key] = decision[key][:20]
        if isinstance(decision.get("files_reviewed"), list):
            decision["files_reviewed"] = decision["files_reviewed"][:50]
    return {"timestamp": record.get("timestamp"), "use_case": record.get("use_case"), "wake_sequence": record.get("wake_sequence"),
            "status": record.get("status"), "thread_id": record.get("thread_id"), "turn_id": record.get("turn_id"),
            "error": (record.get("error") or "")[:600] if isinstance(record.get("error"), str) else record.get("error"),
            "decision": decision, "packet": slim_packet, "__bytes": record.get("__bytes")}


class RunReader:
    """Poll a run folder; never write to it and never take its locks."""

    def __init__(self, files: RunFiles):
        self.files = files
        self.tailers = {source: JsonlTailer(files, name, keep_line=(source == "wakes"),
                                            transform=slim_wake if source == "wakes" else None)
                        for source, name in JSONL_SOURCES}
        self.docs = {key: DocWatcher(files, name, limit=limit, parse_json=parse) for key, name, parse, limit in DOCS}
        self.journal = JournalReader(files)
        self._last_ts = 0.0
        self._doc_counter = 0

    def poll(self) -> ReadBatch:
        batch = ReadBatch()
        for source, _name in JSONL_SOURCES:
            tailer = self.tailers[source]
            result = tailer.poll()
            if result.reset:
                batch.resets.append(source)
                # A replaced or truncated events.jsonl means a new run started
                # (a fresh run clears the folder; a resume keeps events.jsonl).
                if source == "events" and result.reason in {"replaced", "truncated", "missing"}:
                    batch.new_run = True
                    # The new map starts empty: hand it every document again, changed or not.
                    for watcher in self.docs.values():
                        watcher.forget()
                    self.journal.forget()
            for offset, data in result.records:
                ts = record_ts(source, data)
                if ts is None:
                    ts = self._last_ts
                if source != "narration":
                    self._last_ts = max(self._last_ts, ts)
                batch.records.append(RawRecord(ts, SOURCE_RANK[source], offset, source, data))
            batch.more = batch.more or result.more
        # Documents carry no time of their own: stamp them with the newest record
        # seen, or with now before the run has written anything.
        doc_ts = self._last_ts or time.time()
        for key, watcher in self.docs.items():
            changed, value = watcher.poll()
            if changed:
                self._doc_counter += 1
                batch.records.append(RawRecord(doc_ts, SOURCE_RANK["doc"], self._doc_counter, "doc", value, key))
        try:
            if self.journal.poll():
                self._doc_counter += 1
                batch.records.append(RawRecord(doc_ts, SOURCE_RANK["doc"], self._doc_counter, "doc",
                                               self.journal.threads, "journal"))
        except UnsafePath:
            pass
        batch.records.sort()
        return batch

    def read_wake(self, offset: int) -> dict[str, Any] | None:
        return self.tailers["wakes"].read_line_at(offset)


class ReplayReader:
    """Replay a recorded run folder as if it were live.

    All records are loaded once and released in timestamp order. ``speed``
    multiplies the recorded pace (``0`` releases everything at once);
    documents are released at their final state, before the first record.
    ``until`` opens the replay paused at that run time; Play continues it.
    """

    def __init__(self, files: RunFiles, *, speed: float = 30.0, until: float | None = None,
                 clock=time.monotonic):
        self.files = files
        self.speed = max(0.0, float(speed))
        self.clock = clock
        loader = RunReader(files)
        everything: list[RawRecord] = []
        docs: list[RawRecord] = []
        narration: list[RawRecord] = []
        for _ in range(10000):
            batch = loader.poll()
            for record in batch.records:
                (docs if record.source == "doc" else narration if record.source == "narration" else everything).append(record)
            if not batch.more:
                break
        everything.sort()
        self.wake_reader = loader
        self.docs = docs
        self.start_ts = everything[0].ts if everything else time.time()
        self.end_ts = everything[-1].ts if everything else self.start_ts
        # The describer's texts are released at the time they were written, like every other record: a
        # replay shows a step's description only from the moment the live run showed it. Texts written
        # after the run's last record come with the replay's end (and all at once at speed 0).
        for record in narration:
            ts = record.ts if isinstance(record.ts, (int, float)) else self.end_ts
            everything.append(RawRecord(min(max(ts, self.start_ts), self.end_ts), record.rank, record.offset, record.source,
                                        record.data))
        everything.sort()
        self.records = everything
        self.until = (self.start_ts + until) if until is not None else None
        self.index = 0
        self.playing = True
        self.position = 0.0  # seconds of run time already released
        if self.until is not None:
            # Open at that moment, paused, instead of playing up to it.
            self.position = min(max(0.0, self.until - self.start_ts), self.duration)
            self.playing = False
        self._wall = clock()
        self._docs_sent = False

    @property
    def duration(self) -> float:
        return max(0.0, self.end_ts - self.start_ts)

    def set_speed(self, speed: float) -> None:
        self._advance()
        self.speed = max(0.0, float(speed))

    def set_playing(self, playing: bool) -> None:
        self._advance()
        self.playing = bool(playing)
        if self.playing and self.until is not None and self.position >= self.until - self.start_ts:
            # Play after a stop at --until continues the replay.
            self.until = None

    def restart(self) -> None:
        self.index = 0
        self.position = 0.0
        self._wall = self.clock()
        self._docs_sent = False
        self.playing = True
        self.until = None  # Restart plays the whole recording, whether or not --until was reached

    def _advance(self) -> None:
        now = self.clock()
        if self.playing:
            if self.speed == 0:
                self.position = self.duration
            else:
                self.position += (now - self._wall) * self.speed
        self._wall = now
        if self.until is not None:
            self.position = min(self.position, self.until - self.start_ts)

    def current_ts(self) -> float:
        return self.start_ts + min(self.position, self.duration)

    def poll(self) -> ReadBatch:
        batch = ReadBatch()
        if not self._docs_sent:
            self._docs_sent = True
            batch.new_run = True
            batch.records.extend(self._docs_for_replay())
        self._advance()
        limit = self.start_ts + self.position
        while self.index < len(self.records) and self.records[self.index].ts <= limit:
            batch.records.append(self.records[self.index])
            self.index += 1
        if self.until is not None and self.position >= self.until - self.start_ts:
            self.playing = False
        # Records are released by the clock: nothing more is due until the next poll.
        batch.more = False
        return batch

    def _docs_for_replay(self) -> list[RawRecord]:
        """Documents describe the end state. Replay only what is safe up front.

        The thread journal, model settings and task are static facts about the
        run; the status fields of config.json and the checkpoint would reveal
        the outcome early, so they are masked until the end of the replay.
        """

        out: list[RawRecord] = []
        for record in self.docs:
            data = record.data
            if record.name == "config" and isinstance(data, dict):
                data = {**data, "status": "running"}
            elif record.name in {"checkpoint", "final_report", "handoff", "health", "metrics"}:
                continue
            out.append(RawRecord(self.start_ts - 1, SOURCE_RANK["doc"], record.offset, "doc", data, record.name))
        return out

    def final_docs(self) -> list[RawRecord]:
        return [RawRecord(self.end_ts, SOURCE_RANK["doc"], r.offset, "doc", r.data, r.name) for r in self.docs]

    def read_wake(self, offset: int) -> dict[str, Any] | None:
        return self.wake_reader.read_wake(offset)

    def finished(self) -> bool:
        return self.index >= len(self.records)
