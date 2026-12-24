"""Savings and checks: one request ledger of a run and every number the stats screens show.

The ledger is built from the same normalized events as the map (``normalize.py``): one row per
model request (its input split into fresh, cache-read and cache-written tokens, and its output),
the tool calls with their sizes and durations, the batches Smart Execution ran side by side, the
waits it held without a model call, the triage decisions, the reviews and what they found.
``view`` then computes the metrics; the header badge, its card, the stats page and its Advanced
tabs all read that one result, so they always agree.

Three classes of evidence, marked on the page:

* measured: read from the run (usage, times, durations, decisions);
* derived: computed from measured data with one stated assumption (the parameters in ``P``);
* estimate: a counterfactual with a range (rework avoided, savers that are switched off).

Everything is counted in one unit, the price of one fresh input token of the run's dearest model: a
raw count would be dominated by cheap cache reads. What the run spent is each request at its own
model's API list price (``prices.py``); what did not happen (a review not run, work not redone) is
priced on the dearest model. So the one number saved says what the same run would have cost with every
role on that model and without Bello's savers, and ``unit`` turns it into dollars. A run with a model
whose price is not known is counted in tokens, weighted as in ``P["w"]``, and says nothing of models.
"""
from __future__ import annotations

import bisect
import math
import re
from typing import Any

from .prices import AS_OF, list_price, price_key, request_cost

# Every parameter of the formulas (listed on the page under Advanced, "Method and data").
P: dict[str, Any] = {
    "w": {"fresh": 1.0, "write": 1.25, "read": 0.1, "out": 5.0},  # (of a run without prices; see _prices)
    "cacheTtl": 300,          # s: the provider's prompt cache lifetime
    "pollInterval": 60,       # s: how often a plain agent polls a backgrounded wait (assumption)
    "backgroundAfter": 120,   # s: a plain agent backgrounds and polls commands longer than this (assumption)
    "pollOut": 120,           # output tokens of one polling turn (assumption)
    "pollMsg": 180,           # tokens a polling turn adds to the context (assumption)
    "rework": {"low": 0.25, "mid": 0.5, "high": 1.0},  # share of dependent work redone when a defect is found late
    "nnc": {"threshold": 244800, "retain": 24800, "summaryOut": 4000},
    "show": 0.03,             # a switched-off saver is shown only above this share of the run without savers
    "fixTurnsCap": 8,         # requests counted as the repair after a mid-run catch, at most
    "filesCtxCap": 40000,     # tokens of files a cold restart re-reads, at most
    # The scores: points every role starts with, the weight of a denied command, of a claim the checker only downgraded and
    # of a remark the supervisor had to repeat, and of what slipped past the supervisor (it sees the work unfinished).
    "score": {"prior": 3, "half": 0.5, "watch": 0.5},
    # Share of a tool output the log distiller keeps, by kind (assumptions until a run measures them).
    "keep": {"read": 1.0, "edit": 1.0, "grep": 0.55, "ls": 0.5, "build": 0.3, "test": 0.18, "bench": 0.25, "other": 0.7},
}

GROUPS = ("coder", "subagents", "checks")
ROLE_LABELS = {"coder": "Coder", "supervisor": "Runtime supervisor", "triage": "Cheap triage", "reviewer": "Completion review",
               "adversary": "Adversary", "checker": "Findings checker", "other": "Other"}
BY_LABELS = {"supervisor": "Runtime supervisor", "reviewer": "Completion review", "adversary": "Adversary"}
BY_WHEN = {"supervisor": "mid-run, while coding", "reviewer": "when the work was declared ready",
           "adversary": "after the work was declared ready"}
QUALITY = {
    "distiller": "In Bello's tests the score was 1.3–1.7 points lower with it on.",
}
LEDGER_ROWS = 250
SERIES_STEPS = (5, 10, 15, 30, 60, 120, 300, 600, 1200, 1800, 3600)
CURVE_STEPS = 180  # points of the card's chart, at most

_REVIEW_KINDS = {
    "triage.started": ("triage", "started"), "triage.decision": ("triage", "finished"),
    "runtime.review.started": ("runtime", "started"), "runtime.review.finished": ("runtime", "finished"),
    "completion.review.started": ("completion", "started"), "completion.review.finished": ("completion", "finished"),
    "adversary.started": ("adversary", "started"), "adversary.report": ("adversary", "finished"),
    "adversary.normalizing": ("adv_report", "started"), "adversary.normalized": ("adv_report", "finished"),
}
_TEST = re.compile(r"\b(pytest|unittest|py\.test|tox|nose2?|jest|vitest|mocha|ctest|phpunit|rspec|"
                   r"(npm|pnpm|yarn|bun)\s+(run\s+)?test|go\s+test|cargo\s+(nextest|test)|dotnet\s+test|mvn\s+test|gradlew?\s+test|make\s+(check|test))\b")
_BENCH = re.compile(r"\b(bench(mark)?|hyperfine|cargo\s+bench|go\s+test\s+.*-bench|pytest-benchmark|ab\s+-n|wrk)\b")
_BUILD = re.compile(r"\b(make|cmake|ninja|cargo\s+(build|check|clippy)|go\s+(build|vet)|tsc|webpack|vite\s+build|gcc|g\+\+|clang|javac|"
                    r"(npm|pnpm|yarn|bun)\s+(install|ci|run\s+build)|pip3?\s+install|uv\s+(sync|pip)|mvn|gradlew?|dotnet\s+build|ruff|mypy|eslint|flake8)\b")
_GREP = re.compile(r"\b(grep|rg|ag|ack|git\s+grep|find)\b")
_LS = re.compile(r"^\s*(ls|tree|dir|du|stat|git\s+(status|ls-files|log|branch))\b")
_READ = re.compile(r"^\s*(cat|head|tail|less|sed\s+-n|nl|wc|git\s+(diff|show))\b")
_HEREDOC = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n.*?^\s*\1\s*$", re.S | re.M)
_PATHISH = re.compile(r"(?<![\w./-])([\w./-]*[\w-]\.[A-Za-z][\w]{0,5})(?![\w/-])")
_COUNTS = re.compile(r"(\d+)\s+(?:findings?\s+)?(kept|rejected|downgraded)|(kept|rejected|downgraded)\s+(\d+)", re.I)
_NUMBERED = re.compile(r"^ {0,3}(?:[-*]\s*)?\d+[.)]\s+(.+)$", re.M)
_BULLET = re.compile(r"^[-*]\s+(.+)$", re.M)
_ITEM = re.compile(r"^ {0,3}(?:[-*]\s*)?\d+[.)]\s+(.+)$")
_POINT = re.compile(r"^\s{2,}[-*]\s+([A-Za-z][A-Za-z ]{0,30}?):\s+(.+)$")
POINTS_PER_FINDING = 6
POINT_CHARS = 420


def weight(r: dict[str, Any]) -> float:
    w = P["w"]
    return r["fresh"] * w["fresh"] + r["write"] * w["write"] + r["read"] * w["read"] + r["out"] * w["out"]


def poll_cost(context: float, polls: int, w: dict[str, float] = P["w"]) -> float:
    """What ``polls`` polling turns would have cost with this much context: each re-reads it from the cache."""

    return sum((context + p * P["pollMsg"]) * w["read"] + P["pollMsg"] * w["write"] + P["pollOut"] * w["out"] for p in range(polls))


def score(good: float, missed: float, errors: float = 0.0, weigh: float = 1.0) -> int:
    """A role's score, 0 to 100.

    Every role is expected to miss something: the roles after it are there to catch that. So what slipped past it
    counts little, and each further miss less (a logarithm), while its errors count in full. The score never reaches
    0, nor 100: something may always be left unseen.
    """

    top = good + P["score"]["prior"]
    return min(99, max(1, round(100 * top / (top + weigh * math.log2(2 + missed) + errors))))


def _num(value: Any) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else 0


def _short(text: Any, limit: int = 110) -> str:
    """The first sentence of a text, as a title."""

    if not isinstance(text, str):
        return ""
    line = next((part.strip() for part in text.strip().splitlines() if part.strip()), "")
    line = re.sub(r"^(?:[#>]+\s*|[-*]\s+|\d+[.)]\s+)+", "", line).replace("**", "").replace("`", "").strip()
    cut = re.search(r"(?<=[.!?])\s", line)
    if cut and cut.start() >= 24:
        line = line[:cut.start()]
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def tool_kind(item_type: str, data: dict[str, Any]) -> str:
    """What a tool call was, for the share of its output the log distiller would keep."""

    if item_type == "fileChange":
        return "edit"
    if item_type == "fileRead":
        tool = str(data.get("tool") or "")
        if data.get("query") or "grep" in tool or "search" in tool or "glob" in tool:
            return "grep"
        return "ls" if "list" in tool or tool == "ls" else "read"
    if item_type != "commandExecution":
        return "other"
    command = _HEREDOC.sub(" ", str(data.get("command") or "")[:4000])
    line = command.strip().splitlines()[0] if command.strip() else ""
    line = re.sub(r"^(cd\s+\S+\s*(&&|;)\s*)+", "", line)
    for pattern, kind in ((_BENCH, "bench"), (_TEST, "test"), (_BUILD, "build")):
        if pattern.search(command[:2000]):
            return kind
    if _LS.search(line):
        return "ls"
    if _READ.search(line):
        return "read"
    if _GREP.search(line):
        return "grep"
    if re.search(r"<<\s*['\"]?\w+|>\s*\S+", line) and not re.search(r"\|\s*\w", line):
        return "edit"  # a file written through the shell: nothing to distill
    return "other"


