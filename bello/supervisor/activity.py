"""UI-only activity log: ``.supervisor/activity.jsonl``.

``events.jsonl`` deliberately keeps item notifications as skeletons, because
its tail is part of reviewer prompts and its digest is part of recovery. The
run map needs the content, so this module records it in a separate file that
no model, prompt, packet or recovery path ever reads.

Rules this file keeps:

* append-only, one ``os.write`` of one complete line per record on a file
  opened with ``O_APPEND`` (no read-modify-write);
* every field is bounded: closed labels, numbers in range, short text
  previews, short lists;
* every record passes the controller's private-input filter
  (``_exposes_review_private_input``); a record that names a coder-only input
  keeps its numbers and labels and loses its free text;
* the log never raises into the controller: a failed write disables it;
* nothing is written before :meth:`ActivityLog.arm`, which runs after the
  state directory has been initialized for this run, so a fresh run never
  starts with stale lines.

Set ``BELLO_ACTIVITY_LOG=0`` to turn it off.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable

ACTIVITY = "activity.jsonl"
SCHEMA_VERSION = 1
ENV_SWITCH = "BELLO_ACTIVITY_LOG"

TEXT_PREVIEW = 600
COMMAND_LIMIT = 4000  # the whole command line, a script fed through stdin included, up to this much
OUTPUT_EDGE = 400  # of a command's output the record keeps the start and the end, this much of each
PATH_LIMIT = 300
SHORT_TEXT = 300
LABEL_LIMIT = 64
LIST_LIMIT = 10
PLAN_STEPS = 20
LINE_LIMIT = 16 * 1024
MAX_FAILURES = 3
BATCH_CALLS = 32  # calls listed in one batch record (the count says how many there were)

_LABEL = re.compile(r"[A-Za-z][A-Za-z0-9_.:/-]{0,63}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# Free-text fields removed when a record names a private (coder-only) input.
_PRIVATE_TEXT_FIELDS = ("command", "cwd", "text", "paths", "changes", "query", "url", "plan", "explanation",
                        "summary", "message", "reason", "output_tail", "output_head", "actions", "error", "task", "prompt")


def perf_ms() -> float:
    """Clock for activity latencies. ``perf_counter`` is never patched by tests
    that fake ``time.monotonic``, so measuring never shifts controller clocks."""

    return time.perf_counter() * 1000.0


def elapsed_ms(started_ms: float) -> int:
    return max(0, int(perf_ms() - started_ms))


def activity_enabled_from_env() -> bool:
    return os.environ.get(ENV_SWITCH, "1").strip().lower() not in {"0", "false", "off", "no"}


# --- bounding helpers ----------------------------------------------------------

def text(value: Any, limit: int = SHORT_TEXT) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = _CONTROL.sub("", value).strip()
    if not cleaned:
        return None
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 1)].rstrip() + "…"


def label(value: Any) -> str | None:
    if isinstance(value, str) and _LABEL.fullmatch(value):
        return value
    return None


def ident(value: Any) -> str | None:
    if isinstance(value, str) and _ID.fullmatch(value):
        return value
    return None


def integer(value: Any, *, low: int = -(2**31), high: int = 10**13) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        value = int(value)
    return value if low <= value <= high else None


def number(value: Any, *, low: float = -1e13, high: float = 1e13) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    if value != value or not low <= value <= high:
        return None
    return round(value, 3)


def flag(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def path_list(values: Any, limit: int = LIST_LIMIT) -> list[str]:
    out: list[str] = []
    if not isinstance(values, (list, tuple)):
        return out
    for value in values:
        item = text(value if isinstance(value, str) else None, PATH_LIMIT)
        if item and item not in out:
            out.append(item)
        if len(out) >= limit:
            break
    return out


def _compact(record: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in record.items() if value is not None and value != [] and value != {}}


# --- engine payload parsers (tolerant: shapes differ per engine and version) ----

def _first(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _usage_numbers(raw: Any) -> dict[str, Any]:
    """Normalize Codex (camelCase), Claude (snake_case) and Pi usage to numbers."""

    if not isinstance(raw, dict):
        return {}
    cache_read = _first(raw, "cachedInputTokens", "cache_read_input_tokens", "cacheRead", "cached_input_tokens")
    cache_write = _first(raw, "cache_creation_input_tokens", "cacheWrite", "cacheCreationInputTokens")
    reasoning = _first(raw, "reasoningOutputTokens", "reasoning", "reasoning_output_tokens")
    if reasoning is None and isinstance(raw.get("output_tokens_details"), dict):
        reasoning = raw["output_tokens_details"].get("thinking_tokens")
    usage = {
        "input": integer(_first(raw, "inputTokens", "input_tokens", "input"), low=0),
        "cached_input": integer(cache_read, low=0),
        "cache_write": integer(cache_write, low=0),
        "output": integer(_first(raw, "outputTokens", "output_tokens", "output"), low=0),
        "reasoning": integer(reasoning, low=0),
        "total": integer(_first(raw, "totalTokens", "total_tokens"), low=0),
    }
    cost = raw.get("cost")
    if isinstance(cost, dict):
        usage["cost_usd"] = number(cost.get("total"), low=0, high=1e6)
    elif isinstance(cost, (int, float)):
        usage["cost_usd"] = number(cost, low=0, high=1e6)
    return _compact(usage)


def _rate_window(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    return _compact({
        "used_pct": number(_first(raw, "usedPercent", "used_percent"), low=0, high=1000),
        "window_min": integer(_first(raw, "windowDurationMins", "window_minutes"), low=0),
        "resets_at": number(_first(raw, "resetsAt", "resets_at"), low=0),
    })


def _changes(item: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    raw = item.get("changes")
    entries: list[tuple[str | None, Any]] = []
    if isinstance(raw, list):
        for change in raw:
            if isinstance(change, dict):
                path = _first(change, "path", "filePath", "file_path", "filepath")
                entries.append((path if isinstance(path, str) else None, change.get("kind"), change))
    elif isinstance(item.get("fileChanges"), dict):
        for path, change in item["fileChanges"].items():
            entries.append((path, change.get("kind") if isinstance(change, dict) else None, change if isinstance(change, dict) else {}))
    out: list[dict[str, Any]] = []
    for path, kind, change in entries[:LIST_LIMIT]:
        kind_label = kind.get("type") if isinstance(kind, dict) else kind
        lines = _line_counts(change)
        out.append(_compact({"path": text(path, PATH_LIMIT), "kind": label(kind_label),
                             "added": lines[0] if lines else None, "removed": lines[1] if lines else None,
                             "created": True if change.get("created") is True else None}))
    return out, len(entries)


def _line_counts(change: dict[str, Any]) -> tuple[int, int] | None:
    """Lines a change added and removed: as the tools counted them, else from a unified diff the engine gave."""

    added, removed = change.get("added"), change.get("removed")
    if isinstance(added, int) and isinstance(removed, int) and not isinstance(added, bool) and not isinstance(removed, bool):
        return max(0, added), max(0, removed)
    diff = change.get("diff") if isinstance(change.get("diff"), str) else change.get("unified_diff")
    if isinstance(diff, str) and diff:
        lines = diff.splitlines()
        return (sum(1 for line in lines if line.startswith("+") and not line.startswith("+++")),
                sum(1 for line in lines if line.startswith("-") and not line.startswith("---")))
    return None


def _text_of(item: dict[str, Any]) -> tuple[str | None, int | None]:
    """Preview of an agent message, reasoning summary, plan or user message."""

    item_type = item.get("type")
    raw: str | None = None
    if item_type in {"agentMessage", "plan"} and isinstance(item.get("text"), str):
        raw = item["text"]
    elif item_type == "reasoning":
        parts = item.get("summary")
        if isinstance(parts, list):
            raw = "\n".join(part if isinstance(part, str) else str(part.get("text", "")) if isinstance(part, dict) else ""
                            for part in parts).strip() or None
        elif isinstance(parts, str):
            raw = parts
    elif item_type == "userMessage":
        content = item.get("content")
        if isinstance(content, list):
            raw = "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict)).strip() or None
    if raw is None:
        return None, None
    return text(raw, TEXT_PREVIEW), len(raw)


def _command_actions(item: dict[str, Any]) -> list[dict[str, Any]]:
    actions = item.get("commandActions")
    out: list[dict[str, Any]] = []
    if not isinstance(actions, list):
        return out
    for action in actions[:8]:
        if not isinstance(action, dict):
            continue
        out.append(_compact({
            "type": label(action.get("type")),
            "path": text(action.get("path"), PATH_LIMIT),
            "name": text(action.get("name"), 120),
            "query": text(action.get("query"), 160),
        }))
    return out


def _output_head(value: Any, limit: int = OUTPUT_EDGE) -> str | None:
    """The first lines of an output longer than its kept end (what a listing showed, how a run began)."""

    if not isinstance(value, str) or len(value) <= limit:
        return None
    lines = [line for line in value[: limit * 2].splitlines() if line.strip()]
    return text("\n".join(lines[:8])[:limit], limit)


def _output_tail(value: Any, limit: int = OUTPUT_EDGE) -> tuple[str | None, int | None]:
    if not isinstance(value, str) or not value:
        return None, None
    tail = value[-limit * 2:]
    lines = [line for line in tail.splitlines() if line.strip()]
    joined = "\n".join(lines[-8:])
    return text(joined[-limit:], limit), len(value)


def item_record(method: str, params: dict[str, Any]) -> dict[str, Any] | None:
    item = params.get("item")
    if not isinstance(item, dict):
        return None
    item_type = item.get("type")
    record: dict[str, Any] = {
        "phase": "started" if method == "item/started" else "completed",
        "type": label(item_type) or "unknown",
        "status": label(item.get("status")),
        "duration_ms": integer(item.get("durationMs"), low=0),
        "exit": integer(item.get("exitCode")),
        "timed_out": flag(item.get("timedOut")),
    }
    if item_type == "commandExecution":
        record["command"] = text(item.get("command"), COMMAND_LIMIT)
        record["cwd"] = text(item.get("cwd"), PATH_LIMIT)
        record["actions"] = _command_actions(item)
        if method == "item/completed":
            record["output_tail"], record["output_chars"] = _output_tail(item.get("aggregatedOutput"))
            record["output_head"] = _output_head(item.get("aggregatedOutput"))
            record["error"] = text(item.get("error") if isinstance(item.get("error"), str) else None, SHORT_TEXT)
    elif item_type == "fileChange":
        changes, total = _changes(item)
        record["changes"] = changes
        record["changes_total"] = total
        record["tool"] = label(item.get("tool"))
        record["paths"] = path_list(item.get("paths"))
    elif item_type == "fileRead":
        record["tool"] = label(item.get("tool"))
        record["paths"] = path_list(item.get("paths"))
        arguments = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
        # Only the search pattern is kept; file contents never leave the item.
        record["query"] = text(_first(arguments, "pattern", "query", "regex"), 160)
        if method == "item/completed":
            output = item.get("aggregatedOutput")
            record["output_chars"] = len(output) if isinstance(output, str) else None
    elif item_type == "mcpToolCall":
        record["server"] = text(item.get("server"), 80)
        record["tool"] = text(item.get("tool"), 120)
        error = item.get("error")
        record["error"] = text(error.get("message") if isinstance(error, dict) else error, SHORT_TEXT)
    elif item_type == "dynamicToolCall":
        record["tool"] = text(item.get("tool"), 120)
        record["success"] = flag(item.get("success"))
    elif item_type == "webSearch":
        record["query"] = text(item.get("query"), 200)
        action = item.get("action")
        if isinstance(action, dict):
            record["url"] = text(_first(action, "url", "uri"), PATH_LIMIT)
            record["action"] = label(action.get("type"))
    elif item_type == "imageView":
        record["paths"] = path_list([item.get("path")])
    elif item_type == "collabAgentToolCall":
        record["tool"] = label(item.get("tool"))
        receivers = item.get("receiverThreadIds")
        record["receivers"] = [ident(value) for value in receivers[:LIST_LIMIT] if ident(value)] if isinstance(receivers, list) else []
        record["model"] = text(item.get("model"), 120)
        record["effort"] = label(item.get("reasoningEffort"))
        record["prompt"] = text(item.get("prompt"), TEXT_PREVIEW)
    preview, chars = _text_of(item)
    if preview is not None:
        record["text"] = preview
        record["text_chars"] = chars
    usage = _usage_numbers(item.get("usage"))
    if usage:
        record["usage"] = usage
    return _compact(record)


def plan_record(params: dict[str, Any]) -> dict[str, Any]:
    steps = []
    plan = params.get("plan")
    if isinstance(plan, list):
        for step in plan[:PLAN_STEPS]:
            if isinstance(step, dict):
                steps.append(_compact({"step": text(step.get("step"), 160), "status": label(step.get("status"))}))
    return _compact({"explanation": text(params.get("explanation"), SHORT_TEXT), "steps": steps})


def token_usage_record(params: dict[str, Any]) -> dict[str, Any]:
    usage = params.get("tokenUsage") if isinstance(params.get("tokenUsage"), dict) else params
    total = _usage_numbers(usage.get("total")) if isinstance(usage.get("total"), dict) else {}
    last = _usage_numbers(usage.get("last")) if isinstance(usage.get("last"), dict) else {}
    window = integer(_first(usage, "modelContextWindow", "model_context_window"), low=0)
    record: dict[str, Any] = {"total": total, "last": last, "window": window}
    if last:
        # Bello's No Need For Context measure: the last request's input plus output.
        record["context"] = (last.get("input") or 0) + (last.get("output") or 0)
    return _compact(record)


def rate_limit_record(params: dict[str, Any]) -> dict[str, Any]:
    limits = params.get("rateLimits") if isinstance(params.get("rateLimits"), dict) else params
    return _compact({
        "primary": _rate_window(limits.get("primary")),
        "secondary": _rate_window(limits.get("secondary")),
        "plan": label(_first(limits, "planType", "plan_type")),
    })


def turn_record(method: str, params: dict[str, Any]) -> dict[str, Any]:
    turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
    error = turn.get("error")
    return _compact({
        "phase": "started" if method == "turn/started" else "completed",
        "status": label(turn.get("status")),
        "usage": _usage_numbers(turn.get("usage")),
        "usage_incomplete": flag(turn.get("usageIncomplete")),
        # The engine reported no token usage for this turn (an ACP harness); never a zero.
        "usage_unknown": flag(turn.get("usageUnavailable")),
        "error": text(error.get("message") if isinstance(error, dict) else error, SHORT_TEXT),
    })


def compaction_record(method: str, params: dict[str, Any]) -> dict[str, Any]:
    """Claude receipts (``thread/contextCompacted``/``...Failed``) and Pi's ``thread/contextCompaction``."""

    if method == "thread/contextCompaction":
        status = label(params.get("status"))
        return _compact({
            "engine": "pi",
            "status": status,
            "before": integer(params.get("tokensBefore"), low=0),
            "after": integer(params.get("tokensAfter"), low=0) if status == "completed" else None,
            "retained": integer(params.get("retainedTokens"), low=0),
            "threshold": integer(_first(params, "requestedThresholdTokens", "effectiveThresholdTokens"), low=0),
            "window": integer(params.get("contextWindow"), low=0),
            "attempts": integer(params.get("attempts"), low=0) if not isinstance(params.get("attempts"), list) else len(params["attempts"]),
            "failure": label(params.get("failureReason")),
            "rolled_back": flag(params.get("checkpointRolledBack")),
            "started": number(params.get("startedAt") / 1000.0) if isinstance(params.get("startedAt"), (int, float))
            and not isinstance(params.get("startedAt"), bool) else None,
        })
    failed = method == "thread/contextCompactionFailed"
    attempts = params.get("attempts")
    return _compact({
        # The same receipt shape comes from the Claude Code and ACP engines.
        "engine": "acp" if params.get("engine") == "acp" else "claude-code",
        "status": "failed" if failed else "completed",
        "before": integer(params.get("previousTokens"), low=0),
        "after": integer(params.get("freshTokens"), low=0),
        "projected": integer(params.get("projectedTokens"), low=0),
        "threshold": integer(_first(params, "effectiveThresholdTokens", "configuredThresholdTokens"), low=0),
        "summarized_rounds": integer(params.get("summarizedRounds"), low=0),
        "retained_rounds": integer(params.get("retainedRounds"), low=0),
        "trigger": label(params.get("trigger")),
        "stage": label(params.get("stage")),
        "category": label(params.get("category")),
        "generation": integer(params.get("generation"), low=0),
        "attempts": len(attempts) if isinstance(attempts, list) else None,
    })


