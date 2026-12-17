"""Normalize every run source into the UI event format, version 1.

One UI event (spec section 7)::

    {"v": 1, "cursor": "...", "run": "...", "ts": 1793452536.6, "gen": 0, "seq": 302,
     "kind": "item.finished", "role": "coder",
     "actor": {"thread": "...", "parent": null, "engine": "codex", "model": "...", "effort": "high",
               "subagent": false},
     "summary": "...", "severity": "info", "refs": {...}, "data": {...}}

Sources and what they contribute:

* ``activity.jsonl`` (Bello with the activity log): item content, thread
  identity and roles, usage, reviews, approvals, deliveries, subagent spawns
  and results, distiller and queue numbers. When present it is the authority
  for item content.
* ``events.jsonl``: threads, turns, controller events, approvals, errors,
  compaction receipts. For runs without an activity log it is also the item
  spine; content then comes from joins:
  ``runtime_trace.jsonl`` (coder commands and file changes, by event
  sequence), approval requests (command text, by item id), the Claude
  transcript ``engines/claude/threads.json`` (message text, by item id) and
  ``engines/commands/sessions.json`` (exit code, duration, by item id).
  Items that none of these explain are reported as ``item.unrecorded``.
* ``supervisor_wakes.jsonl`` and ``log.jsonl``: review decisions, cheap triage,
  adversary reports, the applied patch.
* Documents: ``config.json`` (status, roles, models), ``run_checkpoint.json``
  (phase, active review), the runtime thread journal, ``HEALTH.json``.
* ``narration.jsonl``: the describer's plain titles, summaries and names
  (see :mod:`supervisor.ui.narration`), re-checked before they go on.

Nothing is invented: a value no source recorded is simply absent.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from .narration import parse_record as parse_narration
from .sources import RawRecord, parse_ts

UI_EVENT_VERSION = 1
READY_MARKER = "BELLO_READY_FOR_REVIEW"
TERMINAL_STATUSES = {"complete", "escalated", "stuck", "provider_failure", "exited"}
_DELEGATION_TOOLS = {"spawn_agent", "send_message", "wait_agent", "close_agent"}


def _short(text: Any, limit: int = 200) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _clip_keep(text: Any, limit: int = 400) -> str | None:
    """Clip without collapsing whitespace: command lines keep their newlines."""
    if not isinstance(text, str) or not text.strip():
        return None
    value = text.strip()
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _engine_of(model: str | None) -> str | None:
    if isinstance(model, str) and "/" not in model and model.startswith(("gpt-", "o3", "o4", "codex-")):
        return "codex"
    if not isinstance(model, str) or "/" not in model:
        return None
    provider = model.split("/", 1)[0]
    if provider.startswith("openai-codex") or provider == "codex":
        return "codex"
    if provider.startswith("claude-code"):
        return "claude-code"
    if provider.startswith("acp-"):
        return "acp"
    return "pi"


class Normalizer:
    """Stateful: keeps the joins between sources for one run."""

    def __init__(self, run_id: str = ""):
        self.run_id = run_id
        self.generation = 0
        self.activity = False          # an activity log is present for this run
        self.activity_first_seq = 0    # events after this sequence are covered by activity
        self.threads: dict[str, dict[str, Any]] = {}
        self.roles: dict[str, str] = {}  # thread -> controller role (coder, runtime, completion_review, ...)
        self.coder_threads: set[str] = set()
        self.config: dict[str, Any] = {}
        self.seq_items: dict[int, dict[str, Any]] = {}   # events item/completed by sequence (old runs)
        self.item_threads: dict[str, str] = {}           # item id -> thread (from events)
        self.claude_text: dict[str, str] = {}            # Claude transcript: item id -> message text
        self.sessions: dict[str, dict[str, Any]] = {}    # call id -> command session
        self.pending_unknown: dict[str, dict[str, Any]] = {}  # item id -> unknown completed item (old runs)
        self.approval_commands: dict[str, str] = {}      # item id -> command text from approval requests
        self.seen_items: set[tuple[str, str]] = set()
        self.wake_offsets: dict[tuple[str, int], int] = {}
        self.counter = 0

    # --- envelope ----------------------------------------------------------------
    def _role_of(self, thread: str | None) -> str:
        if not thread:
            return "system"
        role = self.roles.get(thread)
        if role in {"coder", "revision_coder"}:
            return "coder"
        if role in {"runtime", "triage", "adversary"}:
            return role
        if role in {"completion_review", "completion"}:
            return "completion"
        if role in {"adv_report_controller", "adv_report"}:
            return "adversary"
        info = self.threads.get(thread) or {}
        parent = info.get("parent")
        if parent:
            return "subagent"
        if thread in self.coder_threads or (self.config.get("coder_thread_id") == thread):
            return "coder"
        bello_role = info.get("bello_role")
        if bello_role == "coder":
            return "coder"
        return "unknown"

    def actor(self, thread: str | None) -> dict[str, Any] | None:
        if not thread:
            return None
        info = self.threads.get(thread) or {}
        return {
            "thread": thread,
            "parent": info.get("parent"),
            "engine": info.get("engine") or _engine_of(info.get("model")),
            "model": info.get("model"),
            "effort": info.get("effort"),
            "subagent": bool(info.get("parent")),
        }

    def event(self, raw: RawRecord, kind: str, *, thread: str | None = None, seq: int | None = None,
              summary: str = "", severity: str = "info", data: dict[str, Any] | None = None,
              refs: dict[str, Any] | None = None, role: str | None = None, ts: float | None = None) -> dict[str, Any]:
        self.counter += 1
        return {
            "v": UI_EVENT_VERSION,
            "cursor": f"{raw.source}:{raw.offset}:{self.counter}",
            "run": self.run_id,
            "ts": round(ts if ts is not None else raw.ts, 3),
            "gen": self.generation,
            "seq": seq,
            "kind": kind,
            "role": role or self._role_of(thread),
            "actor": self.actor(thread),
            "summary": _short(summary or kind),
            "severity": severity,
            "refs": refs or {},
            "data": data or {},
        }

    # --- entry point -----------------------------------------------------------------
    def feed(self, raw: RawRecord) -> list[dict[str, Any]]:
        data = raw.data
        try:
            if raw.source == "doc":
                return self._doc(raw, raw.name, data)
            if not isinstance(data, dict):
                return []
            if raw.source == "activity":
                return self._activity(raw, data)
            if raw.source == "events":
                return self._events(raw, data)
            if raw.source == "trace":
                return self._trace(raw, data)
            if raw.source == "log":
                return self._log(raw, data)
            if raw.source == "wakes":
                return self._wake(raw, data)
            if raw.source == "narration":
                return self._narration(raw, data)
        except Exception as exc:  # pragma: no cover - a malformed record must never stop the map
            return [self.event(raw, "raw.error", summary=f"could not read a {raw.source} record: {type(exc).__name__}",
                               severity="debug")]
        return []

    def _narration(self, raw: RawRecord, data: dict[str, Any]) -> list[dict[str, Any]]:
        """The describer's texts. Checked again here: only clean, bounded plain text goes on."""

        record = parse_narration(data)
        if record is None:
            return []
        kind = "narration.describe" if record["kind"] == "describe" else "narration.status"
        summary = (f"{len(record['steps'])} descriptions" if record["kind"] == "describe"
                   else f"describer {record['state']}")
        return [self.event(raw, kind, summary=summary, role="system", severity="debug", data=record)]

    def feed_all(self, records: Iterable[RawRecord]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for record in records:
            out.extend(self.feed(record))
        return out

    # --- documents ---------------------------------------------------------------------
    def _doc(self, raw: RawRecord, name: str, value: Any) -> list[dict[str, Any]]:
        if name == "config" and isinstance(value, dict):
            self.config = value
            coder = value.get("coder_thread_id")
            if isinstance(coder, str):
                self.coder_threads.add(coder)
                self.roles.setdefault(coder, "coder")
            if isinstance(value.get("generation"), int):
                self.generation = value["generation"]
            return [self.event(raw, "run.config", summary=f"status {value.get('status')}", data=_config_view(value), role="system")]
        if name == "checkpoint" and isinstance(value, dict):
            active = value.get("active_review") if isinstance(value.get("active_review"), dict) else {}
            return [self.event(raw, "run.phase", summary=f"phase {value.get('phase')}", role="system", data={
                "phase": value.get("phase"), "state": value.get("state"), "status": value.get("status"),
                "detail": _short(value.get("detail"), 300), "generation": value.get("generation"),
                "active_review": {"completion_review": active.get("completion_review"), "summary": _short(active.get("summary"), 300)},
                "updated_at": parse_ts(value.get("updated_at")),
            })]
        if name == "journal" and isinstance(value, dict):
            out = []
            for thread, info in value.items():
                known = self.threads.setdefault(thread, {})
                for key, source_key in (("engine", "engine"), ("model", "model"), ("effort", "effort"),
                                        ("parent", "parent"), ("bello_role", "role")):
                    if info.get(source_key) and not known.get(key):
                        known[key] = info[source_key]
                if info.get("ephemeral"):
                    known["ephemeral"] = True
            return [self.event(raw, "run.journal", summary=f"{len(value)} threads in the runtime journal", role="system",
                               severity="debug", data={"threads": len(value)})]
        if name == "claude_threads" and isinstance(value, dict):
            return self._claude_threads(raw, value)
        if name == "sessions" and isinstance(value, dict):
            for session in value.get("sessions") or []:
                if isinstance(session, dict) and isinstance(session.get("callId"), str):
                    self.sessions[session["callId"]] = {
                        "status": session.get("status"), "exit": session.get("exitCode"),
                        "duration_ms": int(session["duration"] * 1000) if isinstance(session.get("duration"), (int, float)) else None,
                        "timed_out": session.get("timedOut"), "output_tail": _tail(session.get("outputTail")),
                        "output_chars": session.get("outputChars"), "started": session.get("startedAt"),
                        "finished": session.get("finishedAt"), "thread": session.get("threadId"),
                    }
            return []
        if name == "health" and isinstance(value, dict):
            return [self.event(raw, "run.health", role="system", severity="debug", summary="health counters", data=value)]
        if name == "metrics" and isinstance(value, dict):
            return [self.event(raw, "run.metrics", role="system", severity="debug", summary="runtime metrics", data={
                key: value.get(key) for key in ("runtime_events_total", "runtime_wakes_total", "runtime_skipped_noop_total",
                                                "supervisor_decision_counts", "runtime_trigger_reason_counts")})]
        if name in {"final_report", "handoff"} and isinstance(value, str):
            return [self.event(raw, f"run.{name}", role="system", severity="debug", summary=name.replace("_", " "),
                               data={"chars": len(value)})]
        return []

    def _claude_threads(self, raw: RawRecord, value: dict[str, Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        threads = value.get("threads") if isinstance(value.get("threads"), dict) else {}
        for thread_id, info in threads.items():
            if not isinstance(info, dict):
                continue
            known = self.threads.setdefault(thread_id, {})
            model = info.get("model")
            if isinstance(model, str) and not known.get("model"):
                known["model"] = f"claude-code/{model}" if "/" not in model else model
            known.setdefault("engine", "claude-code")
            if info.get("effort") and not known.get("effort"):
                known["effort"] = info["effort"]
            if info.get("parentThreadId") and not known.get("parent"):
                known["parent"] = info["parentThreadId"]
            for turn in info.get("turns") or []:
                if not isinstance(turn, dict):
                    continue
                for item in turn.get("items") or []:
                    if isinstance(item, dict) and item.get("type") == "agentMessage" and isinstance(item.get("id"), str):
                        self.claude_text[item["id"]] = str(item.get("text") or "")
                        pending = self.pending_unknown.pop(item["id"], None)
                        if pending is not None:
                            out.append(self._message_from_transcript(raw, pending, self.claude_text[item["id"]]))
        return out

    # --- activity.jsonl -----------------------------------------------------------------
    def _activity(self, raw: RawRecord, record: dict[str, Any]) -> list[dict[str, Any]]:
        kind = record.get("kind")
        thread = record.get("thread")
        seq = record.get("seq")
        if kind == "run.meta":
            self.activity = True
            self.activity_first_seq = int(record.get("first_seq") or 0)
            if record.get("run_id"):
                self.run_id = str(record["run_id"])
            if isinstance(record.get("generation"), int):
                self.generation = record["generation"]
            return [self.event(raw, "run.meta", role="system", summary=f"Bello {record.get('bello_version') or ''} ({record.get('mode')})",
                               data={key: record.get(key) for key in ("run_id", "bello_version", "schema", "mode",
                                                                      "generation", "first_seq", "pid", "platform")})]
        if not self.activity:
            # Activity lines without a header belong to a log we did not see start.
            self.activity = True
        if kind == "thread":
            info = self.threads.setdefault(thread, {})
            for key in ("parent", "model", "effort", "engine", "nickname"):
                if record.get(key):
                    info[key] = record[key]
            if record.get("role"):
                info["bello_role"] = record["role"]
            for key in ("async_tools", "nnfc", "nnfc_threshold", "distiller", "ephemeral"):
                if key in record:
                    info[key] = record[key]
            if record.get("role") == "coder" and not record.get("parent"):
                self.coder_threads.add(thread)
            return [self.event(raw, "thread.started", thread=thread, seq=seq, summary=f"thread started ({record.get('model')})",
                               data={"parent": record.get("parent"), "model": record.get("model"), "effort": record.get("effort"),
                                     "engine": record.get("engine"), "bello_role": record.get("role"),
                                     "async_tools": record.get("async_tools"), "nnfc": record.get("nnfc"),
                                     "nnfc_threshold": record.get("nnfc_threshold")})]
        if kind == "bind":
            role = record.get("role")
            if thread and role:
                self.roles[thread] = role
                if role in {"coder", "revision_coder"}:
                    self.coder_threads.add(thread)
                if record.get("model"):
                    self.threads.setdefault(thread, {})["model"] = record["model"]
            return [self.event(raw, "thread.bound", thread=thread, summary=f"{role} thread",
                               data={"bound_role": role, "generation": record.get("generation"),
                                     "model": record.get("model"), "effort": record.get("effort")})]
        if kind == "item":
            item = record.get("item")
            if thread and item:
                self.seen_items.add((thread, item))
            phase = record.get("phase")
            data = {key: value for key, value in record.items() if key not in {"v", "ts", "kind", "seq", "thread", "turn", "phase"}}
            data["turn"] = record.get("turn")
            data["src"] = "activity"
            return [self.event(raw, "item.started" if phase == "started" else "item.finished", thread=thread, seq=seq,
                               summary=_item_summary(data), data=data, refs={"item": item})]
        if kind == "turn":
            return [self.event(raw, "turn.started" if record.get("phase") == "started" else "turn.finished",
                               thread=thread, seq=seq, summary=f"turn {record.get('phase')}",
                               data={"turn": record.get("turn"), "status": record.get("status"), "usage": record.get("usage"),
                                     "error": record.get("error"),
                                     **({"usage_unknown": True} if record.get("usage_unknown") else {})})]
        if kind == "thread.end":
            return [self.event(raw, "thread.closed", thread=thread, seq=seq, summary="thread closed", data={"how": record.get("how")})]
        if kind == "thread.status":
            return [self.event(raw, "thread.status", thread=thread, seq=seq, severity="debug", summary=f"status {record.get('status')}",
                               data={"status": record.get("status")})]
        if kind == "usage":
            return [self.event(raw, "usage.thread", thread=thread, seq=seq, severity="debug", summary="token usage",
                               data={key: record.get(key) for key in ("total", "last", "window", "context")})]
        if kind == "limits":
            return [self.event(raw, "usage.rate_limits", role="system", severity="debug", summary="rate limits",
                               data={key: record.get(key) for key in ("primary", "secondary", "plan")})]
        if kind == "plan":
            return [self.event(raw, "item.plan", thread=thread, seq=seq, summary="plan updated",
                               data={"turn": record.get("turn"), "steps": record.get("steps") or [],
                                     "explanation": record.get("explanation"), "src": "activity"})]
        if kind == "billing":
            # The thread now runs on its API fallback: later records belong to that engine and model.
            info = self.threads.setdefault(thread, {})
            if record.get("to_model"):
                info["model"] = record["to_model"]
            if record.get("to_engine"):
                info["engine"] = record["to_engine"]
            return [self.event(raw, "engine.billing_switch", thread=thread, seq=seq, severity="warn",
                               summary=f"billing switch to the API fallback {record.get('to_model') or ''}".strip(),
                               data={key: record.get(key) for key in ("turn", "from_engine", "from_model", "from_route",
                                                                      "to_engine", "to_model", "to_route", "switch_reason")})]
        if kind == "compaction":
            failed = record.get("status") not in {"completed", None}
            return [self.event(raw, "context.compaction_failed" if failed else "context.compacted", thread=thread, seq=seq,
                               summary="context compaction" + (" failed" if failed else ""),
                               data={key: value for key, value in record.items() if key not in {"v", "ts", "kind", "thread", "seq", "turn"}})]
        if kind == "review":
            return [self._review_event(raw, record, src="activity")]
        if kind == "approval":
            phase = record.get("phase")
            return [self.event(raw, "approval.requested" if phase == "requested" else "approval.resolved", thread=thread,
                               seq=record.get("seq"), summary=f"approval {phase}", refs={"item": record.get("item")},
                               data={key: record.get(key) for key in ("request", "item", "turn", "method", "command",
                                                                      "decision", "denied", "reason", "by", "latency_ms")})]
        if kind == "mark":
            what = record.get("what")
            return [self.event(raw, f"mark.{what}", thread=thread, seq=seq, summary=str(what), role="coder" if what in {"ready", "deliver"} else "system",
                               data={key: value for key, value in record.items() if key not in {"v", "ts", "kind", "what"}})]
        if kind in {"spawn", "child.message", "child.result", "child.close"}:
            parent = record.get("parent")
            child = record.get("child")
            if kind == "spawn" and child:
                info = self.threads.setdefault(child, {})
                info.setdefault("parent", parent)
                if record.get("model"):
                    info.setdefault("model", record["model"])
                if record.get("effort"):
                    info.setdefault("effort", record["effort"])
            mapped = {"spawn": "subagent.spawned", "child.message": "subagent.message_in",
                      "child.result": "subagent.result", "child.close": "subagent.closed"}[kind]
            return [self.event(raw, mapped, thread=parent, summary=mapped.replace("_", " ").replace(".", " "),
                               data={key: value for key, value in record.items() if key not in {"v", "ts", "kind"}},
                               refs={"child": child})]
        if kind == "distill":
            return [self.event(raw, "coder.distill", thread=thread, summary="log distiller", refs={"item": record.get("item")},
                               data={key: record.get(key) for key in ("engine", "item", "command_item", "turn", "outcome",
                                                                      "in_bytes", "out_bytes")})]
        if kind == "batch":
            calls = [call for call in record.get("calls") or [] if isinstance(call, dict)]
            return [self.event(raw, "coder.batch", thread=thread, summary=f"{record.get('count')} tool calls side by side",
                               data={"turn": record.get("turn"), "count": record.get("count"), "parallel": record.get("parallel"),
                                     "queued": record.get("queued"), "t0": record.get("t0"), "t1": record.get("t1"),
                                     "calls": calls})]
        if kind == "wait":
            return [self.event(raw, "subagent.wait", thread=thread, severity="debug", summary=f"wait for subagents {record.get('phase')}",
                               data={"phase": record.get("phase"), "turn": record.get("turn"), "item": record.get("item")})]
        if kind == "context":
            return [self.event(raw, "usage.context", thread=thread, severity="debug", summary="context size",
                               data={key: record.get(key) for key in ("engine", "turn", "prompt", "input", "cache_read",
                                                                      "cache_write")})]
        if kind == "compaction.start":
            return [self.event(raw, "context.compaction_started", thread=thread, summary="context compaction started",
                               data={key: value for key, value in record.items() if key not in {"v", "ts", "kind", "thread", "seq"}})]
        if kind == "job":
            return [self.event(raw, "coder.job", thread=thread, summary=f"job {record.get('state')}", refs={"item": record.get("item")},
                               data={key: record.get(key) for key in ("state", "item", "waited_ms", "turn")})]
        if kind == "error":
            return [self.event(raw, "health.error", thread=thread, seq=seq, severity="error", summary=record.get("message") or "provider error",
                               data={"message": record.get("message"), "will_retry": record.get("will_retry")})]
        if kind == "goal":
            return [self.event(raw, "goal.updated", thread=thread, seq=seq, summary="native Goal state changed", data={})]
        return [self.event(raw, "raw.activity", thread=thread, seq=seq, severity="debug", summary=f"activity {kind}",
                           data={"activity_kind": kind})]

    _REVIEW_KINDS = {
        ("triage", "started"): ("triage", "triage.started"),
        ("triage", "finished"): ("triage", "triage.decision"),
        ("runtime", "started"): ("runtime", "runtime.review.started"),
        ("runtime", "finished"): ("runtime", "runtime.review.finished"),
        ("completion", "started"): ("completion", "completion.review.started"),
        ("completion", "finished"): ("completion", "completion.review.finished"),
        ("adversary", "started"): ("adversary", "adversary.started"),
        ("adversary", "finished"): ("adversary", "adversary.report"),
        ("adv_report", "started"): ("adversary", "adversary.normalizing"),
        ("adv_report", "finished"): ("adversary", "adversary.normalized"),
    }

    def _review_event(self, raw: RawRecord, record: dict[str, Any], *, src: str) -> dict[str, Any]:
        use_case = str(record.get("use_case"))
        phase = "started" if record.get("phase") == "started" else "finished"
        role, kind = self._REVIEW_KINDS.get((use_case, phase), ("system", f"review.{use_case}.{phase}"))
        data = {key: value for key, value in record.items() if key not in {"v", "ts", "kind"}}
        data["src"] = src
        return self.event(raw, kind, thread=record.get("thread"), role=role, seq=record.get("seq"),
                          summary=f"{use_case} {phase}" + (f": {record.get('decision')}" if record.get("decision") else ""),
                          data=data, refs={"wake": record.get("wake"), "item": record.get("item")})

    # --- events.jsonl -------------------------------------------------------------------
    def _events(self, raw: RawRecord, event: dict[str, Any]) -> list[dict[str, Any]]:
        source = event.get("source")
        event_type = str(event.get("event_type") or "")
        thread = event.get("thread_id")
        seq = event.get("sequence") if isinstance(event.get("sequence"), int) else None
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if isinstance(event.get("generation"), int):
            self.generation = event["generation"]
        covered = self.activity and seq is not None and seq > self.activity_first_seq
        if source == "app_server":
            if event_type == "thread/started":
                info = self.threads.setdefault(thread, {}) if thread else {}
                if payload.get("parent_thread_id"):
                    info["parent"] = payload["parent_thread_id"]
                if covered:
                    return []
                return [self.event(raw, "thread.started", thread=thread, seq=seq, summary="thread started",
                                   data={"parent": info.get("parent"), "model": info.get("model"), "effort": info.get("effort"),
                                         "engine": info.get("engine"), "bello_role": info.get("bello_role"), "src": "events"})]
            if event_type in {"thread/closed", "thread/archived"}:
                if covered:
                    return []
                return [self.event(raw, "thread.closed", thread=thread, seq=seq, summary="thread closed", data={"how": event_type.split("/")[1]})]
            if event_type in {"turn/started", "turn/completed"}:
                if covered:
                    return []
                return [self.event(raw, "turn.started" if event_type == "turn/started" else "turn.finished", thread=thread, seq=seq,
                                   summary=event_type, data={"turn": event.get("turn_id"), "src": "events"})]
            if event_type in {"item/started", "item/completed"}:
                if thread and event.get("item_id"):
                    self.item_threads[event["item_id"]] = thread
                if covered:
                    return []
                return self._old_item(raw, event, payload)
            if event_type in {"thread/contextCompacted", "thread/contextCompactionFailed", "thread/contextCompaction"}:
                if covered:
                    return []
                failed = event_type == "thread/contextCompactionFailed" or payload.get("status") in {"failed", "interrupted"}
                return [self.event(raw, "context.compaction_failed" if failed else "context.compacted", thread=thread, seq=seq,
                                   summary="context compaction" + (" failed" if failed else ""),
                                   data={"engine": "pi" if event_type == "thread/contextCompaction" else "claude-code",
                                         "status": "failed" if failed else "completed",
                                         "before": payload.get("previous_tokens"), "after": payload.get("fresh_tokens"),
                                         "projected": payload.get("projected_tokens"),
                                         "threshold": payload.get("effective_threshold_tokens") or payload.get("configured_threshold_tokens"),
                                         "summarized_rounds": payload.get("summarized_rounds"),
                                         "retained_rounds": payload.get("retained_rounds"),
                                         "trigger": payload.get("trigger"), "stage": payload.get("stage"),
                                         "category": payload.get("category"), "src": "events"})]
            if event_type == "error":
                if covered:
                    return []
                error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
                return [self.event(raw, "health.error", thread=thread, seq=seq, severity="error",
                                   summary=event.get("reason") or error.get("message") or "provider error",
                                   data={"message": _short(event.get("reason") or error.get("message"), 300),
                                         "will_retry": payload.get("willRetry")})]
            if event_type in {"warning", "configWarning", "deprecationNotice"}:
                return [self.event(raw, "health.warning", thread=thread, seq=seq, severity="debug", summary=event_type, data={})]
            if event_type in _RECOVERY_EVENTS:
                # Bello's own records under the app_server source (coder_lifecycle.py): the engine connection
                # was lost, the coder's turn was replayed, a stalled Codex turn was probed or recovered.
                return [self.event(raw, _RECOVERY_EVENTS[event_type], thread=thread, seq=seq, severity="warn",
                                   summary=f"{event_type}: {_short(event.get('reason'), 120)}" if event.get("reason") else event_type,
                                   role="coder" if thread else "system", data={"reason": _short(event.get("reason"), 300)})]
            # Codex-only stream bookkeeping carries no payload in events.jsonl.
            return []
        if source == "approval":
            item_id = event.get("item_id")
            command = event.get("reason")
            if isinstance(item_id, str) and isinstance(command, str):
                self.approval_commands[item_id] = command
            if covered:
                return []
            return [self.event(raw, "approval.requested", thread=thread, seq=seq, summary=f"approval requested: {command}",
                               refs={"item": item_id},
                               data={"item": item_id, "turn": event.get("turn_id"), "method": event_type,
                                     "command": _clip_keep(command, 400), "src": "events"})]
        if source in {"supervisor", "user"}:
            return [self._controller_event(raw, event, event_type, seq)]
        return []

    def _controller_event(self, raw: RawRecord, event: dict[str, Any], event_type: str, seq: int | None) -> dict[str, Any]:
        decision = event.get("decision")
        reason = event.get("reason")
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        role = "system"
        if event_type.startswith("completion/"):
            role = "completion"
        elif event_type.startswith("adversary/"):
            role = "adversary"
        elif event_type.startswith(("runtime/", "controller/")):
            role = "runtime" if event_type.startswith("runtime/") else "system"
        elif event_type.startswith(("coder/", "goal/", "subagent/")):
            role = "coder"
        severity = "warn" if event_type.startswith(("provider/", "integrity/")) or "denied" in event_type else "info"
        summary = f"{event_type}: {reason}" if reason else event_type
        return self.event(raw, "controller." + _kind_part(event_type), thread=event.get("thread_id"), seq=seq, role=role,
                          severity=severity, summary=summary,
                          data={"event_type": event_type, "decision": decision if not isinstance(decision, dict) else None,
                                "decision_detail": decision if isinstance(decision, dict) else None,
                                "reason": _short(reason, 2000) if reason else None, "payload": payload})

    def _old_item(self, raw: RawRecord, event: dict[str, Any], payload: dict[str, Any]) -> list[dict[str, Any]]:
        """Items of a run without an activity log: only id, thread and turn are recorded."""

        thread = event.get("thread_id")
        item_id = event.get("item_id")
        seq = event.get("sequence")
        finished = event.get("event_type") == "item/completed"
        if payload.get("tool") is not None:
            # Native collaboration tool calls keep a bounded payload.
            data = {"type": "collabAgentToolCall", "tool": payload.get("tool"), "receivers": payload.get("receiver_thread_ids"),
                    "model": payload.get("model"), "effort": payload.get("reasoning_effort"), "prompt": payload.get("prompt"),
                    "status": payload.get("status"), "item": item_id, "turn": event.get("turn_id"), "src": "events"}
            return [self.event(raw, "item.finished" if finished else "item.started", thread=thread, seq=seq,
                               summary="subagent tool call", data=data, refs={"item": item_id})]
        if not finished:
            return []
        record = {"thread": thread, "item": item_id, "turn": event.get("turn_id"), "seq": seq, "ts": raw.ts}
        if isinstance(seq, int):
            self.seq_items[seq] = record
            if len(self.seq_items) > 50000:
                self.seq_items.pop(next(iter(self.seq_items)))
        if isinstance(item_id, str) and item_id in self.claude_text:
            return [self._message_from_transcript(raw, record, self.claude_text[item_id])]
        if isinstance(item_id, str) and item_id in self.sessions and item_id in self.approval_commands:
            return [self._command_from_session(raw, record)]
        if isinstance(item_id, str):
            self.pending_unknown[item_id] = record
            if len(self.pending_unknown) > 20000:
                self.pending_unknown.pop(next(iter(self.pending_unknown)))
        return [self.event(raw, "item.unrecorded", thread=thread, seq=seq, severity="debug",
                           summary="step not recorded by this Bello version", refs={"item": item_id},
                           data={"item": item_id, "turn": event.get("turn_id")})]

    def _message_from_transcript(self, raw: RawRecord, record: dict[str, Any], text: str) -> dict[str, Any]:
        data = {"type": "agentMessage", "phase": "completed", "item": record.get("item"), "turn": record.get("turn"),
                "text": text[:600], "text_chars": len(text), "src": "claude-transcript"}
        return self.event(raw, "item.finished", thread=record.get("thread"), seq=record.get("seq"), ts=record.get("ts"),
                          summary=_item_summary(data), data=data, refs={"item": record.get("item"), "upgrade": True})

    def _command_from_session(self, raw: RawRecord, record: dict[str, Any]) -> dict[str, Any]:
        session = self.sessions.get(record.get("item") or "", {})
        command = self.approval_commands.get(record.get("item") or "")
        status = session.get("status")
        data = {"type": "commandExecution", "phase": "completed", "item": record.get("item"), "turn": record.get("turn"),
                "command": command, "exit": session.get("exit"), "duration_ms": session.get("duration_ms"),
                "status": "completed" if status == "completed" and session.get("exit") == 0 else status,
                "timed_out": session.get("timed_out"), "output_tail": session.get("output_tail"),
                "output_chars": session.get("output_chars"), "src": "sessions"}
        return self.event(raw, "item.finished", thread=record.get("thread"), seq=record.get("seq"), ts=record.get("ts"),
                          summary=_item_summary(data), data=data, refs={"item": record.get("item")})

    # --- runtime_trace.jsonl ---------------------------------------------------------------
    def _trace(self, raw: RawRecord, row: dict[str, Any]) -> list[dict[str, Any]]:
        seq = row.get("event_sequence")
        joined = self.seq_items.get(seq) if isinstance(seq, int) else None
        covered = self.activity and isinstance(seq, int) and seq > self.activity_first_seq
        trace = {key: row.get(key) for key in ("action_kind", "exit_code", "status", "timed_out", "changed_files_count",
                                                 "changed_lines", "diff_additions", "diff_deletions", "validation_id",
                                                 "validation_type", "trusted_validation_outcome", "should_wake_runtime_supervisor",
                                                 "trigger_reasons", "skipped_noop", "restart_reason")}
        if covered or row.get("action_kind") is None:
            # The activity log already has the item; keep only the runtime's view of it.
            return [self.event(raw, "runtime.trigger", seq=seq, role="runtime", severity="debug",
                               summary="runtime trigger check", data={**trace, "event_type": row.get("event_type")},
                               refs={"item": joined.get("item") if joined else None})]
        thread = joined.get("thread") if joined else self.config.get("coder_thread_id")
        item_id = joined.get("item") if joined else None
        if thread and self.roles.get(thread) is None:
            # Bello writes trace rows only for the root coder's actions, so this
            # thread is a coder (older runs keep no thread journal).
            self.roles[thread] = "coder"
            self.coder_threads.add(thread)
        if item_id:
            self.pending_unknown.pop(item_id, None)
        kind = row.get("action_kind")
        changed = row.get("changed_files") or []
        data = {
            "type": kind, "phase": "completed", "item": item_id, "turn": joined.get("turn") if joined else None,
            "command": row.get("command"), "cwd": row.get("cwd"), "exit": row.get("exit_code"), "status": row.get("status"),
            "timed_out": row.get("timed_out"), "trace": trace, "src": "trace",
        }
        if kind == "fileChange":
            # The trace lists the workspace diff so far, not the files of this one change.
            data["workspace_changed"] = changed[:20]
            data["workspace_changed_total"] = row.get("changed_files_count")
        return [self.event(raw, "item.finished", thread=thread, seq=seq, ts=joined.get("ts") if joined else None,
                           summary=_item_summary(data), data=data, refs={"item": item_id, "upgrade": True})]

    # --- log.jsonl -------------------------------------------------------------------------
    def _log(self, raw: RawRecord, row: dict[str, Any]) -> list[dict[str, Any]]:
        kind = row.get("type")
        if kind == "cheap_runtime_review":
            record = {"use_case": "triage", "phase": "finished", "wake": row.get("wake_sequence"),
                      "model": row.get("model"), "triggers": row.get("trigger_reasons"), "summary": row.get("current_summary"),
                      "decision": row.get("decision"), "reason_code": row.get("reason_code"),
                      "fallback": row.get("full_supervisor_fallback"), "status": "decision" if row.get("decision") else "error",
                      "latency_ms": int(row["latency_seconds"] * 1000) if isinstance(row.get("latency_seconds"), (int, float)) else None,
                      "error": row.get("outcome") if not row.get("decision") else None}
            return [self._review_event(raw, record, src="log")]
        if kind == "adversary_report":
            record = {"use_case": "adversary", "phase": "finished", "wake": row.get("completion_wake_sequence"),
                      "thread": row.get("thread_id"), "findings": row.get("candidate_finding"),
                      "report_chars": row.get("report_chars"), "run": row.get("adversary_run_count"),
                      "max_runs": row.get("max_adversary_runs"), "status": "decision"}
            return [self._review_event(raw, record, src="log")]
        if kind == "adv_report_controller_decision":
            record = {"use_case": "adv_report", "phase": "finished", "wake": row.get("completion_wake_sequence"),
                      "forward": row.get("forward_to_coder"), "reason": row.get("reason"), "message": row.get("report_to_coder"),
                      "status": "decision"}
            return [self._review_event(raw, record, src="log")]
        if kind == "completion_review_anchor":
            return [self.event(raw, "completion.anchor", role="completion", summary="completion review anchor",
                               refs={"wake": row.get("wake_sequence")},
                               data={"decision": row.get("decision"), "wake": row.get("wake_sequence"),
                                     "changed_files": (row.get("changed_files") or [])[:40],
                                     "validations": len(row.get("validation_ids") or []),
                                     "packet_mode": row.get("packet_mode"), "reason": _short(row.get("reason"), 600)})]
        if kind == "coder_snapshot_patch_applied":
            return [self.event(raw, "run.patch_applied", role="system", summary="patch applied to the workspace",
                               data={"applied": row.get("applied"), "paths": (row.get("changed_paths") or [])[:40],
                                     "paths_total": len(row.get("changed_paths") or []), "patch_bytes": row.get("patch_bytes"),
                                     "ignored": len(row.get("ignored_paths") or [])})]
        if kind == "coder_workspace_snapshot_created":
            return [self.event(raw, "run.snapshot", role="system", severity="debug", summary="coder workspace snapshot",
                               data={"snapshot_root": row.get("snapshot_root")})]
        if kind == "adversary_limit_reached":
            return [self.event(raw, "adversary.limit", role="adversary", summary="adversary run limit reached",
                               data={"run": row.get("adversary_run_count"), "max_runs": row.get("max_adversary_runs")})]
        if kind in {"cleanup_error", "supervisor_cleanup_error"}:
            # controller.py:2039-2057 (cleanup_error) and supervisor_agent.py:714-755 (a reviewer thread's archive).
            return [self.event(raw, "health.cleanup_error", role="system", severity="debug", summary="cleanup error",
                               data={"cleanup_kind": row.get("cleanup_kind") or ("reviewer_thread_archive" if kind == "supervisor_cleanup_error" else None),
                                     "error_type": row.get("error_type"),
                                     "error": _short(row.get("error") or row.get("archive_error"), 300),
                                     "thread": row.get("thread_id") if row.get("thread_id") != "unknown" else None})]
        if kind in _TRANSPORT_LOGS:
            if kind == "coder_transport_recovery_fallback_thread" and isinstance(row.get("new_thread_id"), str):
                # A new coder thread in the same generation; Bello writes no bind record for it.
                self.roles[row["new_thread_id"]] = "coder"
                self.coder_threads.add(row["new_thread_id"])
            errors = row.get("errors")
            return [self.event(raw, _TRANSPORT_LOGS[kind], role="system", severity="warn", summary=kind.replace("_", " "),
                               data={"attempt": row.get("attempt"), "phase": row.get("phase"),
                                     "error": _short(row.get("error") or row.get("message"), 300),
                                     "errors": len(errors) if isinstance(errors, list) else None,
                                     "thread": row.get("thread_id") or row.get("coder_thread_id"),
                                     "previous_thread": row.get("previous_thread_id"), "new_thread": row.get("new_thread_id")})]
        if kind == "provider_failure_recovery":
            # A reviewer's model call failed (completion review or runtime): its text is in "message".
            scope = row.get("scope")
            return [self.event(raw, "health.provider_recovery", severity="warn", summary=f"provider {row.get('kind')} ({scope})",
                               role={"completion_review": "completion", "runtime_monitor": "runtime"}.get(str(scope), "system"),
                               data={"failure": row.get("kind"), "scope": scope, "attempts": row.get("attempts_before"),
                                     "message": _short(row.get("message"), 300)})]
        if kind == "adversary_error":
            return [self.event(raw, "adversary.error", role="adversary", severity="error", summary="adversary error",
                               data={"error": _short(row.get("error"), 300), "run": row.get("adversary_run_count"),
                                     "max_runs": row.get("max_adversary_runs"), "wake": row.get("completion_wake_sequence")})]
        if kind == "coder_snapshot_patch_failed":
            # Applying the accepted patch to the project failed (a conflict): not a provider error.
            return [self.event(raw, "run.patch_failed", role="system", severity="error", summary="patch could not be applied",
                               data={"preserved": row.get("snapshot_root"), "error_type": row.get("error_type"),
                                     "error": _short(row.get("error"), 300)})]
        if kind == "stale_adversary_result_discarded":
            return [self.event(raw, "adversary.discarded", role="adversary", summary="adversary result discarded",
                               data={"reason": _short(row.get("reason"), 300), "packet_generation": row.get("packet_generation"),
                                     "current_generation": row.get("current_generation")})]
        if kind in {"completion_accept_gate_pass", "completion_accept_gate_rejection", "controller_idle_guard",
                    "coder_workspace_preserved", "fresh_generation_continuation_started", "adversary_limit_reached"}:
            return [self.event(raw, "log." + kind, role="system", summary=kind.replace("_", " "),
                               data={"reason": _short(row.get("reason") or row.get("detail") or "", 300),
                                     "workspace": _short(row.get("workspace"), 300) or None})]
        return [self.event(raw, "log.other", role="system", severity="debug", summary=str(kind), data={"log_type": kind})]

    # --- supervisor_wakes.jsonl ----------------------------------------------------------------
    def _wake(self, raw: RawRecord, wake: dict[str, Any]) -> list[dict[str, Any]]:
        use_case = str(wake.get("use_case") or "runtime_monitor")
        packet = wake.get("packet") if isinstance(wake.get("packet"), dict) else {}
        decision = wake.get("decision") if isinstance(wake.get("decision"), dict) else {}
        wake_seq = wake.get("wake_sequence")
        if isinstance(wake_seq, int):
            self.wake_offsets[(use_case, wake_seq)] = raw.offset
        base_case = use_case
        for suffix in ("_parse_retry", "_no_message_retry", "_minimal_retry", "_compact_retry", "_no_message_minimal_retry"):
            if base_case.endswith(suffix):
                base_case = base_case[: -len(suffix)]
        if base_case.startswith("completion_review"):
            base_case = "completion_review"
        retry = base_case != use_case
        if wake.get("status") == "error" or retry and wake.get("status") != "decision":
            return [self.event(raw, "health.review_retry", role="system", severity="warn",
                               summary=f"{use_case}: {wake.get('error') or wake.get('status')}",
                               refs={"wake": wake_seq, "file": f"supervisor_wakes.jsonl@{raw.offset}"},
                               data={"use_case": use_case, "error": _short(wake.get("error"), 300)})]
        approval = packet.get("approval_context") if isinstance(packet.get("approval_context"), dict) else None
        common = {"wake": wake_seq, "thread": wake.get("thread_id"), "decision": decision.get("decision"),
                  "reason": _short(decision.get("reason"), 2000), "status": wake.get("status"),
                  "summary": _short(packet.get("current_summary"), 300), "item": packet.get("triggering_item_id"),
                  "wake_offset": raw.offset}
        if base_case == "runtime_monitor" and approval is not None:
            return [self.event(raw, "approval.reviewed", thread=approval.get("thread_id"), role="runtime",
                               summary=f"runtime {decision.get('decision')}: {approval.get('command') or ''}",
                               refs={"wake": wake_seq, "item": approval.get("item_id"), "file": f"supervisor_wakes.jsonl@{raw.offset}"},
                               data={**common, "item": approval.get("item_id"), "command": _clip_keep(approval.get("command"), 400),
                                     "request": approval.get("server_request_id"), "src": "wakes"})]
        if base_case == "runtime_monitor":
            record = {"use_case": "runtime", "phase": "finished", **common,
                      "message": decision.get("message_to_coder") or decision.get("advisory_to_coder"),
                      "triggers": _triggers_from_summary(packet.get("current_summary"))}
            event = self._review_event(raw, record, src="wakes")
            event["refs"]["file"] = f"supervisor_wakes.jsonl@{raw.offset}"
            return [event]
        if base_case == "completion_review":
            record = {"use_case": "completion", "phase": "finished", **common,
                      "message": decision.get("message_to_coder"),
                      # The packet counts earlier attempts; this review is the next one.
                      "attempt": (packet["completion_attempt_count"] + 1) if isinstance(packet.get("completion_attempt_count"), int) else None,
                      "ready_seq": packet.get("last_readiness_marker_sequence"),
                      "ready_ts": (self.seq_items.get(packet.get("last_readiness_marker_sequence")) or {}).get("ts")
                      if isinstance(packet.get("last_readiness_marker_sequence"), int) else None,
                      "behavior_surface": _checklist(decision.get("behavior_surface")),
                      "files_reviewed": len(decision.get("files_reviewed") or []),
                      "uncovered": [_short(x, 200) for x in (decision.get("uncovered_behaviors") or [])[:10]],
                      "gaps": [_short(x, 200) for x in (decision.get("validation_gaps") or [])[:10]],
                      "issues": sum(len(decision.get(key) or []) for key in ("uncovered_behaviors", "validation_gaps", "claim_evidence_mismatches"))}
            event = self._review_event(raw, record, src="wakes")
            event["refs"]["file"] = f"supervisor_wakes.jsonl@{raw.offset}"
            return [event]
        if base_case == "adv_report_controller":
            record = {"use_case": "adv_report", "phase": "finished", "wake": wake_seq, "thread": wake.get("thread_id"),
                      "forward": decision.get("forward_to_coder"), "reason": _short(decision.get("reason"), 2000),
                      "message": decision.get("report_to_coder"), "status": wake.get("status"), "wake_offset": raw.offset}
            return [self._review_event(raw, record, src="wakes")]
        return [self.event(raw, "raw.wake", role="system", severity="debug", summary=f"review {use_case}",
                           refs={"wake": wake_seq}, data={"use_case": use_case})]


_RECOVERY_EVENTS = {"appServer/transportError": "transport.error", "transport/replayedCoderMessage": "transport.replayed",
                    "coder/progressStalled": "coder.stalled", "coder/completionRecovered": "coder.recovered"}
_TRANSPORT_LOGS = {"app_server_transport_recovery_started": "transport.recovering",
                   "app_server_transport_recovery_attempt_failed": "transport.attempt_failed",
                   "app_server_transport_recovered": "transport.recovered",
                   "app_server_transport_recovery_exhausted": "transport.exhausted",
                   "coder_thread_resume_failed": "transport.resume_failed",
                   "coder_transport_recovery_fallback_thread": "transport.fallback_thread"}


def _config_view(value: dict[str, Any]) -> dict[str, Any]:
    def model(*keys: str) -> str | None:
        for key in keys:
            if isinstance(value.get(key), str) and value[key]:
                return value[key]
        return None

    nnfc = value.get("no_need_for_context") if isinstance(value.get("no_need_for_context"), dict) else {}
    return {
        "status": value.get("status"),
        "task_path": value.get("task_path") or value.get("task"),
        "project_root": value.get("project_root"),
        "generation": value.get("generation"),
        "restart_count": value.get("restart_count"),
        "coder_thread_id": value.get("coder_thread_id"),
        "roles": {
            "coder": {"model": model("coder_model", "coder_mod"), "effort": value.get("coder_intelligence")},
            "runtime": {"model": model("runtime_model", "runtime_mod", "supervisor_model"), "effort": value.get("runtime_intelligence")},
            "completion": {"model": model("completion_model", "completion_mod"), "effort": value.get("completion_intelligence")},
            "adversary": {"model": model("adversary_model", "adversary_mod"), "effort": value.get("adversary_intelligence")},
            "revision": {"model": model("revision_coder_mod"), "effort": value.get("revision_coder_intelligence"),
                         "enabled": value.get("revision_coder_enabled")},
        },
        "runtime_enabled": value.get("runtime_enabled", True),
        "cheap_runtime": value.get("cheap_runtime"),
        "completion_review_enabled": value.get("completion_review_enabled", True),
        "adversary": value.get("adversary"),
        "max_adversary_runs": value.get("max_adversary_runs"),
        "adversary_run_count": value.get("adversary_run_count"),
        "completion_return_count": value.get("completion_return_count"),
        "goal": value.get("goal"),
        "nnfc": {"enabled": bool(nnfc.get("enabled")), "threshold": nnfc.get("threshold_tokens")},
        "async_tools": value.get("async_tools"),
        "log_distiller": (value.get("log_distiller") or {}).get("enabled") if isinstance(value.get("log_distiller"), dict) else None,
        "multi_agent": (value.get("multi_agent") or {}).get("enabled") if isinstance(value.get("multi_agent"), dict) else None,
    }


def _tail(text: Any, limit: int = 400) -> str | None:
    if not isinstance(text, str) or not text.strip():
        return None
    lines = [line for line in text.splitlines() if line.strip()]
    return "\n".join(lines[-8:])[-limit:]


_TRIGGER_RE = re.compile(r"^Runtime trigger \(([^)]*)\)")


def _triggers_from_summary(summary: Any) -> list[str]:
    if not isinstance(summary, str):
        return []
    match = _TRIGGER_RE.match(summary.strip())
    if not match:
        return []
    return [part.strip() for part in match.group(1).split(",") if part.strip()][:10]


def _checklist(items: Any) -> list[dict[str, Any]]:
    out = []
    if isinstance(items, list):
        for item in items[:20]:
            if isinstance(item, dict):
                out.append({"text": _short(item.get("category") or item.get("behavior"), 200), "status": item.get("status")})
    return out


def _item_summary(data: dict[str, Any]) -> str:
    kind = data.get("type")
    if kind == "commandExecution":
        return f"command {data.get('command') or ''} exit={data.get('exit')}"
    if kind == "fileChange":
        return f"file change: {len(data.get('changes') or [])} files"
    if kind == "agentMessage":
        return _short(data.get("text"), 120) or "message"
    return str(kind or "item")


def _kind_part(event_type: str) -> str:
    """An event type as dotted kind words that fit the schema: ``provider/http_429_retry`` → ``provider.http_retry``."""

    words = []
    for word in str(event_type).lower().split("/"):
        word = re.sub(r"[^a-z_]+", "_", word.replace("-", "_"))
        word = re.sub(r"_+", "_", word).strip("_")
        if word:
            words.append(word)
    return ".".join(words)[:100] or "unknown"