def _files(data: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for path in data.get("paths") or []:
        if isinstance(path, str):
            out.append(path)
    for change in data.get("changes") or []:
        if isinstance(change, dict) and isinstance(change.get("path"), str):
            out.append(change["path"])
    for action in data.get("actions") or []:
        if isinstance(action, dict) and isinstance(action.get("path"), str):
            out.append(action["path"])
    if isinstance(data.get("command"), str) and not out:
        out.extend(_PATHISH.findall(_HEREDOC.sub(" ", data["command"][:4000])))
    names: list[str] = []
    for path in out:
        name = path.rsplit("/", 1)[-1]
        if name and name not in names:
            names.append(name)
    return names[:12]


class StatsLedger:
    """Everything the metrics need from a run, kept as the events come."""

    def __init__(self) -> None:
        self.version = 0
        self.threads: dict[str, dict[str, Any]] = {}
        self.bound: dict[str, str] = {}
        self.children: list[str] = []          # subagent threads in the order they were started
        self.requests: list[dict[str, Any]] = []
        self.by_turn: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self.turns_done: set[tuple[str, str]] = set()
        # Turns whose engine reported no token usage (ACP harnesses): counted beside the totals, never as zeros.
        self.unknown_turns: dict[tuple[str, str], float] = {}
        self.usage_threads: set[str] = set()   # threads whose requests come from token-usage updates (Codex)
        self.context_threads: set[str] = set()
        self.item_start: dict[str, float] = {}
        self.tools: dict[str, dict[str, Any]] = {}
        self.batches: list[dict[str, Any]] = []
        self.waits: dict[tuple[str, str], dict[str, Any]] = {}
        self.reviews: dict[tuple[str, Any, Any], dict[str, Any]] = {}
        self.marks: list[dict[str, Any]] = []
        self.blocked: dict[str, dict[str, Any]] = {}
        self.judged: dict[str, dict[str, Any]] = {}  # the commands the runtime supervisor allowed or denied, by request
        self.distills: list[dict[str, Any]] = []
        self.compactions: list[dict[str, Any]] = []
        self._cache: tuple[Any, dict[str, Any]] | None = None

    # ------------------------------------------------------------------ events
    def apply(self, events: list[dict[str, Any]]) -> None:
        changed = False
        for event in events:
            kind = event.get("kind") or ""
            handler = self._HANDLERS.get(kind)
            if handler is None and kind in _REVIEW_KINDS:
                handler = StatsLedger._review
            if handler is None and kind.startswith("mark."):
                handler = StatsLedger._mark
            if handler is None:
                continue
            try:
                handler(self, event)
            except (TypeError, ValueError, KeyError, AttributeError):  # a record of an unexpected shape counts nothing
                continue
            changed = True
        if changed:
            self.version += 1

    @staticmethod
    def _thread(event: dict[str, Any]) -> str:
        actor = event.get("actor") if isinstance(event.get("actor"), dict) else {}
        return str(actor.get("thread") or "")

    def _info(self, event: dict[str, Any]) -> dict[str, Any]:
        thread = self._thread(event)
        info = self.threads.setdefault(thread, {"first": event.get("ts")})
        actor = event.get("actor") if isinstance(event.get("actor"), dict) else {}
        for key in ("parent", "model", "engine"):
            if actor.get(key) and not info.get(key):
                info[key] = actor[key]
        return info

    def _thread_started(self, event: dict[str, Any]) -> None:
        info, data = self._info(event), event.get("data") or {}
        for key in ("parent", "model", "effort", "engine", "bello_role", "nnfc_threshold"):
            if data.get(key):
                info[key] = data[key]
        for key in ("async_tools", "nnfc"):
            if isinstance(data.get(key), bool):
                info[key] = data[key]

    def _thread_bound(self, event: dict[str, Any]) -> None:
        info, data = self._info(event), event.get("data") or {}
        if data.get("bound_role"):
            self.bound[self._thread(event)] = str(data["bound_role"])
        for key in ("model", "effort"):
            if data.get(key):
                info[key] = data[key]

    def _spawned(self, event: dict[str, Any]) -> None:
        data = event.get("data") or {}
        child = (event.get("refs") or {}).get("child") or data.get("child")
        if not isinstance(child, str) or not child:
            return
        info = self.threads.setdefault(child, {"first": event.get("ts")})
        info.setdefault("parent", self._thread(event) or data.get("parent"))
        if data.get("model"):
            info.setdefault("model", data["model"])
        if child not in self.children:
            self.children.append(child)

    def _wait(self, event: dict[str, Any]) -> None:
        data, thread = event.get("data") or {}, self._thread(event)
        key = (thread, str(data.get("item") or data.get("turn") or ""))
        if data.get("phase") == "started":
            self.waits.setdefault(key, {"thread": thread, "t0": event["ts"], "t1": None})
        elif key in self.waits and self.waits[key]["t1"] is None:
            self.waits[key]["t1"] = event["ts"]

    def _request(self, event: dict[str, Any], *, turn: Any, fresh: int, read: int, write: int, out: int = 0,
                 total: int | None = None) -> dict[str, Any]:
        thread = self._thread(event)
        self._info(event)
        row = {"t": float(event["ts"]), "thread": thread, "turn": str(turn or ""), "fresh": fresh, "read": read, "write": write,
               "out": out, "input": total if total else fresh + read + write, "usd": None}
        self.requests.append(row)
        self.by_turn.setdefault((thread, row["turn"]), []).append(row)
        return row

    def _context(self, event: dict[str, Any]) -> None:
        data = event.get("data") or {}
        fresh, read, write = _num(data.get("input")), _num(data.get("cache_read")), _num(data.get("cache_write"))
        prompt = _num(data.get("prompt"))
        if not (fresh or read or write or prompt):
            return
        if prompt and not (fresh or read or write):
            fresh = prompt
        self.context_threads.add(self._thread(event))
        # the record of a request names its prompt only: this engine reports output once per turn, and the turn's
        # output is put on the turn's last request when the turn ends (``_turn_finished``)
        self._request(event, turn=data.get("turn"), fresh=fresh, read=read, write=write, total=prompt or None)["outOf"] = "none"

    def _usage(self, event: dict[str, Any]) -> None:
        """A thread's token usage after a request (Codex): the last request's numbers."""

        thread = self._thread(event)
        last = (event.get("data") or {}).get("last")
        if thread in self.context_threads or not isinstance(last, dict):
            return
        total, read, out = _num(last.get("input")), _num(last.get("cached_input")), _num(last.get("output"))
        if not (total or out):
            return
        self.usage_threads.add(thread)
        self._request(event, turn=None, fresh=max(0, total - read), read=min(read, total), write=0, out=out, total=total)

    def _turn_finished(self, event: dict[str, Any]) -> None:
        data, thread = event.get("data") or {}, self._thread(event)
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        key = (thread, str(data.get("turn") or ""))
        if data.get("usage_unknown") and not usage:
            self.unknown_turns.setdefault(key, float(event["ts"]))
            return
        if key in self.turns_done or not usage:
            return
        self.turns_done.add(key)
        rows = self.by_turn.get(key) or []
        cost = usage.get("cost_usd") if isinstance(usage.get("cost_usd"), (int, float)) else None
        if thread in self.usage_threads:
            return
        if rows:
            rows[-1]["out"] += _num(usage.get("output"))
            rows[-1]["usd"] = cost
            rows[-1]["outOf"] = "turn"  # the whole turn's output, on its last request
            return
        total, read, write, out = _num(usage.get("input")), _num(usage.get("cached_input")), _num(usage.get("cache_write")), _num(usage.get("output"))
        if not (total or read or write or out):
            return
        info = self.threads.get(thread) or {}
        if info.get("engine") == "codex":  # its input counts the cached tokens too
            row = self._request(event, turn=data.get("turn"), fresh=max(0, total - read), read=min(read, total), write=0, out=out, total=total)
        else:
            row = self._request(event, turn=data.get("turn"), fresh=total, read=read, write=write, out=out)
        row["usd"], row["wholeTurn"] = cost, True

    def _item_started(self, event: dict[str, Any]) -> None:
        item = (event.get("refs") or {}).get("item")
        if isinstance(item, str):
            self.item_start.setdefault(item, float(event["ts"]))

    def _item_finished(self, event: dict[str, Any]) -> None:
        data = event.get("data") or {}
        item = (event.get("refs") or {}).get("item")
        item_type = str(data.get("type") or "")
        if not isinstance(item, str) or item_type not in {"commandExecution", "fileRead", "fileChange", "mcpToolCall", "dynamicToolCall", "webSearch"}:
            return
        seconds = _num(data.get("duration_ms")) / 1000.0
        known = self.tools.get(item)
        chars = _num(data.get("output_chars"))
        if known is not None:  # the same call from another source: keep what says more
            known["orig"] = max(known["orig"], chars / 4.0)
            known["dur"] = max(known["dur"], seconds)
            return
        end = float(event["ts"])
        start = self.item_start.get(item, end - seconds)
        self.tools[item] = {"id": item, "t": start, "t1": end, "thread": self._thread(event), "turn": str(data.get("turn") or ""),
                            "type": item_type, "kind": tool_kind(item_type, data), "orig": chars / 4.0,
                            "dur": seconds or max(0.0, end - start), "files": _files(data)}

    def _batch(self, event: dict[str, Any]) -> None:
        data = event.get("data") or {}
        durations = [max(0.0, float(call["t1"]) - float(call["t0"])) for call in data.get("calls") or []
                     if isinstance(call, dict) and isinstance(call.get("t0"), (int, float)) and isinstance(call.get("t1"), (int, float))]
        if len(durations) < 2:
            return
        self.batches.append({"t": float(data.get("t0") or event["ts"]), "thread": self._thread(event), "n": _num(data.get("count")) or len(durations),
                             "sum": sum(durations), "max": max(durations)})

    def _distill(self, event: dict[str, Any]) -> None:
        data = event.get("data") or {}
        before, after = _num(data.get("in_bytes")), _num(data.get("out_bytes"))
        if before > after:
            self.distills.append({"t": float(event["ts"]), "thread": self._thread(event), "cut": (before - after) / 4.0})

    def _compacted(self, event: dict[str, Any]) -> None:
        data = event.get("data") or {}
        before, after = _num(data.get("before")), _num(data.get("after"))
        if data.get("own") or not before or not after or after >= before:
            return  # the engine's own compaction is not Bello's saver
        self.compactions.append({"t": float(event["ts"]), "thread": self._thread(event), "before": before, "after": after})

    def _review(self, event: dict[str, Any]) -> None:
        use_case, phase = _REVIEW_KINDS[event["kind"]]
        data = event.get("data") or {}
        wake = data.get("wake") if data.get("wake") is not None else (event.get("refs") or {}).get("wake")
        key = (use_case, wake, data.get("run") if use_case == "adversary" else None)
        if wake is None:
            key = (use_case, round(float(event["ts"])), None)
        record = self.reviews.setdefault(key, {"use_case": use_case, "wake": wake, "t0": None, "t1": None})
        ts = float(event["ts"])
        if phase == "started":
            record["t0"] = ts if record["t0"] is None else min(record["t0"], ts)
            return
        record["t1"] = ts if record["t1"] is None else min(record["t1"], ts)
        if record["t0"] is None:
            latency = _num(data.get("latency_ms")) / 1000.0
            record["t0"] = ts - latency
        for field in ("decision", "reason_code", "findings", "forward", "packet_chars", "thread", "status", "attempt", "fallback", "issues",
                      "behavior_surface", "summary"):
            if data.get(field) is not None and record.get(field) is None:
                record[field] = data[field]
        for field in ("reason", "message"):  # the same text from another file may be longer
            if isinstance(data.get(field), str) and len(data[field]) > len(record.get(field) or ""):
                record[field] = data[field]

    def _mark(self, event: dict[str, Any]) -> None:
        data = event.get("data") or {}
        self.marks.append({"t": float(event["ts"]), "what": event["kind"][5:], "thread": data.get("thread") or self._thread(event),
                           "text": data.get("text") or data.get("message") or ""})

    def _approval(self, event: dict[str, Any]) -> None:
        data = event.get("data") or {}
        denied = data.get("denied") is True or data.get("decision") in {"deny", "decline"}
        key = str(data.get("request") or data.get("item") or event.get("cursor"))
        if event["kind"] == "approval.reviewed" or data.get("by") == "runtime":
            judged = self.judged.setdefault(key, {"t": float(event["ts"]), "thread": "", "denied": False})
            judged["thread"] = judged["thread"] or self._thread(event)
            judged["denied"] = judged["denied"] or denied
        if not denied:
            return
        known = self.blocked.setdefault(key, {"t": float(event["ts"]), "title": "", "by": ""})
        if data.get("command") and not known["title"]:
            known["title"] = _short(str(data["command"]), 90)
        if data.get("by") and not known["by"]:
            known["by"] = str(data["by"])

    _HANDLERS = {
        "thread.started": _thread_started, "thread.bound": _thread_bound, "subagent.spawned": _spawned, "subagent.wait": _wait,
        "usage.context": _context, "usage.thread": _usage, "turn.finished": _turn_finished,
        "item.started": _item_started, "item.finished": _item_finished, "coder.batch": _batch, "coder.distill": _distill,
        "context.compacted": _compacted, "approval.resolved": _approval, "approval.reviewed": _approval,
    }

    # ------------------------------------------------------------------ roles
    def _root(self, thread: str) -> str:
        seen = set()
        while thread not in seen:
            seen.add(thread)
            parent = (self.threads.get(thread) or {}).get("parent")
            if not parent:
                break
            thread = parent
        return thread

    def _own_role(self, thread: str) -> str:
        bound = self.bound.get(thread)
        role = {"coder": "coder", "revision_coder": "coder", "triage": "triage", "adversary": "adversary", "runtime": "supervisor",
                "completion_review": "reviewer", "completion": "reviewer", "adv_report_controller": "checker", "adv_report": "checker"}.get(bound or "")
        if role:
            return role
        bello = (self.threads.get(thread) or {}).get("bello_role")
        return {"coder": "coder", "revision_coder": "coder", "runtime": "supervisor", "completion_review": "reviewer",
                "completion": "reviewer", "adversary": "adversary"}.get(bello or "", "other")

    def roles(self) -> dict[str, dict[str, Any]]:
        """Every thread's role on the stats screens: its id, label and group."""

        out: dict[str, dict[str, Any]] = {}
        order = list(self.children) + [t for t in self.threads if (self.threads[t] or {}).get("parent") and t not in self.children]
        number = 0
        for thread in self.threads:
            info = self.threads[thread] or {}
            if info.get("parent"):
                continue
            role = self._own_role(thread)
            out[thread] = {"id": role, "label": ROLE_LABELS[role], "group": "coder" if role == "coder" else "checks", "model": info.get("model")}
        for thread in order:
            info = self.threads.get(thread) or {}
            root = self._root(thread)
            root_role = out.get(root, {}).get("id") or self._own_role(root)
            if root_role == "coder":
                number += 1
                out[thread] = {"id": f"sub{number}", "label": f"Subagent {number}", "group": "subagents", "model": info.get("model")}
            else:
                label = ROLE_LABELS.get(root_role, "Other")
                out[thread] = {"id": root_role + ".helper", "label": label + " helper", "group": "checks", "model": info.get("model")}
        return out

    # ------------------------------------------------------------------ the metrics
    def view(self, *, now: float, started: float | None, config: dict[str, Any] | None = None, ended: bool = False,
             accepted: bool | None = None, ledger: bool = False) -> dict[str, Any]:
        """Every number of the stats screens as of ``now`` (epoch seconds); times in it are seconds since ``started``.

        ``accepted``: whether a run that ended handed its work over (None: it did)."""

        config = config or {}
        switches = _switches(config)
        over = ended and accepted is not False
        key = (self.version, round(now), started, ended, over, tuple(sorted(switches.items())), ledger)
        if self._cache is not None and self._cache[0] == key:
            return self._cache[1]
        result = self._compute(now, started, switches, ended, over, ledger)
        self._cache = (key, result)
        return result

    def _compute(self, now: float, started: float | None, switches: dict[str, Any], ended: bool, over: bool, ledger: bool) -> dict[str, Any]:
        t0 = started if started is not None else min([r["t"] for r in self.requests] + [now])
        rel = lambda ts: round(max(0.0, ts - t0), 1)  # noqa: E731
        roles = self.roles()
        role_of = lambda thread: roles.get(thread) or {"id": "other", "label": "Other", "group": "checks", "model": None}  # noqa: E731
        reqs = sorted((r for r in self.requests if r["t"] <= now), key=lambda r: r["t"])
        # every request twice: ``w`` as it was paid, ``rw`` on the run's dearest model
        mix = self._model_mix(reqs, role_of, roles)
        w, unit = self._prices(reqs, mix, role_of, now)
        per: dict[str, list[dict[str, Any]]] = {}
        for r in reqs:
            per.setdefault(r["thread"], []).append(r)
        times = {thread: [r["t"] for r in rows] for thread, rows in per.items()}

        def context_at(thread: str, ts: float) -> float:
            rows = per.get(thread) or []
            index = bisect.bisect_right(times.get(thread) or [], ts) - 1
            return float(rows[index]["input"]) if index >= 0 else (float(rows[0]["input"]) if rows else 0.0)

        def later(thread: str, ts: float) -> int:
            stamps = times.get(thread) or []
            return len(stamps) - bisect.bisect_right(stamps, ts)

        # ---- spent
        usd_known = [r["usd"] for r in reqs if r["usd"] is not None]
        spent = {"weighted": sum(r["w"] for r in reqs), "raw": sum(r["input"] + r["out"] for r in reqs),
                 "read": sum(r["read"] for r in reqs), "write": sum(r["write"] for r in reqs), "fresh": sum(r["fresh"] for r in reqs),
                 "out": sum(r["out"] for r in reqs), "requests": len(reqs), "usd": round(sum(usd_known), 4) if usd_known else None}
        by_group = {group: {"weighted": 0.0, "n": 0} for group in GROUPS}
        by_role: dict[str, dict[str, Any]] = {}
        for r in reqs:
            role = role_of(r["thread"])
            by_group[role["group"]]["weighted"] += r["w"]
            by_group[role["group"]]["n"] += 1
            row = by_role.setdefault(role["id"], {"id": role["id"], "label": role["label"], "group": role["group"], "model": _model(role["model"]),
                                                  "n": 0, "input": 0, "read": 0, "write": 0, "out": 0, "weighted": 0.0, "usd": None})
            row["n"] += 1
            for field in ("input", "read", "write", "out"):
                row[field] += r[field]
            row["weighted"] += r["w"]
            if r["usd"] is not None:
                row["usd"] = (row["usd"] or 0.0) + r["usd"]

        workers = {thread for thread in self.threads if role_of(thread)["group"] in {"coder", "subagents"}}
        tools = sorted((tool for tool in self.tools.values() if tool["t"] <= now), key=lambda tool: tool["t"])

        # ---- Smart Execution: parallel batches (measured) and the polling turns a plain agent would have spent (derived)
        se_on = switches["async_tools"] is not False and (switches["async_tools"] is True or any(
            (self.threads.get(thread) or {}).get("async_tools") for thread in self.threads))
        held: list[dict[str, Any]] = []
        parallel_sec, batch_count = 0.0, 0
        if se_on:
            for batch in self.batches:
                if batch["t"] <= now:
                    parallel_sec += batch["sum"] - batch["max"]
                    batch_count += 1
            spans: dict[str, list[list[float]]] = {}
            for tool in tools:
                if tool["type"] == "commandExecution" and tool["dur"] > P["backgroundAfter"]:
                    spans.setdefault(tool["thread"], []).append([tool["t"], min(now, tool["t"] + tool["dur"])])
            for thread, intervals in spans.items():
                merged: list[list[float]] = []
                for start, end in sorted(intervals):
                    if merged and start <= merged[-1][1]:
                        merged[-1][1] = max(merged[-1][1], end)
                    else:
                        merged.append([start, end])
                for start, end in merged:
                    held.append({"t": start, "thread": thread, "dur": end - start, "kind": "command"})
            for wait in self.waits.values():
                if wait["t0"] > now:
                    continue
                end = min(now, wait["t1"] if wait["t1"] is not None else now)
                if end - wait["t0"] >= P["pollInterval"]:
                    held.append({"t": wait["t0"], "thread": wait["thread"], "dur": end - wait["t0"], "kind": "subagents"})
        held_events: list[tuple[float, float]] = []
        for wait in held:
            wait["polls"] = int(wait["dur"] // P["pollInterval"])
            context = context_at(wait["thread"], wait["t"])
            wait["weighted"] = poll_cost(context, wait["polls"], w)
            for poll in range(wait["polls"]):
                held_events.append((wait["t"] + (poll + 1) * P["pollInterval"], poll_cost(context + poll * P["pollMsg"], 1, w)))
        held.sort(key=lambda wait: wait["t"])
        se = {"on": se_on, "weighted": sum(wait["weighted"] for wait in held), "polls": sum(wait["polls"] for wait in held),
              "parallelSec": parallel_sec, "batches": batch_count, "longWaits": len(held),
              "lagSec": len(held) * P["pollInterval"] / 2.0,
              "waits": [{"t": rel(wait["t"]), "label": role_of(wait["thread"])["label"], "kind": wait["kind"], "dur": round(wait["dur"], 1),
                         "polls": wait["polls"], "weighted": wait["weighted"]} for wait in held]}

        # ---- cheap triage: each wake it closed is one full supervisor review not run (derived)
        reviews = [review for review in self.reviews.values() if review["t1"] is not None and review["t1"] <= now]
        triage_calls = [review for review in reviews if review["use_case"] == "triage"]
        noops = [review for review in triage_calls if review.get("decision") == "noop"]
        triage_reqs = [r for r in reqs if role_of(r["thread"])["id"] == "triage"]
        # (the structured-output self-test before the coder starts is a runtime wake too: it reviews nothing)
        work_from = min((r["t"] for r in reqs if role_of(r["thread"])["group"] != "checks"), default=None)
        full = [review for review in reviews if review["use_case"] == "runtime" and work_from is not None and review["t1"] >= work_from]
        full_cost = 0.0
        supervisor_reqs = [r for r in reqs if role_of(r["thread"])["id"] == "supervisor"]
        for review in full:
            full_cost += sum(r["rw"] for r in supervisor_reqs if review["t0"] - 1 <= r["t"] <= review["t1"] + 1)
        triage_cost = sum(r["w"] for r in triage_reqs)
        avg_full, avg_source = (full_cost / len(full), "measured") if full and full_cost else (0.0, "packet")
        if avg_source == "measured":
            gross = len(noops) * avg_full
        else:  # no full review ran yet: what the skipped packets would have cost the full supervisor to read
            gross = sum(_num(review.get("packet_chars")) / 4.0 * w["write"] for review in noops)
            avg_full = gross / len(noops) if noops else 0.0
        triage_on = switches["cheap_runtime"] is not False and switches["runtime"] is not False
        triage = {"on": triage_on, "calls": len(triage_calls), "noops": len(noops), "escalations": len(triage_calls) - len(noops),
                  "avgFull": avg_full, "avgSource": avg_source, "gross": gross, "cost": triage_cost,
                  "weighted": max(0.0, gross - triage_cost), "fullReviews": len(full)}
        triage_events = [(review["t1"], (avg_full if review.get("decision") == "noop" else 0.0)) for review in triage_calls]

        # ---- log distiller: measured when on; when off, what it would have cut, with every later re-send (estimate)
        distiller_on = switches["distiller"] is True or bool(self.distills)
        kinds: dict[str, dict[str, Any]] = {}
        distill_w, distill_cut = 0.0, 0.0
        distill_events: list[tuple[float, float]] = []
        if distiller_on:
            for cut in self.distills:
                if cut["t"] > now:
                    continue
                resends = later(cut["thread"], cut["t"])
                if not resends:
                    continue
                value = cut["cut"] * (w["write"] + w["read"] * max(0, resends - 1))
                distill_w += value
                distill_cut += cut["cut"]
                distill_events.append((cut["t"], value))
        else:
            for tool in tools:
                if tool["thread"] not in workers:
                    continue
                keep = P["keep"].get(tool["kind"], P["keep"]["other"])
                cut = tool["orig"] * (1.0 - keep)
                resends = later(tool["thread"], tool["t1"])
                if cut <= 0 or not resends:
                    continue
                value = cut * (w["write"] + w["read"] * max(0, resends - 1))
                distill_w += value
                distill_cut += cut
                row = kinds.setdefault(tool["kind"], {"kind": tool["kind"], "n": 0, "orig": 0.0, "cut": 0.0, "resends": 0, "weighted": 0.0, "keep": keep})
                row["n"] += 1
                row["orig"] += tool["orig"]
                row["cut"] += cut
                row["resends"] += resends
                row["weighted"] += value
        distiller = {"on": distiller_on, "weighted": distill_w, "cut": distill_cut,
                     "outputs": sum(1 for tool in tools if tool["thread"] in workers),
                     "kinds": sorted(kinds.values(), key=lambda row: -row["weighted"])}

        # ---- No Need For Context: measured when it ran; when off, the recorded context replayed with the threshold (estimate)
        nnc_on = switches["nnc"] is True or bool(self.compactions)
        nnc_rows: list[dict[str, Any]] = []
        nnc_w = 0.0
        nnc_events: list[tuple[float, float]] = []
        retain, summary = P["nnc"]["retain"], P["nnc"]["summaryOut"]
        if nnc_on:
            for done in self.compactions:
                if done["t"] > now:
                    continue
                cut = done["before"] - done["after"]
                saved = cut * w["read"] * later(done["thread"], done["t"])
                cost = done["before"] * w["read"] + summary * w["out"] + done["after"] * w["write"]
                nnc_w += saved - cost
                nnc_events.append((done["t"], saved - cost))
                nnc_rows.append({"label": role_of(done["thread"])["label"], "t": rel(done["t"]), "before": done["before"], "after": done["after"], "cost": cost})
        else:
            for thread, rows in per.items():
                if role_of(thread)["id"] == "supervisor":
                    continue  # never compacted
                threshold = _num((self.threads.get(thread) or {}).get("nnfc_threshold")) or P["nnc"]["threshold"]
                fired = None
                for r in rows:
                    if fired is None and r["input"] >= threshold:
                        fired = r
                    elif fired is not None:
                        nnc_w += (fired["input"] - (retain + summary)) * w["read"]
                if fired is not None:
                    cost = fired["input"] * w["read"] + summary * w["out"] + (retain + summary) * w["write"]
                    nnc_w -= cost
                    nnc_rows.append({"label": role_of(thread)["label"], "t": rel(fired["t"]), "before": fired["input"], "after": retain + summary, "cost": cost})
        coder_threads = [thread for thread in per if role_of(thread)["id"] == "coder"]
        coder_last = max((per[thread][-1] for thread in coder_threads), key=lambda r: r["t"], default=None)
        nnc = {"on": nnc_on, "weighted": max(0.0, nnc_w), "rows": nnc_rows, "coderCtx": coder_last["input"] if coder_last else 0,
               "threshold": P["nnc"]["threshold"]}

        # ---- the cache: a pause longer than its lifetime makes the next request write the whole context again
        rebuilt: list[dict[str, Any]] = []
        for thread in workers:
            rows = per.get(thread) or []
            for prev, r in zip(rows, rows[1:]):
                gap = r["t"] - prev["t"]
                if gap <= P["cacheTtl"] or r["read"] >= 0.5 * prev["input"]:
                    continue
                size = float(prev["input"])
                extra = size * (w["write"] - w["read"])
                rebuilt.append({"label": role_of(thread)["label"], "t": rel(r["t"]), "gap": round(gap, 1), "size": size, "extra": extra})
        rebuilt.sort(key=lambda row: row["t"])

        # ---- caught early: what the checks found, what fixing it cost, and what finding it later would have cost (estimate)
        early = self._early(now, reqs, per, tools, reviews, roles, context_at, over, ended, rel, w)

        # ---- how every role did, by what the roles after it found
        perf = self._performance(now, ended, reviews, role_of, early["rows"], rel)

        # ---- the time the checks added while the coder waited (measured)
        blocking: list[tuple[float, float]] = []
        for review in self.reviews.values():
            if review["use_case"] not in {"completion", "adversary", "adv_report"} or review["t0"] is None or review["t0"] > now:
                continue
            if review["t1"] is not None:
                blocking.append((review["t0"], min(now, review["t1"])))
            elif not ended:
                blocking.append((review["t0"], now))
        added, edge = 0.0, None
        for start, end in sorted(blocking):
            if edge is None or start > edge:
                added += max(0.0, end - start)
                edge = end
            elif end > edge:
                added += end - edge
                edge = end
        checks = {"weighted": by_group["checks"]["weighted"], "addedSec": round(added, 1)}

        # ---- the cheaper models: the requests at their own prices, next to the same ones on the dearest model (what cheap
        # triage saved holds its own model's price already)
        cheaper = [(r["t"], r["rw"] - r["w"]) for r in reqs if role_of(r["thread"])["id"] != "triage"]
        models = max(0.0, sum(value for _, value in cheaper))

        # ---- totals
        sources = [{"id": "models", "label": "Cheaper models", "v": models, "kind": "derived"}] if mix["models"] > 1 and models > 1e-9 else []
        sources += [{"id": "se", "label": "Smart Execution", "v": se["weighted"], "kind": "derived"},
                   {"id": "triage", "label": "Cheap triage", "v": triage["weighted"], "kind": "derived"}]
        if distiller_on:
            sources.append({"id": "distiller", "label": "Log distiller", "v": distiller["weighted"], "kind": "derived"})
        if nnc_on:
            sources.append({"id": "nnc", "label": "No Need For Context", "v": nnc["weighted"], "kind": "derived"})
        derived = sum(source["v"] for source in sources)
        sources.append({"id": "rework", "label": "Rework avoided", "v": early["mid"], "lo": early["low"], "hi": early["high"], "kind": "estimate"})
        saved_w = derived + early["mid"]
        baseline = spent["weighted"] + saved_w
        potential = []
        if not distiller_on:
            potential.append({"id": "distiller", "label": "Log distiller", "short": "Log distiller", "weighted": distiller["weighted"], "kind": "switch",
                              "quality": QUALITY["distiller"], "how": "bello --log-distiller"})
        for item in potential:
            item["pct"] = item["weighted"] / baseline if baseline else 0.0
            item["shown"] = item["weighted"] > 0 and item["pct"] >= P["show"]
        potential.sort(key=lambda item: -item["weighted"])

        # ---- the run over time, for the charts
        span = max(1.0, now - t0)
        bucket = next((step for step in SERIES_STEPS if span / step <= 40), SERIES_STEPS[-1])
        count = max(1, int(-(-span // bucket)))
        cells = [{"spent": 0.0, "saved": 0.0, "byG": {group: 0.0 for group in GROUPS}, "byBand": {}} for _ in range(count)]
        place = lambda ts: min(count - 1, max(0, int((ts - t0) // bucket)))  # noqa: E731
        bands: dict[str, dict[str, Any]] = {}
        for r in reqs:
            cell = cells[place(r["t"])]
            cell["spent"] += r["w"]
            role = role_of(r["thread"])
            cell["byG"][role["group"]] += r["w"]
            # a band of the spend chart: the coder, its subagents as one, and each check with its helpers
            key = role["group"] if role["group"] != "checks" else role["id"].split(".")[0]
            cell["byBand"][key] = cell["byBand"].get(key, 0.0) + r["w"]
            band = bands.setdefault(key, {"id": key, "label": "Subagents" if key == "subagents" else ROLE_LABELS.get(key, "Other"),
                                          "group": role["group"], "model": "", "models": set(), "n": 0, "weighted": 0.0})
            band["n"] += 1
            band["weighted"] += r["w"]
            band["models"].add(_model(role["model"]))
        for band in bands.values():
            names = sorted(name for name in band.pop("models") if name)
            band["model"] = names[0] if len(names) == 1 else ""
        # when each saver saved what its total says; one whose total is nothing has no moment either
        by_saver = {"models": cheaper, "se": held_events, "distiller": distill_events, "rework": early["events"],
                    "triage": triage_events + [(r["t"], -r["w"]) for r in triage_reqs] if triage["weighted"] else [],
                    "nnc": nnc_events if nnc["weighted"] else []}
        gains = held_events + distill_events + early["events"]
        if sources[0]["id"] == "models":
            gains += cheaper
        if triage["weighted"]:
            gains += by_saver["triage"]
        if nnc_on and nnc["weighted"]:
            gains += nnc_events
        gains = sorted(((min(now, ts), value) for ts, value in gains if value), key=lambda gain: gain[0])
        for ts, value in gains:
            cells[place(ts)]["saved"] += value
        # the same, saver by saver (the chart of the savers)
        saver_cells = {source["id"]: [0.0] * count for source in sources}
        for source in sources:
            for ts, value in by_saver[source["id"]]:
                saver_cells[source["id"]][place(min(now, ts))] += value
        saver_cum = {key: 0.0 for key in saver_cells}
        series, cum_actual, cum_base = [], 0.0, 0.0
        for index, cell in enumerate(cells):
            cum_actual += cell["spent"]
            cum_base += cell["spent"] + cell["saved"]
            for key in saver_cum:
                saver_cum[key] += saver_cells[key][index]
            series.append({"t": round(min(span, (index + 1) * bucket), 1), "spent": cell["spent"], "byG": cell["byG"], "byBand": cell["byBand"],
                           "cumActual": cum_actual, "cumBaseline": max(cum_actual, cum_base), "saved": {key: max(0.0, value) for key, value in saver_cum.items()}})
        for source in sources:  # each saver's curve ends at its total (a cost that came before its saving is not shown as a loss)
            key, end = source["id"], series[-1]["saved"][source["id"]] if series else 0.0
            for point in series:
                point["saved"][key] = point["saved"][key] * source["v"] / end if end > 0 else 0.0
            if series and end <= 0:
                series[-1]["saved"][key] = max(0.0, source["v"])

        input_all = sum(r["input"] for r in reqs)
        markers = [{"t": rel(mark["t"]), "label": "Coder declares the work ready", "kind": "ready"}
                   for mark in self.marks if mark["what"] == "ready" and mark["t"] <= now]
        early.pop("events")
        blocked = sorted(({"t": rel(item["t"]), "title": item["title"] or "a command", "by": item["by"]} for item in self.blocked.values()
                          if item["t"] <= now), key=lambda item: item["t"])
        early["blocked"] = len(blocked)
        unknown = sum(1 for ts in self.unknown_turns.values() if ts <= now)
        result = {
            "recorded": bool(reqs), "now": rel(now), "bucket": bucket, "P": {**P, "w": w}, "ended": ended,
            "unknownUsage": {"turns": unknown},
            "spent": spent, "byGroup": by_group, "byRole": sorted(by_role.values(), key=lambda row: -row["weighted"]),
            # (the coder first, then its subagents, then the checks from the dearest)
            "bands": sorted(bands.values(), key=lambda band: (GROUPS.index(band["group"]), -band["weighted"])),
            "se": se, "triage": triage, "distiller": distiller, "nnc": nnc, "early": early, "checks": checks, "mix": mix, "perf": perf,
            "unit": unit, "curve": _curve([(r["t"], r["w"]) for r in reqs], gains, t0, span), "stages": self._stages(now, rel),
            "saved": {"weighted": saved_w, "pct": saved_w / baseline if baseline else 0.0, "baseline": baseline, "derived": derived,
                      "estimated": early["mid"], "sources": sources},
            "time": {"parallelSec": round(se["parallelSec"], 1), "lagSec": se["lagSec"], "saved": round(se["parallelSec"] + se["lagSec"], 1),
                     "checksAdded": checks["addedSec"]},
            "potential": potential, "series": series, "markers": markers,
            "cacheHit": sum(r["read"] for r in reqs) / input_all if input_all else 0.0, "rebuilds": len(rebuilt), "rebuildRows": rebuilt, "blocked": blocked,
            "switches": switches,
        }
        if ledger:
            fix_tags = early.get("tags") or {}
            # ``out`` is None where the engine recorded no output for this request (it reports output once per turn);
            # ``outOf`` "turn" marks the request that carries its whole turn's output
            result["ledger"] = [{"t": rel(r["t"]), "role": role_of(r["thread"])["label"], "model": _model(role_of(r["thread"])["model"]),
                                 "input": r["input"], "read": r["read"], "write": r["write"], "fresh": r["fresh"],
                                 "out": None if r.get("outOf") == "none" else r["out"], "outOf": "turn" if r.get("outOf") == "turn" else "request",
                                 "weighted": r["w"], "usd": r["usd"], "tag": fix_tags.get(id(r), "")} for r in reqs[-LEDGER_ROWS:]][::-1]
        early.pop("tags", None)
        return result

    def _prices(self, reqs: list[dict[str, Any]], mix: dict[str, Any], role_of: Any, now: float) -> tuple[dict[str, float], float | None]:
        """Prices every request, and returns what a token of each kind weighs and what one unit of weight costs in dollars."""

        price = list_price(mix["ref"], reqs[-1]["t"] if reqs else now) if mix["rows"] else None
        if price is None:
            for r in reqs:
                r["w"] = r["rw"] = weight(r)
            return P["w"], None
        fresh, read, write, out = price
        unit = fresh / 1e6
        for r in reqs:
            r["w"] = (request_cost(role_of(r["thread"])["model"], r) or 0.0) / unit
            r["rw"] = (request_cost(mix["ref"], r) or 0.0) / unit
        return {"fresh": 1.0, "write": round(write / fresh, 6), "read": round(read / fresh, 6), "out": round(out / fresh, 6)}, unit

    def _performance(self, now: float, ended: bool, reviews: list[dict[str, Any]], role_of: Any, rows: list[dict[str, Any]], rel: Any) -> dict[str, Any]:
        """Every role's score (``score``) and the whole run's, by what the roles after it found.

        A role has a score once another one has checked its work: the review and the adversary check the coder, the
        review also what the runtime supervisor let through, the adversary the review, the findings checker the
        adversary's claims. Until then its score is None. Only the roles that took part are listed.

        * coder: good is what the review required and log2(1 + the steps the supervisor let through); missed, what the
          supervisor, the review and the adversary found; errors, a restart, work returned twice in a row, half a denied command;
        * supervisor: good is the problems it stopped in time and log2(1 + the steps it checked); missed (at half weight), what
          the review found; errors, half a remark it had to repeat;
        * completion review: good is what it found and every accept that held; missed, what the adversary found after it;
        * adversary: good is its confirmed claims; errors, its rejected ones and half the downgraded ones;
        * the run: good is what the review required, log2(1 + the steps let through) and log2(1 + the problems fixed);
          missed, the problems still open; errors, a restart and work returned twice in a row.
        """

        half = P["score"]["half"]
        # (the structured-output self-test before the coder starts is a runtime wake too: it reviews nothing)
        steps = [(review["t1"], review["use_case"], review) for review in reviews
                 if review["use_case"] != "triage" and "self-test" not in str(review.get("summary") or review.get("reason") or "").lower()]
        judged = [item for item in self.judged.values() if item["t"] <= now and (not item["thread"] or role_of(item["thread"])["group"] in {"coder", "subagents"})]
        steps += [(item["t"], "command", item) for item in judged]
        denied = sum(1 for item in judged if item["denied"])
        passed = len(judged) - denied
        required = stepped_in = restarts = timely = repeated = found = again = kept = rejected = downgraded = accepts = 0
        reviewed = attacked = verdicts = warned = returned = False
        last_review = ""
        for _, use_case, step in sorted(steps, key=lambda item: item[0]):
            decision = step.get("decision")
            if use_case == "runtime":
                if decision in {"intervene", "restart"}:
                    stepped_in += decision == "intervene"
                    restarts += decision == "restart"
                    timely, repeated, warned = timely + (not warned), repeated + warned, True
                elif decision == "noop":
                    passed, warned = passed + 1, False
            elif use_case == "completion" and decision in {"accept", "return", "restart"}:  # (a failed review says nothing)
                reviewed, warned, last_review = True, False, decision
                required = max(required, sum(1 for item in step.get("behavior_surface") or [] if item.get("status") == "required"))
                if decision == "accept":
                    accepts += 1
                else:
                    found += max(1, _num(step.get("issues")))
                    restarts += decision == "restart"
                    again += decision == "return" and returned
                returned = decision == "return"
            elif use_case == "adversary" and step.get("status") != "error":
                attacked, verdicts = True, verdicts or not step.get("findings")  # nothing claimed: nothing to wait for
            elif use_case == "adv_report" and step.get("status") != "error":
                # (the next return is about the adversary's findings, not the same ones again)
                attacked, verdicts, warned, returned = True, True, False, False
                counts = _verdicts(step)
                confirmed = 0 if step.get("forward") is False else counts.get("kept", len(_finding_titles(step.get("message") or "")))
                kept, rejected, downgraded = kept + confirmed, rejected + counts.get("rejected", 0), downgraded + counts.get("downgraded", 0)
                if confirmed:
                    accepts = 0  # what was accepted before did not hold

        # ---- what is going on at this moment
        running = {} if ended else {review["use_case"]: review["t0"] for review in sorted(self.reviews.values(), key=lambda review: review["t0"] or 0.0)
                                    if review["t0"] is not None and review["t0"] <= now and (review["t1"] is None or review["t1"] > now)}
        doing = "review" if "completion" in running else "adversary" if {"adversary", "adv_report"} & set(running) or (attacked and not verdicts and not ended) else "coder"
        bugs = [row for row in rows if row["kind"] != "false"]
        still = [row for row in bugs if row["outcome"] != "fixed"]
        left = sum(row["n"] for row in still)
        checked = reviewed or verdicts or kept > 0
        good = required + math.log2(1 + passed)
        roles = [{"id": "coder", "label": ROLE_LABELS["coder"], "bugs": len(bugs), "required": required, "passed": passed,
                  "restarts": restarts, "again": again, "denied": denied,
                  "by": {"supervisor": stepped_in, "reviewer": found, "adversary": kept},
                  "score": score(good, stepped_in + found + kept, restarts + again + half * denied) if checked else None}]
        if any(use_case in {"runtime", "command"} for _, use_case, _ in steps):
            roles.append({"id": "supervisor", "label": ROLE_LABELS["supervisor"], "stopped": timely + repeated + denied, "passed": passed, "slipped": found,
                          "score": score(timely + denied + math.log2(1 + passed), found, half * repeated, P["score"]["watch"]) if reviewed else None})
        if reviewed or "completion" in running:
            roles.append({"id": "reviewer", "label": ROLE_LABELS["reviewer"], "decision": last_review, "slipped": kept,
                          "since": rel(running["completion"]) if "completion" in running else None,
                          "score": score(found + accepts, kept) if reviewed and verdicts else None})
        if attacked or "adversary" in running:
            claims = kept + rejected + downgraded
            roles.append({"id": "adversary", "label": ROLE_LABELS["adversary"], "kept": kept, "claims": claims, "done": verdicts,
                          "since": rel(running["adversary"]) if "adversary" in running else None,
                          "score": score(kept, 0, rejected + half * downgraded) if claims else None})
        return {"checked": checked, "awake": checked or bool(stepped_in or restarts), "doing": doing, "roles": roles,
                "open": [row["title"] for row in still], "fixed": len(bugs) - len(still),
                "score": score(good + math.log2(1 + sum(row["n"] for row in bugs) - left), left, restarts + again) if checked else None}

    def _stages(self, now: float, rel: Any) -> list[dict[str, Any]]:
        """What the run was busy with, stretch by stretch: coding, each review, each adversary and the fixes after them."""

        marks: list[tuple[float, str]] = []
        for review in sorted((review for review in self.reviews.values() if review["t0"] is not None and review["t0"] <= now), key=lambda review: review["t0"]):
            done = review["t1"] is not None and review["t1"] <= now
            if review["use_case"] == "completion":
                marks.append((review["t0"], "Review"))
                if done and review.get("decision") in {"return", "restart"}:
                    marks.append((review["t1"], "Fixes"))
            elif review["use_case"] == "adversary":
                marks.append((review["t0"], "Adversary"))
            elif review["use_case"] == "adv_report" and done and review.get("forward") is not False:
                marks.append((review["t1"], "Fixes"))
        stages = [{"name": "Coding", "t": 0.0}]
        seen: dict[str, int] = {}
        for when, name in sorted(marks, key=lambda mark: mark[0]):
            if stages[-1]["name"].split(" ")[0] == name:
                continue  # a check that was run again goes on
            seen[name] = seen.get(name, 0) + 1
            stages.append({"name": name if seen[name] == 1 else f"{name} {seen[name]}", "t": rel(when)})
        return stages

    def _model_mix(self, reqs: list[dict[str, Any]], role_of: Any, roles: dict[str, dict[str, Any]]) -> dict[str, Any]:
        """The same tokens, priced twice: each request at its own model, and every request at the run's dearest model.

        A request is priced by itself, since a long prompt costs more per token. ``rows`` is empty when a model that was
        used has no known price; ``shown`` is false also when one model did everything.
        """

        names: dict[str, str] = {}
        unpriced: list[str] = []
        rows: dict[tuple[str, str], dict[str, Any]] = {}
        spent: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in reqs:
            role = role_of(r["thread"])
            model = price_key(role["model"])
            names.setdefault(model, _model(role["model"]))
            cost = request_cost(model, r)
            if cost is None:
                if names[model] not in unpriced:
                    unpriced.append(names[model])
                continue
            key = (role["id"], model)
            row = rows.setdefault(key, {"label": role["label"], "model": names[model], "n": 0, "usd": 0.0, "refUsd": 0.0})
            row["n"] += 1
            row["usd"] += cost
            spent.setdefault(key, []).append(r)
        mix = {"shown": False, "pct": 0.0, "usd": 0.0, "refUsd": 0.0, "ref": "", "rows": [], "unpriced": unpriced, "models": len(names),
               "asOf": AS_OF, "budget": self._efficient_budget(reqs, roles)}
        if unpriced or not rows:
            return mix
        totals = {model: sum(request_cost(model, r) or 0.0 for r in reqs) for model in names}
        ref = max(totals, key=lambda model: totals[model])
        for key, row in rows.items():
            row["refUsd"] = sum(request_cost(ref, r) or 0.0 for r in spent[key])
        usd = sum(row["usd"] for row in rows.values())
        pct = 1 - usd / totals[ref] if totals[ref] else 0.0
        mix.update(usd=usd, refUsd=totals[ref], ref=names[ref], pct=pct, shown=len(names) > 1 and pct >= 0.005,
                   rows=sorted(rows.values(), key=lambda row: -row["refUsd"]))
        return mix

    def _efficient_budget(self, reqs: list[dict[str, Any]], roles: dict[str, dict[str, Any]]) -> bool:
        """Whether the run's roles are those of the README's Efficient Budget, which was measured against raw GPT-5.6 Sol."""

        want = {"coder": "xhigh", "reviewer": "xhigh", "adversary": "xhigh", "supervisor": "high"}
        seen = set()
        for thread in {r["thread"] for r in reqs}:
            role = roles.get(thread) or {}
            if price_key(role.get("model")) != "gpt-5-6-luna":
                return False
            if role.get("id") in want:
                if (self.threads.get(thread) or {}).get("effort") != want[role["id"]]:
                    return False
                seen.add(role["id"])
        return {"coder", "reviewer", "adversary"} <= seen

    # ------------------------------------------------------------------ findings
    def _early(self, now: float, reqs: list[dict[str, Any]], per: dict[str, list[dict[str, Any]]], tools: list[dict[str, Any]],
               reviews: list[dict[str, Any]], roles: dict[str, dict[str, Any]], context_at: Any, over: bool, ended: bool, rel: Any,
               w: dict[str, float]) -> dict[str, Any]:
        role_id = lambda thread: (roles.get(thread) or {}).get("id")  # noqa: E731
        coder_reqs = [r for r in reqs if role_id(r["thread"]) == "coder"]
        ready = sorted(mark["t"] for mark in self.marks if mark["what"] == "ready" and mark["t"] <= now)
        accepts = sorted(review["t1"] for review in reviews if review["use_case"] == "completion" and review.get("decision") == "accept")
        after = lambda stamps, ts: next((stamp for stamp in stamps if stamp > ts), None)  # noqa: E731
        completion = [review for review in reviews if review["use_case"] == "completion"]
        reviewer_w = sum(r["rw"] for r in reqs if role_id(r["thread"]) == "reviewer")
        unfixed = "open" if ended else "fixing"
        review_w = reviewer_w / len(completion) if completion else 0.0

        # a cold restart after handoff: the task and the files involved, written to the cache again
        coder_first = min((rows[0] for thread, rows in per.items() if role_id(thread) == "coder"), key=lambda r: r["t"], default=None)
        base = float(coder_first["input"]) if coder_first else 0.0

        def rebuild(until: float) -> float:
            reads = [tool["orig"] for tool in tools if role_id(tool["thread"]) == "coder" and tool["kind"] == "read" and tool["t"] <= until]
            return (base + min(sum(reads[-8:]), P["filesCtxCap"])) * w["write"]

        rows: list[dict[str, Any]] = []
        tags: dict[int, str] = {}
        number = {"C": 0, "R": 0, "F": 0, "L": 0}

        def add(letter: str, **row: Any) -> dict[str, Any]:
            number[letter] += 1
            row["id"] = f"{letter}{number[letter]}"
            rows.append(row)
            return row

        # 1. the runtime supervisor stepped in mid-run
        quiet = sorted(review["t1"] for review in reviews if review["use_case"] in {"runtime", "triage"} and review.get("decision") == "noop")
        for review in sorted((r for r in reviews if r["use_case"] == "runtime" and r.get("decision") in {"intervene", "restart"}), key=lambda r: r["t1"]):
            found = review["t1"]
            thread = next((r["thread"] for r in reversed(coder_reqs) if r["t"] <= found), None) or (coder_reqs[0]["thread"] if coder_reqs else "")
            stop = min(stamp for stamp in (after(quiet, found), after(ready, found), now) if stamp is not None)
            window = [r for r in per.get(thread, []) if found < r["t"] <= stop]
            fix = window[: P["fixTurnsCap"]]
            if len(window) > len(fix):
                stop = window[len(fix)]["t"]  # the repair ends where the next request begins
            until = min(now, after(ready, found) or now)
            delta = max(0.0, context_at(thread, until) - context_at(thread, found))
            fix_end = fix[-1]["t"] if fix else found
            # the files the repair touched, and the later requests that worked on them again
            touched = {name for tool in tools if tool["thread"] == thread and found < tool["t"] <= stop for name in tool["files"]}
            dependent = []
            if touched:
                rows_of, stamps = per.get(thread, []), [r["t"] for r in per.get(thread, [])]
                seen: set[int] = set()
                for tool in tools:
                    if tool["thread"] != thread or not stop < tool["t"] <= until or not touched.intersection(tool["files"]):
                        continue
                    index = bisect.bisect_right(stamps, tool["t"]) - 1  # the request that made this call
                    if index >= 0 and rows_of[index]["t"] > stop and index not in seen:
                        seen.add(index)
                        dependent.append(rows_of[index])
            dependent_w = sum(r["rw"] for r in dependent)
            reload = len(fix) * delta * w["read"]
            fixed = over or after(ready, found) is not None or after(quiet, found) is not None
            row = add("C", n=1, t=found, by="supervisor", kind="redirect",
                      title=_short(review.get("reason") or review.get("message")) or "The supervisor redirected the coder",
                      note=_short(review.get("message"), 200) if review.get("reason") else "", outcome="fixed" if fixed else unfixed, counterfactual="readiness",
                      k=len(fix), fixW=sum(r["w"] for r in fix), fixR=sum(r["rw"] for r in fix), dS=delta, reload=reload,
                      depW=dependent_w, depN=len(dependent), rebuild=None,
                      low=reload + P["rework"]["low"] * dependent_w, mid=reload + P["rework"]["mid"] * dependent_w,
                      high=reload + P["rework"]["high"] * dependent_w, fixedAt=fix_end if fixed and fix else None)
            for r in fix:
                tags[id(r)] = "fix:" + row["id"]

        # 2. the completion review sent the work back
        for review in sorted((r for r in completion if r.get("decision") in {"return", "restart"}), key=lambda r: r["t1"]):
            found = review["t1"]
            next_ready = after(ready, found)
            fix = [r for r in coder_reqs if found < r["t"] <= (next_ready or now)]
            fixed = over or after(accepts, found) is not None
            cold = rebuild(found)
            row = add("R", n=max(1, _num(review.get("issues"))), t=found, by="reviewer", kind="return",
                      title=_short(review.get("reason") or review.get("message")) or "The completion review sent the work back",
                      note=_short(review.get("message"), 200) if review.get("reason") else "", outcome="fixed" if fixed else unfixed, counterfactual="handoff",
                      k=len(fix), fixW=sum(r["w"] for r in fix), fixR=sum(r["rw"] for r in fix), dS=0.0, reload=0.0,
                      depW=0.0, depN=0, rebuild=cold,
                      low=cold, mid=cold + 0.5 * review_w, high=cold + review_w, fixedAt=next_ready if fixed else None)
            for r in fix:
                tags[id(r)] = "fix:" + row["id"]

        # 3. the adversary's claims, as the findings checker sorted them
        reports = sorted((r for r in reviews if r["use_case"] == "adversary"), key=lambda r: r["t1"])
        false_rows: list[dict[str, Any]] = []
        for review in sorted((r for r in reviews if r["use_case"] == "adv_report"), key=lambda r: r["t1"]):
            counts = _verdicts(review)
            found_all = _findings(review.get("message") or "")
            titles = [finding["title"] for finding in found_all]
            kept = counts.get("kept", len(titles) if review.get("forward") is not False else 0) + counts.get("downgraded", 0)
            if review.get("forward") is False:
                kept = 0
            rejected = counts.get("rejected", 0)
            report = next((r for r in reversed(reports) if r["t1"] <= review["t1"]), None)
            found = report["t1"] if report else review["t1"]
            confirmed = review["t1"]
            next_ready = after(ready, confirmed)
            fix = [r for r in coder_reqs if confirmed < r["t"] <= (next_ready or now)] if kept else []
            fixed = over or after(accepts, confirmed) is not None
            cold = rebuild(found)
            share, again = (sum(r[field] for r in fix) / kept if kept else 0.0 for field in ("w", "rw"))
            ids = []
            for index in range(kept):
                row = add("F", n=1, t=found, confirmedAt=confirmed, by="adversary", kind="defect",
                          title=titles[index] if index < len(titles) else f"Adversary finding {index + 1} of {kept}",
                          points=found_all[index]["points"] if index < len(found_all) else [],
                          note="Confirmed by the findings checker." + ("" if fixed or ended else " The coder is fixing it now."),
                          outcome="fixed" if fixed else unfixed, counterfactual="handoff", k=len(fix), fixW=share, fixR=again, dS=0.0, reload=0.0,
                          depW=0.0, depN=0, rebuild=cold if index == 0 else 0.0,
                          # one cold restart and at most one more review cover every finding of the same report
                          low=cold if index == 0 else 0.0, mid=(cold + 0.5 * review_w) if index == 0 else 0.0,
                          high=(cold + review_w) if index == 0 else 0.0, fixedAt=next_ready if fixed else None)
                ids.append(row["id"])
            for r in fix:
                tags[id(r)] = "fix:" + "+".join(ids)
            for index in range(rejected):
                false_rows.append(add("L", n=1, t=found, rejectedAt=confirmed, by="adversary", kind="false",
                                      title=f"Adversary claim the findings checker rejected ({index + 1} of {rejected})" if rejected > 1
                                      else "Adversary claim the findings checker rejected",
                                      note="Not a defect: it never reached the coder.", outcome="rejected", counterfactual="repair",
                                      k=0, fixW=0.0, fixR=0.0, dS=0.0, reload=0.0, depW=0.0, depN=0, rebuild=None,
                                      low=0.0, mid=0.0, high=0.0, fixedAt=None))
        measured = [row["fixR"] for row in rows if row["kind"] != "false" and row["k"] and row["outcome"] == "fixed"]
        mean_fix = sum(measured) / len(measured) if measured else 0.0
        for row in false_rows:  # a rejected claim never reaches the coder: one repair cycle not spent
            row["low"], row["mid"], row["high"] = 0.5 * mean_fix, mean_fix, 1.5 * mean_fix
        rows.sort(key=lambda row: (row["t"], row["id"]))
        confirmed_rows = [row for row in rows if row["kind"] != "false"]
        events = [(row.get("confirmedAt") or row.get("rejectedAt") or row["t"], row["mid"]) for row in rows]
        by: dict[str, int] = {}
        for row in confirmed_rows:
            by[row["by"]] = by.get(row["by"], 0) + 1
        for row in rows:
            row["byLabel"] = BY_LABELS.get(row["by"], row["by"])
            row.setdefault("points", [])
            for field in ("t", "confirmedAt", "rejectedAt", "fixedAt"):
                if row.get(field) is not None:
                    row[field] = rel(row[field])
            del row["fixR"]  # (the repair on the run's dearest model: only for ``meanFix``)
        return {"low": sum(row["low"] for row in rows), "mid": sum(row["mid"] for row in rows), "high": sum(row["high"] for row in rows),
                "caught": len(confirmed_rows), "fixed": sum(1 for row in confirmed_rows if row["outcome"] == "fixed"),
                "falseFiltered": len(false_rows), "rows": rows, "meanFix": mean_fix,
                "by": [{"by": name, "label": BY_LABELS.get(name, name), "when": BY_WHEN.get(name, ""), "n": n} for name, n in by.items()],
                "events": events, "tags": tags}


def _curve(paid: list[tuple[float, float]], gains: list[tuple[float, float]], t0: float, span: float) -> list[list[float]]:
    """The card's chart: at every moment something was paid or saved, what had been paid by then and what it would have been
    without the savings. Moments closer than a pixel of the chart are one."""

    step = span / CURVE_STEPS
    cells: dict[int, list[float]] = {}
    for which, events in enumerate((paid, gains)):
        for ts, value in events:
            cell = cells.setdefault(max(0, int((ts - t0) / step)), [0.0, 0.0, 0.0])
            cell[which] += value
            cell[2] = max(cell[2], ts - t0)
    curve, actual, saved = [], 0.0, 0.0
    for _, cell in sorted(cells.items()):
        actual, saved = actual + cell[0], saved + cell[1]
        curve.append([round(max(0.0, cell[2]), 1), actual, max(actual, actual + saved)])
    return curve


def _verdicts(review: dict[str, Any]) -> dict[str, int]:
    """How the findings checker sorted a report, from its summary ("2 kept, 1 rejected", "11 findings kept", "Kept 11 findings")."""

    return {(name or first).lower(): int(value or last) for value, name, first, last in _COUNTS.findall(review.get("reason") or "")}


def _plain(text: str, limit: int = POINT_CHARS) -> str:
    """A line of a report as plain text: no Markdown marks, one space between words, cut at a word."""

    text = " ".join(text.replace("**", "").replace("`", "").split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"


def _findings(message: str) -> list[dict[str, Any]]:
    """The findings the checker passed on: the top-level items under "Findings requiring correction", each with the
    points written under it ("- Cause: …", "- Observed: …") as ``[label, text]``. A report cut short (the activity
    file keeps its first lines only) gives the titles and the points it still has."""

    if not message:
        return []
    start = re.search(r"^#+\s*Findings requiring correction.*$", message, re.M)
    body = message[start.end():] if start else message
    stop = re.search(r"^#+\s", body, re.M)
    if stop:
        body = body[:stop.start()]
    numbered = bool(_NUMBERED.search(body))
    found: list[dict[str, Any]] = []
    for line in body.splitlines():
        item = _ITEM.match(line) if numbered else re.match(r"^[-*]\s+(.+)$", line)
        if item:
            bold = re.match(r"\*\*(.+?)\*\*", item.group(1).strip())
            found.append({"title": _short(bold.group(1) if bold else item.group(1), 110), "points": []})
            continue
        if not found or not line.strip():
            continue
        points = found[-1]["points"]
        point = _POINT.match(line)
        if point:
            points.append([point.group(1).strip(), point.group(2).strip()])
        elif points and line.startswith("  "):  # a point that runs over several lines
            points[-1][1] += " " + line.strip()
    for finding in found:
        finding["points"] = [[label, _plain(text)] for label, text in finding["points"][:POINTS_PER_FINDING] if _plain(text)]
    return [finding for finding in found if finding["title"]]


def _finding_titles(message: str) -> list[str]:
    return [finding["title"] for finding in _findings(message)]


def _model(model: Any) -> str:
    return str(model).rsplit("/", 1)[-1] if isinstance(model, str) and model else ""


def _switches(config: dict[str, Any]) -> dict[str, Any]:
    """Which savers the run's configuration turns on or off (None: the configuration does not say)."""

    def enabled(value: Any) -> bool | None:
        if isinstance(value, bool):
            return value
        if isinstance(value, dict) and isinstance(value.get("enabled"), bool):
            return value["enabled"]
        return None

    nnc = config.get("no_need_for_context") if "no_need_for_context" in config else config.get("nnfc")
    return {"async_tools": enabled(config.get("async_tools")), "cheap_runtime": enabled(config.get("cheap_runtime")),
            "runtime": enabled(config.get("runtime_enabled")), "distiller": enabled(config.get("log_distiller")), "nnc": enabled(nnc)}