class ActivityLog:
    """Append bounded UI records to ``.supervisor/activity.jsonl``."""

    def __init__(
        self,
        path: Path,
        *,
        enabled: bool | None = None,
        private_filter: Callable[[Any], bool] | None = None,
        clock: Callable[[], float] = time.time,
    ):
        self.path = Path(path)
        self.enabled = activity_enabled_from_env() if enabled is None else bool(enabled)
        self._private_filter = private_filter
        self._clock = clock
        self._lock = threading.Lock()
        self._armed = False
        self._failures = 0
        self._last_usage: dict[str, Any] = {}
        self._last_limits: Any = None
        self._context: dict[str, int] = {}
        # Tool calls under way per (thread, turn): the calls that ran side by side become one batch record.
        self._calls: dict[tuple[str, str], dict[str, Any]] = {}
        self._calls_lock = threading.Lock()
        self.records_written = 0

    @property
    def active(self) -> bool:
        return self.enabled and self._armed

    def arm(self, **meta: Any) -> None:
        """Start writing. The first line identifies the run and the writer."""

        if not self.enabled:
            return
        self._armed = True
        version = None
        try:
            from supervisor import __version__ as version  # local import: avoid a cycle at import time
        except Exception:  # pragma: no cover - version lookup must never block a run
            version = None
        self.write("run.meta", {
            "schema": SCHEMA_VERSION,
            "run_id": ident(meta.get("run_id")),
            "bello_version": text(version, 40),
            "mode": label(meta.get("mode")),
            "generation": integer(meta.get("generation"), low=0),
            "first_seq": integer(meta.get("first_seq"), low=0),
            "pid": os.getpid(),
            "platform": label(sys.platform),
        })

    def disarm(self) -> None:
        self._armed = False

    # --- writing ------------------------------------------------------------
    def write(self, kind: str, fields: dict[str, Any]) -> None:
        if not self.active:
            return
        try:
            record = {"v": SCHEMA_VERSION, "ts": round(self._clock(), 3), "kind": kind}
            record.update(_compact(fields))
            if self._private_filter is not None and self._is_private(record):
                for key in _PRIVATE_TEXT_FIELDS:
                    record.pop(key, None)
                record["redacted"] = True
            line = json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str)
            if len(line.encode("utf-8")) > LINE_LIMIT:
                for key in _PRIVATE_TEXT_FIELDS:
                    record.pop(key, None)
                record["truncated"] = True
                line = json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str)
            if len(line.encode("utf-8")) > LINE_LIMIT:
                minimal = {key: record[key] for key in ("v", "ts", "kind", "seq", "thread", "turn", "item", "type", "phase")
                           if key in record}
                minimal["truncated"] = True
                line = json.dumps(minimal, ensure_ascii=False, separators=(",", ":"), default=str)
            self._append(line + "\n")
            self.records_written += 1
        except Exception:
            self._failures += 1
            if self._failures >= MAX_FAILURES:
                self.enabled = False

    def _is_private(self, record: dict[str, Any]) -> bool:
        try:
            return bool(self._private_filter(record))
        except Exception:
            # When the filter cannot decide, keep the free text out.
            return True

    def _append(self, line: str) -> None:
        data = line.encode("utf-8")
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with self._lock:
            fd = os.open(self.path, flags, 0o600)
            try:
                written = os.write(fd, data)
                if written != len(data):  # pragma: no cover - regular files accept short lines whole
                    raise OSError("short write to the activity log")
            finally:
                os.close(fd)

    # --- controller hooks ------------------------------------------------------
    def notification(self, method: str, params: dict[str, Any], *, seq: int | None, thread_id: Any,
                     turn_id: Any, item_id: Any, identity: dict[str, Any] | None = None) -> None:
        """Record the content of one app-server notification (after events.jsonl)."""

        if not self.active or not isinstance(params, dict):
            return
        base = {"seq": integer(seq, low=0), "thread": ident(thread_id), "turn": ident(turn_id)}
        if method in {"item/started", "item/completed"}:
            record = item_record(method, params)
            if record is None:
                return
            base["item"] = ident(item_id)
            if record.get("type") == "contextCompaction" and record.get("phase") == "started" and base["thread"]:
                record["ctx_before"] = self._context.get(base["thread"])
            self.write("item", {**base, **record})
        elif method in {"turn/started", "turn/completed"}:
            self.write("turn", {**base, **turn_record(method, params)})
        elif method == "thread/started":
            thread = params.get("thread") if isinstance(params.get("thread"), dict) else {}
            identity = identity or {}
            self.write("thread", {
                **base,
                "parent": ident(thread.get("parentThreadId")) or ident(identity.get("parent")),
                "model": text(thread.get("model") or identity.get("model"), 120),
                "effort": label(thread.get("reasoningEffort") or identity.get("effort")),
                "engine": label(identity.get("engine")),
                "role": label(identity.get("role")),
                "ephemeral": flag(identity.get("ephemeral")),
                "async_tools": flag(identity.get("async_tools")),
                "nnfc": flag(identity.get("nnfc")),
                "nnfc_threshold": integer(identity.get("nnfc_threshold"), low=0),
                "distiller": flag(identity.get("distiller")),
                "nickname": text(thread.get("agentNickname"), 120),
                "agent_role": text(thread.get("agentRole"), 120),
            })
        elif method in {"thread/closed", "thread/archived"}:
            self.write("thread.end", {**base, "how": "archived" if method.endswith("archived") else "closed"})
        elif method == "thread/status/changed":
            status = params.get("status")
            status_type = status.get("type") if isinstance(status, dict) else status
            self.write("thread.status", {**base, "status": label(status_type)})
        elif method == "thread/tokenUsage/updated":
            record = token_usage_record(params)
            key = base["thread"] or ""
            if record and record != self._last_usage.get(key):
                self._last_usage[key] = record
                if key and record.get("context"):
                    self._context[key] = record["context"]
                self.write("usage", {**base, **record})
        elif method == "account/rateLimits/updated":
            record = rate_limit_record(params)
            if record and record != self._last_limits:
                self._last_limits = record
                self.write("limits", record)
        elif method == "turn/plan/updated":
            self.write("plan", {**base, **plan_record(params)})
        elif method in {"thread/contextCompacted", "thread/contextCompactionFailed", "thread/contextCompaction"}:
            record = compaction_record(method, params)
            if base["thread"] and record.get("after") is not None:
                self._context[base["thread"]] = record["after"]
            self.write("compaction", {**base, **record})
        elif method == "thread/billingRouteChanged":
            # A role moved from its subscription route to its configured API fallback (labels only).
            source = params.get("from") if isinstance(params.get("from"), dict) else {}
            target = params.get("to") if isinstance(params.get("to"), dict) else {}
            self.write("billing", {**base, "from_engine": label(source.get("engine")),
                                   "from_model": label(source.get("model")), "from_route": label(source.get("route")),
                                   "to_engine": label(target.get("engine")), "to_model": label(target.get("model")),
                                   "to_route": label(target.get("route")), "switch_reason": label(params.get("reason"))})
        elif method == "error":
            error = params.get("error") if isinstance(params.get("error"), dict) else {}
            self.write("error", {**base, "message": text(error.get("message"), SHORT_TEXT),
                                 "will_retry": flag(params.get("willRetry"))})
        elif method == "thread/goal/updated":
            self.write("goal", {**base})

    def bind(self, role: str, thread_id: Any, **extra: Any) -> None:
        """A controller-owned role was given this thread (coder, runtime, completion, ...)."""

        self.write("bind", _compact({"role": label(role), "thread": ident(thread_id),
                                     "generation": integer(extra.get("generation"), low=0),
                                     "model": text(extra.get("model"), 120),
                                     "effort": label(extra.get("effort"))}))

    def review(self, phase: str, use_case: str, **fields: Any) -> None:
        """Start or end of a supervision step (runtime, completion, triage, adversary, ...)."""

        triggers = fields.get("triggers")
        record = {
            "phase": label(phase),
            "use_case": label(use_case),
            "wake": integer(fields.get("wake"), low=0),
            "seq": integer(fields.get("seq"), low=0),
            "model": text(fields.get("model"), 120),
            "effort": label(fields.get("effort")),
            "triggers": [label(item) for item in triggers[:LIST_LIMIT] if label(item)] if isinstance(triggers, (list, tuple)) else None,
            "summary": text(fields.get("summary"), SHORT_TEXT),
            "item": ident(fields.get("item")),
            "thread": ident(fields.get("thread")),
            "attempt": integer(fields.get("attempt"), low=0),
            "run": integer(fields.get("run"), low=0),
            "max_runs": integer(fields.get("max_runs"), low=0),
            "decision": label(fields.get("decision")),
            "reason_code": label(fields.get("reason_code")),
            "reason": text(fields.get("reason"), TEXT_PREVIEW),
            "message": text(fields.get("message"), TEXT_PREVIEW),
            "status": label(fields.get("status")),
            "latency_ms": integer(fields.get("latency_ms"), low=0),
            "packet_chars": integer(fields.get("packet_chars"), low=0),
            "prompt_chars": integer(fields.get("prompt_chars"), low=0),
            "report_chars": integer(fields.get("report_chars"), low=0),
            "findings": flag(fields.get("findings")),
            "forward": flag(fields.get("forward")),
            "fallback": flag(fields.get("fallback")),
            "request": text(str(fields["request"]) if fields.get("request") is not None else None, 120),
            "command": text(fields.get("command"), COMMAND_LIMIT),
            "by": label(fields.get("by")),
            "error": text(fields.get("error"), SHORT_TEXT),
        }
        self.write("review", record)

    def approval(self, **fields: Any) -> None:
        """An approval request and how it was resolved (policy or runtime)."""

        self.write("approval", {
            "phase": label(fields.get("phase")),
            "request": text(str(fields["request"]) if fields.get("request") is not None else None, 120),
            "thread": ident(fields.get("thread")),
            "turn": ident(fields.get("turn")),
            "item": ident(fields.get("item")),
            "seq": integer(fields.get("seq"), low=0),
            "method": label(fields.get("method")),
            "command": text(fields.get("command"), COMMAND_LIMIT),
            "decision": label(fields.get("decision")),
            "denied": flag(fields.get("denied")),
            "reason": text(fields.get("reason"), SHORT_TEXT),
            "by": label(fields.get("by")),
            "latency_ms": integer(fields.get("latency_ms"), low=0),
        })

    def mark(self, what: str, **fields: Any) -> None:
        """A run milestone the map shows as a node (ready, restart, delivery, ...)."""

        record: dict[str, Any] = {"what": label(what)}
        for key, value in fields.items():
            if isinstance(value, bool):
                record[key] = value
            elif isinstance(value, (int, float)):
                record[key] = integer(value) if isinstance(value, int) else number(value)
            elif isinstance(value, str):
                record[key] = ident(value) if key in {"thread", "turn", "item", "request"} else text(value, TEXT_PREVIEW if key in {"text", "message", "reason"} else SHORT_TEXT)
        self.write("mark", record)

    # --- runtime host hooks (RuntimeClient, ToolHost, distiller bridge) --------
    def client_event(self, kind: str, payload: dict[str, Any]) -> None:
        if not self.active or not isinstance(payload, dict):
            return
        if kind == "spawn":
            message = payload.get("message")
            self.write("spawn", {
                "parent": ident(payload.get("parent")), "child": ident(payload.get("child")),
                "turn": ident(payload.get("turn")),
                "model": text(payload.get("model"), 120), "effort": label(payload.get("effort")),
                "message": text(message, TEXT_PREVIEW), "message_chars": len(message) if isinstance(message, str) else None,
            })
        elif kind == "child.message":
            message = payload.get("message")
            self.write("child.message", {"parent": ident(payload.get("parent")), "child": ident(payload.get("child")),
                                         "message": text(message, SHORT_TEXT),
                                         "message_chars": len(message) if isinstance(message, str) else None})
        elif kind == "child.result":
            findings = payload.get("findings") if isinstance(payload.get("findings"), list) else []
            joined = "\n\n".join(item for item in findings if isinstance(item, str))
            self.write("child.result", {
                "parent": ident(payload.get("parent")), "child": ident(payload.get("child")),
                "messages": len(findings), "text": text(joined, TEXT_PREVIEW), "text_chars": len(joined),
                "still_working": flag(payload.get("still_working")),
            })
        elif kind == "child.close":
            self.write("child.close", {"parent": ident(payload.get("parent")), "child": ident(payload.get("child"))})
        elif kind == "distill":
            self.write("distill", {
                "engine": label(payload.get("engine")),
                "thread": ident(payload.get("thread")), "turn": ident(payload.get("turn")),
                "item": ident(payload.get("item")),
                "command_item": ident(payload.get("command_item")),
                "outcome": label(payload.get("outcome")),
                "in_bytes": integer(payload.get("in_bytes"), low=0),
                "out_bytes": integer(payload.get("out_bytes"), low=0),
                "budget_bytes": integer(payload.get("budget_bytes"), low=0),
            })
        elif kind == "job":
            self.write("job", {
                "state": label(payload.get("state")),
                "thread": ident(payload.get("thread")), "turn": ident(payload.get("turn")),
                "item": ident(payload.get("item")),
                "waited_ms": integer(payload.get("waited_ms"), low=0),
                "active": integer(payload.get("active"), low=0),
            })
            if payload.get("state") in {"queued", "slot"}:
                self._call_job(payload)
        elif kind == "call":
            self._call(payload)
        elif kind == "wait":
            # An agent waits for its subagents' results (wait_agent), which no item records on these engines.
            self.write("wait", {"phase": label(payload.get("phase")), "thread": ident(payload.get("thread")),
                                "turn": ident(payload.get("turn")), "item": ident(payload.get("item"))})
        elif kind == "context":
            self.write("context", {
                "engine": label(payload.get("engine")),
                "thread": ident(payload.get("thread")), "turn": ident(payload.get("turn")),
                "prompt": integer(payload.get("prompt"), low=0),
                "input": integer(payload.get("input"), low=0),
                "cache_read": integer(payload.get("cache_read"), low=0),
                "cache_write": integer(payload.get("cache_write"), low=0),
            })
        elif kind == "compaction.start":
            self.write("compaction.start", {
                "engine": label(payload.get("engine")),
                "thread": ident(payload.get("thread")), "turn": ident(payload.get("turn")),
                "own": flag(payload.get("own")),
                "before": integer(payload.get("before"), low=0),
                "projected": integer(payload.get("projected"), low=0),
                "threshold": integer(payload.get("threshold"), low=0),
                "trigger": label(payload.get("trigger")),
                "summarized_rounds": integer(payload.get("summarized_rounds"), low=0),
                "retained_rounds": integer(payload.get("retained_rounds"), low=0),
                "generation": integer(payload.get("generation"), low=0),
            })
        elif kind == "compaction.own":
            # The engine's own compaction (Claude Code's, with No Need For Context off): its end.
            self.write("compaction", {
                "engine": label(payload.get("engine")),
                "thread": ident(payload.get("thread")), "turn": ident(payload.get("turn")),
                "own": True, "status": "completed",
                "before": integer(payload.get("before"), low=0),
                "trigger": label(payload.get("trigger")),
            })

    # --- Smart Execution batches: tool calls of one turn that ran side by side ------------
    def _call(self, payload: dict[str, Any]) -> None:
        """One tool call started or ended (ToolHost). Calls whose runs overlap form a batch.

        A batch closes when its last call ends; it is written only when at least two of its
        calls ran at the same time (``parallel``: most running at once, not counting a wait
        for a free command slot). Times are this log's clock; ``queued_ms`` is the wait for
        the slot (from the ``job`` slot record).
        """

        thread, turn, item = ident(payload.get("thread")), ident(payload.get("turn")), ident(payload.get("item"))
        if not thread or not item:
            return
        key = (thread, turn or "")
        now = round(self._clock(), 3)
        with self._calls_lock:
            group = self._calls.get(key)
            if payload.get("phase") == "start":
                if group is None:
                    if len(self._calls) >= 256:
                        self._calls.pop(next(iter(self._calls)))
                    group = self._calls[key] = {"running": {}, "done": [], "parallel": 0}
                _settle(group)
                group["running"][item] = {"item": item, "tool": label(payload.get("tool")), "t0": now}
                return
            if group is None or item not in group["running"]:
                return
            _settle(group)
            call = group["running"].pop(item)
            call.pop("waiting", None)
            call["t1"] = now
            call["status"] = label(payload.get("status"))
            group["done"].append(call)
            if group["running"]:
                return
            del self._calls[key]
        if group["parallel"] < 2:
            return
        calls = group["done"]
        self.write("batch", {
            "thread": thread, "turn": turn,
            "count": len(calls), "parallel": group["parallel"],
            "queued": sum(1 for call in calls if call.get("queued_ms") is not None),
            "t0": min(call["t0"] for call in calls), "t1": max(call["t1"] for call in calls),
            "calls": [_compact(call) for call in calls[:BATCH_CALLS]],
        })

    def _call_job(self, payload: dict[str, Any]) -> None:
        """A command of a running call waits for a free slot (queued), or got one (slot)."""

        thread, turn, item = ident(payload.get("thread")), ident(payload.get("turn")), ident(payload.get("item"))
        with self._calls_lock:
            group = self._calls.get((thread or "", turn or ""))
            call = group["running"].get(item or "") if group else None
            if call is None:
                return
            if payload.get("state") == "queued":
                call["waiting"] = True  # it never ran: no settling before it
            elif payload.get("state") == "slot":
                _settle(group)
                call["waiting"] = False
                call["queued_ms"] = integer(payload.get("waited_ms"), low=0)


def _settle(group: dict[str, Any]) -> None:
    """Count the calls running right now (a call waiting for a slot is not running yet)."""

    running = sum(1 for call in group["running"].values() if not call.get("waiting"))
    group["parallel"] = max(group["parallel"], running)


def iter_records(lines: Iterable[str]) -> Iterable[dict[str, Any]]:
    """Parse activity lines, skipping a torn last line or foreign content."""

    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("v") == SCHEMA_VERSION:
            yield record
