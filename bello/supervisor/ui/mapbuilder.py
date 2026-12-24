"""Build the run map from UI events, deterministically and incrementally.

The builder owns the map model the page renders: agents and their state,
lanes, rows (nodes, phase headers, time gaps, restart dividers), edges, where
each agent is now and savings. Every change is also appended to an operation
log; the page applies the same operations, so it can resume from a cursor.

Rules follow DESIGN.md: the task is the root, the coder's actions form the
trunk (lane 1), subagents take lanes to the right (lane 2+), supervision has
the watch lane (lane 0). Titles come only from :mod:`supervisor.ui.labels`.

Every action is its own row. Rows that are key steps carry ``key: 1`` (see
:meth:`MapBuilder._is_key`): the page draws only those on the map and lists
every row in its terminal, so both come from the same data.

Every row also has a stable key (:meth:`MapBuilder._register_key`): the task,
an item's thread and id, a subagent's thread, a review's wake, or else the
byte position of the record that made the row. Descriptions from the run's
describer (``narration.jsonl``) are keyed to it, so they find their rows even
when these rules change; the page gets them in ``narr`` operations, apart
from the rows, and shows them only while its "Model descriptions" setting is on.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass, field
from typing import Any

from . import labels as L
from .timeline import LONG_COMMAND, Timeline

WATCH, CODER = 0, 1
MAX_SUB_LANES = 64
GAP_SECONDS = 180.0
READY_MARKER = "BELLO_READY_FOR_REVIEW"
TERMINAL = {"complete", "escalated", "stuck", "provider_failure", "exited"}
DELEGATION_TOOLS = {"spawn_agent", "send_message", "wait_agent", "close_agent",
                    "bello_spawn_agent", "bello_send_message", "bello_wait_agent", "bello_close_agent"}

ROLE_TEXT = {
    "coder": "Does the task. Splits work that can run in parallel off to subagents.",
    "revision": "Takes over the coder's work after the first review sends it back, with its own model.",
    "subagent": "A subagent its parent spawned for one piece of work. It has its own model and its own context.",
    "runtime": "Watches the coder live and steps in when something goes wrong. It starts with a fresh context on every wake.",
    "triage": "A cheap check before a runtime wake: it decides whether the full runtime is needed at all.",
    "completion": "Sleeps until the coder declares ready, then checks the work against the task. Read only, can run tests.",
    "adversary": "Sleeps until completion accepts, then tries to break the build in a separate copy.",
    "checker": ("Reads the adversary's raw report and the task. It keeps findings with a valid reproduction, rejects or "
                "downgrades the others and passes observations on word for word. Only what it sends reaches the coder."),
}
AGENT_ORDER = {"coder": 0, "revision": 1, "runtime": 50, "triage": 51, "completion": 52, "adversary": 53, "checker": 54}
# Supervision agents: their checks are diamonds on the watch lane and their own steps belong to the check.
REVIEWERS = {"runtime", "triage", "completion", "adversary", "checker"}
KIND_LABEL = {
    "task": "task", "read": "read", "search": "search", "list": "files", "web": "web", "write": "write",
    "exec": "command", "tool": "tool", "plan": "plan", "think": "message", "spawn": "spawn", "spawned": "start",
    "send": "message out", "recv": "message in", "nnfc": "context", "ready": "ready", "done": "done",
    "patch": "patch", "finish": "finish", "end": "end of the run",
    "user": "your input", "pause": "pause", "cleanup": "cleanup",
    "transport": "engine connection",
    "triage": "triage", "alert": "runtime", "review": "review", "attack": "attack", "check": "findings check",
    "approval": "approval",
    "deny": "denied", "error": "error", "restart": "restart", "goal": "goal", "report": "report",
    "revision": "revision coder", "partial": "not recorded", "unknown": "event", "phase": "phase", "gap": "time gap",
    "batch": "smart execution", "wcheck": "wake check", "billing": "billing switch",
}
# Kinds that are always key steps on the map. Others depend on what the row holds (``MapBuilder._is_key``).
KEY_KINDS = {"task", "spawn", "spawned", "ready", "done", "report", "triage", "review", "attack", "check", "deny", "error",
             "restart", "revision", "patch", "finish", "end", "batch", "billing"}
# Rows a time graph draws at the end of their span: a check's verdict comes when it ends.
CHECK_KINDS = {"triage", "alert", "review", "attack", "check"}
# Stages of the run as the graph's stepper names them, from the builder's phase names.
STAGES = {"Coding": "Coding", "Completion review": "Review", "Adversary": "Adversary", "Fixes": "Follow-up",
          "Follow-up": "Follow-up"}
WORKER_ROLES = {"coder", "revision", "subagent"}
# Tool steps that can run side by side (Smart Execution); messages and spawns do not.
TOOL_KINDS = {"exec", "read", "search", "list", "web", "write", "tool"}
# Deliveries from these senders are a supervisor's verdict reaching the coder.
KEY_DELIVERY_SOURCES = {"runtime", "completion", "adversary", "approval"}
# Bello's one reminder after a coder turn that ended without the readiness marker: how its text starts
# (controller.NO_MARKER_TURN_END_NUDGE), and its row on the map.
NO_MARKER_REMINDER = "Your last turn ended without the readiness marker."
REMINDER_TITLE = "Bello's reminder: finish with the readiness marker or continue"
REMINDER_TEXT = ("Bello reminded the coder once after a turn that ended without the readiness marker: finish with the "
                 "marker if the work is done, otherwise continue.")
# Pills of a reviewer's failed model call (``provider/*`` events and ``provider_failure_recovery``).
PROVIDER_PILLS = {"timed out, retrying", "no answer, retrying", "no answer, skipped", "no answer, gave up", "no answer",
                  "it timed out", "its turn failed", "rate limited", "not signed in", "an error", "failed",
                  "provider error, retrying", "provider error"}
SHORT_NAMES = {"coder": "Coder", "revision": "Revision", "runtime": "Runtime", "triage": "Triage",
               "completion": "Completion", "adversary": "Adversary", "checker": "Checker"}
DOC_KINDS = {"run.config", "run.journal", "run.health", "run.metrics", "run.final_report", "run.handoff", "run.phase",
             "narration.describe", "narration.status"}
WORDS_ING = {
    "Write": "Writing", "Read": "Reading", "Run": "Running", "Rerun": "Rerunning", "Search": "Searching",
    "Spawn": "Spawning", "Fetch": "Fetching", "Update": "Updating", "Use": "Using", "Compress": "Compressing",
    "Declare": "Declaring", "Get": "Getting", "Send": "Sending", "Start": "Starting", "List": "Listing",
    "Open": "Opening", "Delete": "Deleting", "View": "Viewing", "Edit": "Editing", "Ask": "Asking",
}


WORDS_PAST = {
    "Write": "Wrote", "Read": "Read", "Run": "Ran", "Rerun": "Reran", "Search": "Searched",
    "Spawn": "Spawned", "Fetch": "Fetched", "Update": "Updated", "Use": "Used", "Compress": "Compressed",
    "Declare": "Declared", "Get": "Got", "Send": "Sent", "Start": "Started", "List": "Listed",
    "Open": "Opened", "Delete": "Deleted", "View": "Viewed", "Edit": "Edited", "Ask": "Asked",
}


def _ing(title: str) -> str:
    first, _, rest = title.partition(" ")
    if first in WORDS_ING:
        return f"{WORDS_ING[first]} {rest}".strip()
    return title


def _past(title: str) -> str:
    """What an agent did, once the step is over ("Fetched example.org", not "Fetching example.org")."""

    first, _, rest = title.partition(" ")
    if first in WORDS_PAST:
        return f"{WORDS_PAST[first]} {rest}".strip()
    return title


def _minutes(seconds: float) -> str:
    minutes = int(round(seconds / 60.0))
    if minutes < 60:
        return f"{max(1, minutes)} min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if minutes else f"{hours} h"


def _kb(value: int | None) -> str:
    if value is None:
        return "?"
    if value < 1000:
        return f"{value} B"
    if value < 1_000_000:
        return f"{value / 1000:.1f} KB"
    return f"{value / 1_000_000:.1f} MB"


def _ktok(value: float | None) -> str:
    if value is None:
        return "?"
    return f"{value / 1000:.1f}k" if value >= 1000 else str(int(round(value)))


# Common test-runner summaries, read from the recorded output tail only. The
# specific formats come first; pytest's comma list is the fallback.
_TEST_PATTERNS = [
    (re.compile(r"Tests?:\s+([^\n]*?)(\d+) total"), "jest"),
    (re.compile(r"test result: \w+\. (\d+) passed; (\d+) failed"), "cargo"),
    (re.compile(r"# pass (\d+)\s*\n# fail (\d+)"), "tap"),
    (re.compile(r"ℹ pass (\d+)\s*\nℹ fail (\d+)"), "node"),
    (re.compile(r"(\d+) passing(?:.*?\n\s*(\d+) failing)?", re.S), "mocha"),
    (re.compile(r"Ran (\d+) tests? in [\d.]+s\s*\n+\s*(OK|FAILED \(([^)]*)\))"), "unittest"),
]
_PYTEST_PART = re.compile(r"(\d+) (passed|failed|errors?|skipped|deselected|xfailed|xpassed|warnings?|rerun)")
_PYTEST_TIME = re.compile(r"\s+in [\d.]+s\b.*$")


def _pytest_summary(output: str) -> tuple[int, int] | None:
    """pytest's last summary line: comma-separated counts in any order ("1 failed, 3 passed in 0.12s")."""

    for line in reversed(output.splitlines()):
        text = _PYTEST_TIME.sub("", line.strip().strip("=").strip())
        parts = [part.strip() for part in text.split(",")] if text else []
        matches = [_PYTEST_PART.fullmatch(part) for part in parts]
        if not parts or not all(matches):
            continue
        counts: dict[str, int] = {}
        for match in matches:
            word = match.group(2)
            word = "error" if word.startswith("error") else word
            counts[word] = counts.get(word, 0) + int(match.group(1))
        if "passed" not in counts and "failed" not in counts:
            continue
        passed = counts.get("passed", 0)
        return passed, passed + counts.get("failed", 0) + counts.get("error", 0)
    return None


def test_summary(output: str | None) -> tuple[int, int] | None:
    """Return (passed, total) when the output tail has a known test summary."""

    if not output:
        return None
    for pattern, kind in _TEST_PATTERNS:
        match = pattern.search(output)
        if not match:
            continue
        try:
            if kind == "jest":
                passed = re.search(r"(\d+) passed", match.group(1))
                if passed is None:
                    continue
                return int(passed.group(1)), int(match.group(2))
            if kind in {"tap", "node", "cargo"}:
                passed, failed = int(match.group(1)), int(match.group(2))
                return passed, passed + failed
            if kind == "mocha":
                passed, failed = int(match.group(1)), int(match.group(2) or 0)
                return passed, passed + failed
            if kind == "unittest":
                total = int(match.group(1))
                failed = sum(int(number) for number in re.findall(r"(?:failures|errors)=(\d+)", match.group(3) or ""))
                return max(total - failed, 0), total
        except (TypeError, ValueError):
            continue
    return _pytest_summary(output)


@dataclass
class Review:
    node: str
    use_case: str
    wake: int | None
    started: float
    finished: bool = False
    decision: str | None = None
    steps: int = 0
    diff: tuple[Any, ...] | None = None  # the workspace diff (Bello's trace) when the review started
    threads: list[str] = field(default_factory=list)  # the reviewer's threads bound while it ran


@dataclass
class ItemRef:
    node: str


@dataclass
class AgentState:
    id: str
    role: str
    name: str
    tag: str
    lane: int
    order: int = 0
    threads: list[str] = field(default_factory=list)
    model: str | None = None
    engine: str | None = None
    effort: str | None = None
    parent: str | None = None
    task: str | None = None
    task_label: str | None = None
    state: str = "idle"
    doing: str = ""
    ctx: int | None = None
    ctx_limit: int | None = None
    nodes: int = 0
    last_node: str | None = None
    closed: bool = False
    hidden: bool = False
    task_version: int = 0
    result_delivered: bool = False
    turn_active: bool = False
    short: str = ""
    subtitle: str = ""

    def wire(self) -> dict[str, Any]:
        return {"id": self.id, "role": self.role, "name": self.name, "short": self.short or self.name, "tag": self.tag,
                "subtitle": self.subtitle, "lane": self.lane,
                "order": self.order, "model": self.model, "engine": engine_name(self.engine, self.model), "effort": self.effort,
                "state": self.state, "doing": self.doing, "ctx": self.ctx, "ctxLimit": self.ctx_limit,
                "nodes": self.nodes, "closed": self.closed, "hidden": self.hidden, "parent": self.parent,
                "roleText": ROLE_TEXT.get(self.role, ""), "taskVersion": self.task_version}


class MapBuilder:
    def __init__(self, *, task_text: str | None = None, project_name: str = "", epoch: str | None = None):
        self.epoch = epoch or secrets.token_hex(6)
        self.task_text = task_text
        # The task was given as text in the command (bello "fix the login"), not as a file.
        self.task_from_command = False
        self.project_name = project_name
        self.ops: list[tuple[int, list[Any]]] = []
        self.cursor = -1
        self._pending: list[list[Any]] = []
        self._counted: set[str] = set()
        self._sent_last_ts: float | None = None
        self.run: dict[str, Any] = {
            "id": "", "project": project_name, "task": L.task_heading(task_text) if task_text else "",
            "status": "starting", "phase": "coder", "live": True, "started": None, "ended": None, "lastTs": None,
            "generation": 0, "restarts": 0, "goal": False, "nnfc": False, "nnfcThreshold": None, "version": None,
            "activity": False, "alive": None, "replay": None, "notes": [], "mode": None,
        }
        self.agents: dict[str, AgentState] = {}
        self.thread_agent: dict[str, str] = {}
        self.thread_roles: dict[str, str] = {}
        self.rows: list[str] = []
        self.nodes: dict[str, dict[str, Any]] = {}
        self.details: dict[str, dict[str, Any]] = {}
        self.edges: list[dict[str, Any]] = []
        self.edge_index: dict[str, list[dict[str, Any]]] = {}
        self.now: dict[str, dict[str, Any]] = {}
        self.item_nodes: dict[tuple[str, str], ItemRef] = {}
        self.reviews: dict[tuple[str, int | None], Review] = {}
        self.active_reviews: dict[str, Review] = {}
        self.last_review: dict[str, Review] = {}
        self.lane_owner: dict[int, str | None] = {}
        self.spawn_nodes: dict[str, tuple[str, float, int]] = {}  # parent agent -> (spawn node, ts, row)
        self.sub_start: dict[str, str] = {}
        self.sub_count = 0
        self.result_node: dict[str, str | None] = {}  # subagent -> its last node when it delivered its result
        self.plans_seen: set[tuple[str, int]] = set()  # (agent, generation) with a plan already on the map
        self.last_message: dict[str, str] = {}
        self.last_reasoning: dict[str, str] = {}
        self.unrecorded: dict[str, int] = {}
        self.unrecorded_total = 0
        self.pending_signal: list[tuple[str, str, str, float, str]] = []  # (from node, color, kind, ts, graph kind) for a coder node
        self.ready_node: str | None = None
        self.config: dict[str, Any] = {}
        self.phase: str | None = None
        self.last_row_ts: float | None = None
        self.counter = 0
        self.edge_counter = 0
        self.restart_keys: set[tuple[Any, ...]] = set()
        self.commands_seen: dict[str, set[str]] = {}
        self.savings = {"distiller_bytes": 0, "distiller_events": 0, "nnfc_tokens": 0, "nnfc_events": 0,
                        "triage_noops": 0, "triage_chars": 0, "triage_measured": 0}
        self.root: str | None = None
        self.done_node: str | None = None
        self.finalize_node: str | None = None  # "Review budget reached: finishing the run"
        self.end_node: str | None = None  # the end vertex: how and why the run ended
        self.end_detail: str | None = None  # Bello's result text (checkpoint detail, FINAL_REPORT's Result)
        self.finalize_kind: str | None = None  # "budget" or "review-off": Bello finished without a review
        self.stopped = False  # the controller is gone and the run did not reach an end
        self.coder_started = False
        self.diff_now: tuple[Any, ...] | None = None  # the workspace diff after the latest root-coder action
        self.diff_changed_at: float | None = None
        self.usage_seen = False
        self.rate_limits: dict[str, Any] | None = None
        self.health: dict[str, Any] = {}
        self.events_seen = 0
        self.snapshot_root: str | None = None
        self.pending_ready_seq: int | None = None
        self.seq_nodes: dict[int, str] = {}
        self.done_seq_nodes: dict[int, str] = {}  # the seq of an item's completed record (Bello's trace names it)
        self.distill_unattributed = 0
        self.wake_offsets: dict[str, int] = {}
        self.adversary_runs = 0
        self.unknown_thread_items: dict[str, int] = {}
        self.ready_seq: int | None = None
        self.approvals_by_command: list[tuple[str, ItemRef]] = []
        self.pending_jobs: dict[tuple[str, str], dict[str, Any]] = {}  # (thread, item) -> Smart Execution wait, before its row
        self.transport_node: str | None = None
        self.latest_restart: str | None = None  # the latest restart divider (HANDOFF.md belongs to it)
        self.reviewer_requests: dict[str, str] = {}  # request or item id -> the reviewer that asked
        self.row_index: dict[str, int] = {}
        self.thread_nnfc: dict[str, bool] = {}
        self.pending_restart: dict[str, Any] | None = None  # a restart Bello announced; drawn once the new coder starts
        self.pending_user_text: str | None = None  # typed text Bello hands to the coder (runtime supervision off)
        self.user_messages: list[tuple[str, str]] = []  # (text, row) of messages you sent the runtime
        self.paused_by: str | None = None
        self.metrics: dict[str, int] | None = None  # runtime trigger checks, from runtime_metrics.json
        self.last_failed_review: Review | None = None
        self.preserved_node: str | None = None
        self.denials_drawn: set[tuple[str, str | None]] = set()
        self.denial_reasons: list[str] = []
        self._fix_phase_pending = False
        # Stable row keys and the describer's texts keyed to them (see the module docstring).
        self.row_key: dict[str, str] = {}
        self.key_row: dict[str, str] = {}
        self._event: dict[str, Any] | None = None
        self.results_seen: dict[str, int] = {}
        self.run_ids: set[str] = set()
        self.meta_ts: float | None = None  # when the latest run.meta was written (fresh run or resume)
        self.narr_by: list[dict[str, Any]] = []
        self.narr_steps: dict[str, dict[str, Any]] = {}
        self.narr_agents: dict[str, dict[str, Any]] = {}
        self.narr_task: dict[str, Any] | None = None
        self.narr_info: dict[str, Any] = {}
        self._narr_waiting: list[dict[str, Any]] = []
        self.task_hash = hashlib.sha256((task_text or "").encode("utf-8")).hexdigest()[:16]
        # The run graph: what each agent did when (segments), its context over time, Bello's wake checks,
        # Smart Execution batches and the stages of the run.
        self.timeline = Timeline()
        self.segs_sent: dict[str, list[list[Any]]] = {}
        self.ctx_points: dict[str, list[list[Any]]] = {}
        self.ctx_sent: dict[str, int] = {}
        self.ticks: list[str] = []
        self.tick_counter = 0
        self.ticked: set[str] = set()
        self.review_list: list[Review] = []
        self.review_by_node: dict[str, Review] = {}
        self.reviews_dirty: set[str] = set()  # checks whose rows changed since the graph last saw them
        self.open_batch: dict[str, str] = {}  # agent -> its batch row while commands run side by side
        # agent -> {item: {"ts": queued at, "turn", "batch": the open batch it waits in}}: commands that wait for a
        # Smart Execution slot and have no row yet
        self.waiting_jobs: dict[str, dict[str, dict[str, Any]]] = {}
        self.row_turn: dict[str, Any] = {}  # tool row -> its turn (a batch holds one turn's calls)
        self.late_members: dict[tuple[str, str], str] = {}  # (thread, item) -> Bello's recorded batch, before the item's row
        # (thread, item) -> Bello's batch record that came before two of its calls had rows: tried again as they come
        self.pending_batch_records: dict[tuple[str, str], dict[str, Any]] = {}
        self.batch_items: dict[tuple[str, str], str] = {}  # (thread, item) -> batch row (from Bello's batch record)
        self.compacting: dict[str, str] = {}  # thread -> the compaction row under way (from its start mark)
        self.running_tools: dict[str, set[str]] = {}  # agent -> its tool rows still running
        # A reviewer's own actions (reads, commands, messages) are rows of their own for the terminal, while its
        # check keeps them folded in its details: (thread, item) -> (row, kind, label), check row -> its last row
        self.reviewer_items: dict[tuple[str, str], tuple[str, str | None, L.Label]] = {}
        self.reviewer_last: dict[str, str] = {}
        self.phase_rows: list[tuple[str, float | None]] = []
        self.visits_sent: list[list[Any]] | None = None
        self.roles_sent: dict[str, Any] | None = None
        self._ensure_agent("coder")

    # ------------------------------------------------------------------ ops
    def _op(self, op: list[Any]) -> None:
        self._pending.append(op)

    def flush(self) -> list[tuple[int, list[Any]]]:
        """Move pending operations into the log as one batch; return it."""

        if not self._pending:
            return []
        self.cursor += 1
        batch = (self.cursor, self._pending)
        self.ops.append(batch)
        self._pending = []
        if len(self.ops) > 20000:
            # Old batches are dropped; clients that far behind get a snapshot.
            self.ops = self.ops[-10000:]
        return [batch]

    def ops_since(self, cursor: int) -> list[tuple[int, list[Any]]] | None:
        if cursor >= self.cursor:
            return []
        if self.ops and cursor < self.ops[0][0] - 1:
            return None
        return [batch for batch in self.ops if batch[0] > cursor]

    # ------------------------------------------------------------------ agents
    def _ensure_agent(self, agent_id: str, **fields: Any) -> AgentState:
        agent = self.agents.get(agent_id)
        if agent is None:
            role = fields.pop("role", None) or agent_id
            names = {"coder": ("Coder", "CODER"), "revision": ("Revision coder", "REVISION"), "runtime": ("Runtime", "RUNTIME"),
                     "triage": ("Triage", "TRIAGE"), "completion": ("Completion", "COMPLETION"),
                     "adversary": ("Adversary", "ADVERSARY"), "checker": ("Findings checker", "CHECKER")}
            name, tag = names.get(agent_id, (fields.pop("name", agent_id), fields.pop("tag", agent_id.upper())))
            lane = fields.pop("lane", CODER if role in {"coder", "revision"} else WATCH)
            agent = AgentState(id=agent_id, role=role, name=name, tag=tag, lane=lane,
                               order=AGENT_ORDER.get(agent_id, 10 + len(self.agents)),
                               short=fields.pop("short", None) or SHORT_NAMES.get(agent_id, name))
            agent.state, agent.doing = self._initial_state(role)
            self.agents[agent_id] = agent
        for key, value in fields.items():
            if value is not None and hasattr(agent, key):
                setattr(agent, key, value)
        self._op(["agent", agent.wire()])
        return agent

    def _initial_state(self, role: str) -> tuple[str, str]:
        return {
            "coder": ("idle", "Starting"),
            "revision": ("sleeping", "Waits until a review sends the work back"),
            "runtime": ("idle", "Watching the coder"),
            "triage": ("idle", "Waiting for a trigger"),
            "completion": ("sleeping", "Sleeping until the coder declares ready"),
            "adversary": ("sleeping", "Sleeping until completion accepts"),
            "checker": ("sleeping", "Sleeping until the adversary reports"),
            "subagent": ("working", "Starting"),
        }.get(role, ("idle", ""))

    def _set_agent(self, agent_id: str, **fields: Any) -> None:
        agent = self.agents.get(agent_id)
        if agent is None:
            return
        changed = False
        for key, value in fields.items():
            if getattr(agent, key) != value:
                setattr(agent, key, value)
                changed = True
        if changed:
            self._op(["agent", agent.wire()])

    def _agent_for_thread(self, thread: str | None, event: dict[str, Any] | None = None) -> str | None:
        if not thread:
            return None
        known = self.thread_agent.get(thread)
        if known:
            return known
        role = self.thread_roles.get(thread)
        actor = (event or {}).get("actor") or {}
        if role in {"coder"} or thread == self.config.get("coder_thread_id"):
            return self._bind_thread(thread, "coder", actor)
        if role == "revision_coder":
            return self._bind_thread(thread, "revision", actor)
        if role in {"runtime"}:
            return self._bind_thread(thread, "runtime", actor)
        if role == "triage":
            return self._bind_thread(thread, "triage", actor)
        if role in {"completion_review", "completion"}:
            return self._bind_thread(thread, "completion", actor)
        if role == "adversary":
            return self._bind_thread(thread, "adversary", actor)
        if role in {"adv_report_controller", "adv_report"}:
            return self._bind_thread(thread, "checker", actor)
        parent = actor.get("parent") if actor else None
        if parent:
            parent_agent = self._agent_for_thread(parent)
            if parent_agent is not None:
                return self._create_subagent(thread, parent, parent_agent, actor, event)
        if (event or {}).get("role") == "coder":
            return self._bind_thread(thread, "coder", actor)
        return None

    def _bind_thread(self, thread: str, agent_id: str, actor: dict[str, Any] | None = None) -> str:
        self.thread_agent[thread] = agent_id
        pending = self.unknown_thread_items.pop(thread, 0)
        if pending and (agent_id in {"coder", "revision"} or agent_id.startswith("sub:")):
            self.unrecorded[agent_id] = self.unrecorded.get(agent_id, 0) + pending
            self.unrecorded_total += pending
        agent = self._ensure_agent(agent_id)
        if thread not in agent.threads:
            agent.threads.append(thread)
        if actor and agent_id in {"coder", "revision"}:
            model = actor.get("model")
            if model:
                self._set_agent(agent_id, model=model, engine=actor.get("engine") or L_engine(model),
                                effort=actor.get("effort") or agent.effort)
        return agent_id

    def _create_subagent(self, thread: str, parent_thread: str, parent_agent: str, actor: dict[str, Any],
                         event: dict[str, Any] | None) -> str:
        agent_id = f"sub:{thread}"
        parent_state = self.agents.get(parent_agent)
        parent_lane = parent_state.lane if parent_state else CODER
        lane = self._allocate_lane(max(parent_lane, CODER))
        model = actor.get("model")
        self.thread_agent[thread] = agent_id
        self.sub_count += 1
        number = self.sub_count
        self._ensure_agent(agent_id, role="subagent", name=L.subagent_name(number), tag=L.subagent_tag(number),
                           short=L.subagent_short(number), lane=lane,
                           parent=parent_agent, model=model, engine=actor.get("engine") or L_engine(model),
                           effort=actor.get("effort"), task_label="Task from the " + ("coder" if parent_agent in {"coder", "revision"} else self.agents[parent_agent].name.lower()))
        self.agents[agent_id].threads.append(thread)
        self.lane_owner[lane] = agent_id
        ts = (event or {}).get("ts") or self.run.get("lastTs") or 0.0
        # The parent's spawn node: one per burst of spawns.
        spawn_node = self._spawn_node(parent_agent, ts, child=thread)
        start = self._add_node(agent_id, "spawned", L.subagent_start_title(L.subagent_name(number)), ts, shape="ring",
                               status="ok", icon="spawned", details={"text": "Spawned by its parent, with its own model and an empty context.",
                                                                     "thread": thread, "parent_thread": parent_thread},
                               skey=f"spawned:{thread}", names=agent_id)
        if agent_id in self.narr_agents:
            self._op(["narr", {"agents": {agent_id: self.narr_agents[agent_id]}}])
        self.sub_start[agent_id] = start
        self._edge(spawn_node, start, "spawn", "subagent")
        if isinstance(ts, (int, float)):
            self.timeline.child(parent_agent, self.agents[parent_agent].role if parent_agent in self.agents else "coder",
                                agent_id, ts)
        node = self.nodes[spawn_node]
        count = self.details[spawn_node].setdefault("spawned", [])
        count.append(agent_id)
        self._update_node(spawn_node, t=L.spawn_title(len(count)).title)
        self._set_agent(agent_id, state="working", doing="Starting")
        return agent_id

    def _spawn_node(self, parent_agent: str, ts: float, *, child: str | None = None) -> str:
        existing = self.spawn_nodes.get(parent_agent)
        parent = self.agents.get(parent_agent)
        if existing is not None:
            node_id, spawned_at, row = existing
            if parent is not None and parent.last_node == node_id and ts - spawned_at < 120:
                return node_id
            if parent is not None and parent.last_node in self.sub_start.values() and ts - spawned_at < 120:
                return node_id
        if parent is not None:
            self._rehome(parent)
        lane = parent.lane if parent else CODER
        node_id = self._add_node(parent_agent, "spawn", L.spawn_title(1), ts, lane=lane, status="ok", icon="spawn",
                                 details={"text": "Split off work that can run in parallel."},
                                 skey=f"spawn:{child}" if child else None)
        self.spawn_nodes[parent_agent] = (node_id, ts, len(self.rows) - 1)
        return node_id

    def _folds_into_spawn(self, agent_id: str, ts: float | None) -> bool:
        spawn = self.spawn_nodes.get(agent_id)
        agent = self.agents.get(agent_id)
        if spawn is None or agent is None or ts is None:
            return False
        node_id, spawned_at, _row = spawn
        last = agent.last_node
        return ts - spawned_at <= 5.0 and (last == node_id or last in self.sub_start.values())

    def _allocate_lane(self, parent_lane: int) -> int:
        """The leftmost free lane right of the parent. A lane is free again once its subagent finished."""

        for lane in range(parent_lane + 1, parent_lane + 1 + MAX_SUB_LANES):
            if lane < 2:
                continue
            owner = self.lane_owner.get(lane)
            if owner is None or self.agents.get(owner) is None or self._sub_finished(self.agents[owner]):
                return lane
        return parent_lane + 1 + MAX_SUB_LANES

    def _sub_finished(self, agent: AgentState) -> bool:
        """Closed, or it delivered its result and has done nothing since."""

        if agent.closed:
            return True
        return agent.result_delivered and self.result_node.get(agent.id, "") == agent.last_node

    def _rehome(self, agent: AgentState) -> None:
        """A finished subagent that works again gets a lane of its own if another subagent took its lane."""

        if agent.role != "subagent" or self.lane_owner.get(agent.lane) == agent.id:
            return
        parent = self.agents.get(agent.parent or "")
        lane = self._allocate_lane(max(parent.lane if parent else CODER, CODER))
        self.lane_owner[lane] = agent.id
        self._set_agent(agent.id, lane=lane)

    # ------------------------------------------------------------------ rows
    def _new_id(self) -> str:
        self.counter += 1
        return f"n{self.counter}"

    def _before_row(self, ts: float | None, agent_id: str, kind: str) -> None:
        if ts is None or kind in {"phase", "gap"}:
            return
        if self.last_row_ts is not None and ts - self.last_row_ts >= GAP_SECONDS and self.rows:
            last = self.nodes[self.rows[-1]]
            if last.get("h") not in {"gap", "ph"}:
                self._insert_thin("gap", self._gap_text(ts - self.last_row_ts), self.last_row_ts)
        self.last_row_ts = ts if self.last_row_ts is None else max(self.last_row_ts, ts)

    def _gap_text(self, seconds: float) -> str:
        span = _minutes(seconds)
        if "completion" in self.active_reviews:
            return f"{span} waiting for completion review"
        if "adversary" in self.active_reviews:
            return f"{span} while the adversary attacks the build"
        if "checker" in self.active_reviews:
            return f"{span} while the adversary's report is checked"
        if "runtime" in self.active_reviews:
            return f"{span} waiting for the runtime check"
        coder = self.agents.get("coder")
        if coder and coder.last_node:
            node = self.nodes.get(coder.last_node, {})
            if node.get("st") == "run" and node.get("k") == "exec":
                return f"{span} while {node.get('t', 'a command').removeprefix('Run ').removeprefix('Rerun ')} ran"
        return f"{span} with no new steps"

    def _insert_thin(self, kind: str, text: str, ts: float | None) -> str:
        node_id = self._new_id()
        wire = {"id": node_id, "h": "ph" if kind == "phase" else "gap", "t": text, "t0": ts, "a": "", "l": 0, "k": kind}
        self.nodes[node_id] = wire
        self.details[node_id] = {"text": text}
        self.row_index[node_id] = len(self.rows)
        self.rows.append(node_id)
        self._op(["row", dict(wire)])
        return node_id

    def _set_phase(self, phase: str, ts: float | None) -> None:
        if self.phase == phase:
            return
        self.phase = phase
        self._insert_thin("phase", phase, ts)
        self.phase_rows.append((phase, ts))

    def _add_node(self, agent_id: str, kind: str, label: L.Label, ts: float | None, *, lane: int | None = None,
                  shape: str | None = None, status: str = "ok", icon: str | None = None, pills: list[Any] | None = None,
                  details: dict[str, Any] | None = None, t1: float | None = None, muted: bool = False,
                  denied: bool = False, color: str | None = None, partial: bool = False, wait_after: bool = False,
                  skey: str | None = None, names: str | None = None, graph: str | None = None,
                  rv: str | None = None) -> str:
        agent = self.agents.get(agent_id) if agent_id not in {"task", "bello", "system"} else None
        if agent is not None and lane is None:
            self._rehome(agent)
        if lane is None:
            lane = agent.lane if agent is not None else CODER
        if self.phase is None and kind not in {"task"} and self.root is not None:
            self._set_phase("Coding", ts)
        if getattr(self, "_fix_phase_pending", False) and agent_id in {"coder", "revision"} and lane != WATCH:
            self._fix_phase_pending = False
            self._set_phase(getattr(self, "_fix_phase_label", "Fixes"), ts)
        self._before_row(ts, agent_id, kind)
        node_id = self._new_id()
        if shape is None:
            shape = "diamond" if lane == WATCH else "dot"
        wire: dict[str, Any] = {"id": node_id, "a": agent_id, "l": lane, "k": kind, "i": icon or kind, "s": shape,
                                "t": label.title, "ts": label.source, "t0": ts, "t1": t1, "st": status, "p": pills or []}
        if muted:
            wire["muted"] = 1
        if denied:
            wire["dn"] = 1
        if color:
            wire["c"] = color
        if partial:
            wire["pr"] = 1
        if wait_after:
            wire["w"] = 1
        if agent is not None and agent.ctx is not None:
            wire["cx"] = agent.ctx
        if names:
            wire["ra"] = names  # the title names this agent ("Subagent 2 starts"): the page may use its new name
        if graph:
            wire["ga"] = graph  # the agent whose lane the run graph draws this row on (Bello's own rows)
        if rv:
            wire["rv"] = rv  # a reviewer's own action: the check it belongs to (its row id), or "-" for none
        self.nodes[node_id] = wire
        info = dict(details or {})
        info.setdefault("agent_model", agent.model if agent else None)
        info.setdefault("agent_effort", agent.effort if agent else None)
        info.setdefault("ctx", agent.ctx if agent else None)
        self.details[node_id] = info
        if self._is_key(wire, info):
            wire["key"] = 1
        self.row_index[node_id] = len(self.rows)
        self.rows.append(node_id)
        # A copy: the row changes in place later (``_update_node``), and the log must keep it as it was now.
        # A client that reads the log late (a slow stream, a replay at speed) would otherwise see a check's
        # outcome in the operation that started it.
        self._op(["row", dict(wire)])
        key = self._register_key(node_id, skey)
        if key in self.narr_steps:
            self._op(["narr", {"rows": {node_id: self.narr_steps[key]}}])
        if agent is not None:
            agent.nodes += 1
            self._counted.add(agent.id)
            agent.last_node = node_id
            unrecorded = self.unrecorded.pop(agent_id, 0)
            if unrecorded:
                info["unrecorded_before"] = unrecorded
            if agent.role in WORKER_ROLES and ts is not None and kind not in {"spawned", "recv"}:
                self.timeline.mark(agent_id, agent.role, ts)  # its own step (a result arriving is not)
                if kind == "exec":
                    self.timeline.command(agent_id, agent.role, node_id, ts, t1)
        return node_id

    def _index(self, node_id: str) -> int:
        return self.row_index[node_id]

    def _register_key(self, node_id: str, key: str | None) -> str:
        """Give a row its stable key: the one given, else the position of the record that made it.

        ``rec:<source>:<byte offset>`` stays the same for the same line of an append-only
        file. Two rows from one record get ``#2``, ``#3`` in the order they are made.
        """

        if not key:
            event = self._event or {}
            source, _, rest = str(event.get("cursor") or "").partition(":")
            offset = rest.partition(":")[0]
            if source and source != "doc" and offset.isdigit():
                # The record's time too: a resume starts some files (wakes, trace) over at offset 0.
                stamp = event.get("ts")
                key = f"rec:{source}:{offset}" + (f"@{int(round(stamp * 1000))}" if isinstance(stamp, (int, float)) else "")
            elif event.get("kind"):
                key = f"doc:{event['kind']}"
            else:
                key = f"row:{node_id}"
        base, number = key, 2
        while key in self.key_row:
            key = f"{base}#{number}"
            number += 1
        self.key_row[key] = node_id
        self.row_key[node_id] = key
        return key

    def _update_node(self, node_id: str, **patch: Any) -> None:
        node = self.nodes.get(node_id)
        if node is None:
            return
        changed = {key: value for key, value in patch.items() if node.get(key) != value}
        if not changed:
            return
        node.update(changed)
        if node.get("h") not in {"ph", "gap"}:
            key = 1 if self._is_key(node, self.details.get(node_id, {})) else 0
            if key != (node.get("key") or 0):
                node["key"] = key
                changed["key"] = key
        self._op(["upd", node_id, changed])
        if node_id in self.review_by_node:
            self.reviews_dirty.add(node_id)
        if "t1" in changed and node.get("k") == "exec":
            agent = self.agents.get(str(node.get("a") or ""))
            if agent is not None and agent.role in WORKER_ROLES:
                self.timeline.command(agent.id, agent.role, node_id, node.get("t0"), node.get("t1"), node.get("bt"))
                if node.get("t1") is not None:
                    self.timeline.mark(agent.id, agent.role, node["t1"])

    def _refresh_key(self, node_id: str) -> None:
        """Recheck a row's key flag after its details changed (a test summary or a trace arrived)."""

        node = self.nodes.get(node_id)
        if node is None or node.get("h") in {"ph", "gap"}:
            return
        key = 1 if self._is_key(node, self.details.get(node_id, {})) else 0
        if key != (node.get("key") or 0):
            node["key"] = key
            self._op(["upd", node_id, {"key": key}])

    def _is_key(self, node: dict[str, Any], info: dict[str, Any]) -> bool:
        """Whether a row is a key step, drawn on the map. Deterministic, from the row and its details.

        Key: the task, the coder's first plan, subagent spawns and starts, a subagent's result
        reaching its parent, test runs, every supervisor check (triage, runtime, completion
        review, adversary) except the runtime's start-up self-test, a supervisor's verdict
        delivered to the coder, readiness, errors, denials, restarts, the revision coder
        taking over, and the end of the run. Everything else (reads, edits, searches, other
        commands, tool calls, messages, plan updates, context compressions) is listed in the
        terminal only.
        """

        kind = node.get("k")
        if node.get("rv"):
            return False  # a reviewer's own read, command or message: its check is the key step
        if node.get("h") == "div" or kind in KEY_KINDS:
            return True
        if kind == "nnfc":
            return not node.get("muted")  # a compression that ran (the graph shows it glow); a skipped one is small
        if kind == "alert":
            return not info.get("self_test")
        if info.get("signal_in"):
            return True
        if kind == "recv":
            return bool(info.get("result_from") or info.get("from_user") or info.get("source") in KEY_DELIVERY_SOURCES)
        if kind == "plan":
            return bool(info.get("first_plan"))
        if kind == "user":
            return not info.get("quiet")
        if kind == "exec":
            return _is_test_run(info)
        return False

    def _edge(self, source: str | None, target: str | None, kind: str, color: str, graph: str | None = None) -> None:
        """``graph`` names the edge as the run graph draws it: spawn, result, ready, accept, ret, report,
        deliver, escalate, intervene, deny, finish, skipped, fail or trigger."""

        if not source or not target or source == target:
            return
        for existing in self.edge_index.get(source, []):
            if existing["to"] == target and existing["k"] == kind:
                return
        self.edge_counter += 1
        edge = {"id": f"e{self.edge_counter}", "f": source, "to": target, "k": kind, "c": color,
                "g": graph or {"spawn": "spawn", "result": "result", "join": "report", "trigger": "trigger"}.get(kind, "signal")}
        self.edges.append(edge)
        self.edge_index.setdefault(source, []).append(edge)
        self.edge_index.setdefault(target, []).append(edge)
        self._op(["edge", edge])

    # ------------------------------------------------------------------ apply
    def apply(self, events: list[dict[str, Any]]) -> None:
        for event in events:
            self.events_seen += 1
            ts = event.get("ts")
            if isinstance(ts, (int, float)) and event["kind"] not in DOC_KINDS:
                # Only recorded history starts the clock; documents have no time of their own.
                if self.run["started"] is None:
                    self.run["started"] = ts
                    self._op(["run", {"started": ts}])
                if self.run.get("lastTs") is None or ts > self.run["lastTs"]:
                    self.run["lastTs"] = ts
            self._event = event
            if self.root is None and event["kind"] not in DOC_KINDS | {"run.meta"}:
                self._ensure_root(ts)
            if self.pending_restart is not None and not self.run.get("activity") and isinstance(event.get("gen"), int) \
                    and event["gen"] >= (self.pending_restart["generation"] or 0) and event["kind"] not in DOC_KINDS:
                self._restart_happened(event["gen"], ts)  # older runs: a record of the new generation
            handler = getattr(self, "_on_" + event["kind"].replace(".", "_"), None)
            if handler is None and event["kind"].startswith("controller."):
                handler = self._on_controller
            if handler is None and event["kind"].startswith("log."):
                handler = self._on_log
            if handler is not None:
                active = dict(self.active_reviews) if self.active_reviews else None
                handler(event)
                if active:
                    for agent_id, review in active.items():
                        if self.active_reviews.get(agent_id) is not review:
                            self._fold_answer(review)
        self._event = None
        if self.end_node is not None and events:
            # What the end says can depend on records read after it (a document read before the history).
            status = self.run.get("status")
            self._show_end(None, status=status if status in TERMINAL else None)
        self._refresh_now()
        self._sync_graph()
        for agent_id in sorted(self._counted):
            agent = self.agents.get(agent_id)
            if agent is not None:
                self._op(["agent", agent.wire()])
        self._counted.clear()
        if self.run.get("lastTs") != self._sent_last_ts:
            self._sent_last_ts = self.run.get("lastTs")
            self._op(["run", {"lastTs": self._sent_last_ts}])

    def set_task_text(self, task_text: str, *, from_command: bool = False) -> None:
        """The task, once it is known: a task given as text is written after the map started."""
        self.task_text = task_text
        self.task_from_command = from_command
        self.task_hash = hashlib.sha256(task_text.encode("utf-8")).hexdigest()[:16]
        self.run["task"] = L.task_heading(task_text)
        self._op(["run", {"task": self.run["task"]}])

    def _ensure_root(self, ts: float | None) -> None:
        if self.root is not None:
            return
        label = L.task_title(self.task_text, fallback=self.config.get("task_path") or None)
        self.root = self._add_node("task", "task", label, ts, lane=CODER, shape="bigring", status="ok", icon="task",
                                   details={"text": "The run starts from the task. Every action below grows from this node.",
                                            "task": (self.task_text or "")[:4000]}, skey="task")
        self._set_phase("Coding", ts)

    # --- run documents
    def _on_run_meta(self, event: dict[str, Any]) -> None:
        data = event["data"]
        self.run.update({"id": data.get("run_id") or self.run["id"], "version": data.get("bello_version"),
                         "activity": True, "mode": data.get("mode")})
        if data.get("run_id"):
            self.run_ids.add(str(data["run_id"]))
            waiting, self._narr_waiting = self._narr_waiting, []
            for held in waiting:  # those of other runs wait again
                getattr(self, "_on_" + held["kind"].replace(".", "_"))(held)
        self.meta_ts = event.get("ts")
        if "pid" in data:
            self.run["pid"] = data.get("pid")
        self.run["notes"] = [note for note in self.run["notes"] if not note.startswith("Recorded by an older")]
        self._op(["run", {key: self.run[key] for key in ("id", "version", "activity", "mode", "notes")}])
        if data.get("mode") in {"resume", "restored"}:
            # A new controller continues the run: its end (and patch) are still to come.
            if self.stopped and self.end_node is not None:
                # The stop was not the end: it stays where it happened, as a divider.
                self._update_node(self.end_node, h="div", k="stop", i="stop", c=None,
                                  t="Bello stopped here; no outcome was recorded", ts="template:stopped-here")
            self.end_node = self.done_node = self.finalize_node = None
            self.finalize_kind = self.end_detail = None
            self.stopped = False
        if data.get("mode") in {"resume", "restored"} and self.root is not None:
            label = L.Label("Resumed" if data.get("mode") == "resume" else "Restored after a crash", "template:resume")
            node = self._add_node("system", "restart", label, event["ts"], lane=CODER, status="info", icon="restart",
                                  details={"text": "A new Bello controller continued this run."})
            self._update_node(node, h="div")

    def _on_run_config(self, event: dict[str, Any]) -> None:
        data = event["data"]
        self.config = {**self.config, **{k: v for k, v in data.items() if v is not None}}
        roles = data.get("roles") or {}
        coder = roles.get("coder") or {}
        agent = self.agents["coder"]
        self._set_agent("coder", model=agent.model or coder.get("model"), engine=agent.engine or L_engine(coder.get("model")),
                        effort=agent.effort or coder.get("effort"))
        nnfc = data.get("nnfc") or {}
        threshold = nnfc.get("threshold") if nnfc.get("enabled") else None
        if threshold:
            for agent_id in ("coder", "revision"):
                if agent_id in self.agents:
                    self._set_agent(agent_id, ctx_limit=threshold)

        def reviewer(agent_id: str, role: dict[str, Any]) -> None:
            # The config names the configured model; a thread record already seen names the one that ran.
            known = self.agents.get(agent_id)
            model = (known.model if known else None) or role.get("model")
            self._ensure_agent(agent_id, model=model, engine=(known.engine if known else None) or L_engine(model),
                               effort=(known.effort if known else None) or role.get("effort"))

        if data.get("runtime_enabled") is not False:
            reviewer("runtime", roles.get("runtime") or {})
            if data.get("cheap_runtime"):
                self._ensure_agent("triage")
        if data.get("completion_review_enabled") is not False:
            reviewer("completion", roles.get("completion") or {})
        if data.get("adversary") or (data.get("max_adversary_runs") or 0) > 0:
            adversary = roles.get("adversary") or {}
            reviewer("adversary", adversary)
            # The checker runs on the completion model, or on the adversary's when completion review is off.
            reviewer("checker", (roles.get("completion") or {}) if data.get("completion_review_enabled") is not False else adversary)
        status = data.get("status") or self.run["status"]
        update = {"status": status, "generation": data.get("generation") or 0, "restarts": data.get("restart_count") or 0,
                  "goal": bool(data.get("goal")), "nnfc": bool(nnfc.get("enabled")), "nnfcThreshold": threshold,
                  "live": status not in TERMINAL}
        if self.project_name and not self.run.get("project"):
            update["project"] = self.project_name
        if status in TERMINAL and self.run.get("ended") is None:
            update["ended"] = self.run.get("lastTs")
        elif status not in TERMINAL and self.run.get("ended") is not None:
            update["ended"] = None  # the folder holds a new run now (a resume after the end)
        self.run.update(update)
        self._op(["run", update])
        self._push_savings()  # which savings are off comes from the config
        if status in TERMINAL:
            self._finish_run(status, event.get("ts"))

    def _finish_run(self, status: str, ts: float | None) -> None:
        for agent in list(self.agents.values()):
            if agent.role == "subagent" and not agent.closed:
                self._set_agent(agent.id, closed=True, state="closed",
                                doing="Delivered its result" if agent.result_delivered else "Ended with the run")
        self._show_end(ts, status=status)
        started = self.coder_started
        coder = self.agents.get("coder")
        if coder:
            done_text = f"Finished: {L.status_words(status)}" if started else "Did not start: the run ended before the coder started"
            if status == "complete":
                done_text = "Done"
                for node_id in reversed(self.rows):
                    node = self.nodes[node_id]
                    if node.get("a") in {"coder", "revision"} and node.get("k") == "exec":
                        passing = [p[0] for p in node.get("p", []) if p[1] == "ok" and "pass" in p[0]]
                        if passing:
                            done_text = f"Done: {passing[0].replace('checks pass', 'checks pass')}"
                            if passing[0][0].isdigit():
                                done_text = f"Done: {passing[0].replace(' pass', ' tests pass')}"
                        break
            self._set_agent("coder", state="closed" if status != "complete" else "done", doing=done_text)
        checks = {use_case: sum(1 for (case, _wake), review in self.reviews.items() if case == use_case
                                and not self.details.get(review.node, {}).get("self_test")) for use_case in ("runtime", "triage")}
        for agent_id in ("runtime", "triage", "completion", "adversary", "checker", "revision"):
            if agent_id in self.agents and self.agents[agent_id].state not in {"done"}:
                agent = self.agents[agent_id]
                doing = agent.doing
                if not started:
                    doing = "Did not run: the run ended before the coder started"
                elif agent_id == "runtime":
                    woke = checks["runtime"]
                    doing = "Watched until the end; it never needed to wake" if not woke else f"Watched until the end; woke {L.plural(woke, 'time')}"
                elif agent_id == "triage":
                    doing = f"Done: {L.plural(checks['triage'], 'check')}" if checks["triage"] else "Did not run"
                elif agent_id == "completion" and agent.state == "sleeping" and "Sleeping" in doing:
                    doing = "Did not run"
                elif agent_id in {"adversary", "checker"} and "Sleeping" in doing:
                    doing = "Did not run"
                self._set_agent(agent_id, state="closed", doing=doing)

    def note_stopped(self, ts: float | None = None) -> None:
        """The run's controller is gone and the run never reached an end Bello recorded.

        Called by the engine when the process named in ``run.meta`` no longer exists. Bello
        writes nothing when it is stopped with Ctrl+C or killed, or when its watchdog gives up,
        so the end vertex says only that it stopped. A later ``run.meta`` (resume) starts over.
        """

        if self.run.get("status") in TERMINAL or self.stopped:
            return
        self.stopped = True
        self._show_end(ts if ts is not None else self.run.get("lastTs"), status=None)
        for agent in list(self.agents.values()):
            if agent.state in {"working", "waiting", "idle"} and not agent.closed:
                self._set_agent(agent.id, state="closed", doing="Stopped with the run")

    def _show_end(self, ts: float | None, *, status: str | None) -> None:
        """The end vertex: always one when the run ended, titled with how and why (G8)."""

        if status not in TERMINAL and not self.stopped:
            return
        if self.root is None:
            self._ensure_root(ts)
        change = self._unreviewed_change() if status == "complete" else None
        if status is None:
            label = L.stopped_title()
        else:
            completion = self.last_review.get("completion")
            accepted = completion is not None and completion.decision == "accept" and not self._unreviewed_ready()
            label = L.end_title(status, self.end_detail, finalize=self.finalize_kind, unreviewed=change is not None,
                                restarts=self.run.get("restarts"), accepted=accepted)
        color, state, icon = {"complete": ("completion", "ok", "done"), "escalated": ("warn", "fail", "error"),
                              "stuck": ("fail", "fail", "error"), "provider_failure": ("fail", "fail", "error"),
                              "exited": ("muted", "info", "done")}.get(str(status), ("muted", "info", "stop"))
        details = {"text": _end_text(status, self.finalize_kind, change, self.run.get("started")), "end_detail": self.end_detail,
                   "status": status, "unreviewed": change}
        if self.end_node is None:
            # A stop gets a key of its own: a later resume can still end the run, and that end is "run-end".
            key = f"run-stopped:{int(round((self.meta_ts or 0) * 1000))}" if status is None else "run-end"
            self.end_node = self._add_node("bello", "end", label, ts, lane=CODER, shape="big", status=state, icon=icon,
                                           color=color, details=details, skey=key)
            if self.finalize_node is not None and self.finalize_node in self.nodes:
                # Bello's finish without (another) review is what led to the end.
                self._edge(self.finalize_node, self.end_node, "signal", "muted",
                           "skipped" if self.finalize_kind == "budget" else "finish")
            checker = self.last_review.get("checker")
            if checker is not None and checker.decision == "error":
                self._edge(checker.node, self.end_node, "signal", "fail", "fail")  # the failed check ended the run
        else:
            self._update_node(self.end_node, t=label.title, ts=label.source, st=state, i=icon, c=color)
            self.details[self.end_node].update(details)

    def _unreviewed_change(self) -> dict[str, Any] | None:
        """The coder's first change after the last review that looked at its work, if any.

        A review sees the work as it was when it started: completion review in its own copy,
        the adversary in a throw-away copy. A change is a file write by the coder or one of its
        subagents, or (Bello's trace of the root coder's actions) a workspace diff that differs
        from the one the review started from. Without any review, every change is unreviewed.
        """

        reviews = [review for review in (self.last_review.get("completion"), self.last_review.get("adversary"))
                   if review is not None and review.node in self.nodes]
        if not reviews:
            return None  # no review on the map to compare with (review off says so on its own; older records may lack it)
        last = max(reviews, key=lambda review: self.row_index[review.node])
        start = self.row_index[last.node]
        # Bello's trace sees the root coder's actions as the workspace diff; it decides for them.
        traced = last is not None and last.diff is not None and self.diff_now is not None
        for node_id in self.rows[start + 1:]:
            node = self.nodes[node_id]
            agent = str(node.get("a") or "")
            if node.get("k") != "write" or not (agent in {"coder", "revision"} or agent.startswith("sub:")):
                continue
            if traced and agent in {"coder", "revision"}:
                continue
            info = self.details.get(node_id, {})
            files = info.get("files") or []
            if files and not any(self._in_workspace(path, info.get("cwd")) for path in files):
                continue  # a scratch file outside the project (a probe in /tmp)
            return {"ts": node.get("t0"), "node": node_id, "review": last.node, "review_kind": last.use_case, "how": "write"}
        if traced and self.diff_now != last.diff:
            return {"ts": self.diff_changed_at, "node": None, "review": last.node, "review_kind": last.use_case, "how": "diff"}
        return None

    def _in_workspace(self, path: str, cwd: str | None) -> bool:
        """Whether a written path is in the coder's copy of the project (not a scratch file elsewhere)."""

        text = str(path or "").replace("\\", "/")
        if not text.startswith(("/", "~")):
            text = (str(cwd).rstrip("/") + "/" + text) if cwd else text
            if not text.startswith("/"):
                return True
        roots = [root.rstrip("/") + "/" for root in (self.snapshot_root, self.config.get("project_root")) if root]
        return any(text.startswith(root) for root in roots) or "/workspace/" in text

    def _note_diff(self, trace: dict[str, Any] | None, ts: float | None) -> None:
        """Bello's trace of a root-coder action: the size of the workspace diff after it."""

        if not trace:
            return
        stats = tuple(trace.get(key) for key in ("changed_files_count", "changed_lines", "diff_additions", "diff_deletions"))
        if all(value is None for value in stats):
            return
        if stats != self.diff_now:
            self.diff_now = stats
            self.diff_changed_at = ts

    def _on_run_phase(self, event: dict[str, Any]) -> None:
        data = event["data"]
        phase = data.get("phase")
        if phase:
            self.run["phase"] = phase
            self._op(["run", {"phase": phase}])
        if phase != "terminal":
            self.end_detail = None
        elif data.get("detail"):
            # Bello's result text: why the run ended (the same words as FINAL_REPORT's Result line). A resume
            # keeps the last run's checkpoint, so only config.json's status says this run ended.
            self.end_detail = data["detail"]
            if self.run.get("status") in TERMINAL:
                self._show_end(event.get("ts"), status=self.run["status"])

    def _on_run_health(self, event: dict[str, Any]) -> None:
        self.health = event["data"]

    def _on_run_snapshot(self, event: dict[str, Any]) -> None:
        self.snapshot_root = event["data"].get("snapshot_root")

    def _on_run_patch_applied(self, event: dict[str, Any]) -> None:
        data = event["data"]
        if self.done_node is not None:
            return
        paths = data.get("paths") or []
        total = data.get("paths_total") or len(paths)
        label = L.done_title(data.get("applied"), total)
        completion = self.last_review.get("completion")
        checker = self.last_review.get("checker")
        if data.get("applied"):
            text = f"Bello applied the coder's changes from its workspace copy to the project: {L.plural(total, 'path')}."
        else:
            text = "The coder's workspace copy had no changes for the project, so Bello applied nothing."
        if self.finalize_kind == "review-off":
            text += " Review is off for this run, so they are left for you to check."
        elif self.finalize_kind == "budget":
            text += " The review budget was used up, so this was done without another review."
        elif completion is not None and completion.decision == "accept":
            text += " A completion review accepted the work."
        self.done_node = self._add_node("bello", "patch", label, event["ts"], lane=CODER, status="ok", icon="done",
                                        color="completion", skey="patch", details={
                                            "text": text, "files": paths, "files_total": data.get("paths_total"),
                                            "patch_bytes": data.get("patch_bytes")})
        if self.finalize_node is not None:
            pass  # Bello's own finish row is right above, on the same lane
        elif checker and checker.decision == "none" and (completion is None or self._index(checker.node) > self._index(completion.node)):
            # The checker found nothing for the coder: the accept stands and the run ends from there.
            self._edge(checker.node, self.done_node, "signal", "adversary", "finish")
        elif completion and completion.decision in {"accept", None}:
            self._edge(completion.node, self.done_node, "signal", "completion", "finish")
        elif self.last_review.get("adversary"):
            self._edge(self.last_review["adversary"].node, self.done_node, "signal", "completion", "finish")

    # --- threads and turns
    def _on_thread_started(self, event: dict[str, Any]) -> None:
        data = event["data"]
        thread = (event.get("actor") or {}).get("thread")
        if not thread:
            return
        if data.get("bello_role") and thread not in self.thread_roles:
            role = data["bello_role"]
            # The runtime journal labels every coder descendant "coder"; only roots are the coder.
            if role == "coder" and data.get("parent"):
                pass
            elif role == "coder":
                self.thread_roles[thread] = "coder"
        actor = dict(event.get("actor") or {})
        if data.get("parent"):
            actor["parent"] = data["parent"]
        if data.get("nnfc") is not None:
            self.thread_nnfc[thread] = bool(data["nnfc"])  # Bello's NNFC on this thread (else the engine's own compaction)
        agent_id = self._agent_for_thread(thread, {**event, "actor": actor})
        if agent_id and agent_id.startswith("sub:"):
            nnfc = data.get("nnfc_threshold") if data.get("nnfc") else None
            if nnfc:
                self._set_agent(agent_id, ctx_limit=nnfc)
        elif agent_id in {"coder", "revision"} and data.get("nnfc") and data.get("nnfc_threshold"):
            self._set_agent(agent_id, ctx_limit=data["nnfc_threshold"])
        elif agent_id in REVIEWERS:
            self._reviewer_identity(agent_id, actor)

    def _reviewer_identity(self, agent_id: str, actor: dict[str, Any]) -> None:
        """A reviewer's own thread record: the model and effort it really ran with.

        Bello's ``bind`` records carry no model; the thread record does, also for the
        findings checker, which runs on the completion model (or the adversary's).
        The check under way shows them in its panel.
        """

        model, effort = actor.get("model"), actor.get("effort")
        if not model and not effort:
            return
        agent = self.agents[agent_id]
        self._set_agent(agent_id, model=model or agent.model, engine=actor.get("engine") or L_engine(model) or agent.engine,
                        effort=effort or agent.effort)
        review = self.active_reviews.get(agent_id) or self.last_review.get(agent_id)
        if review is not None:
            info = self.details[review.node]
            if model:
                info["model"] = model
            if effort:
                info["agent_effort"] = effort

    def _on_thread_bound(self, event: dict[str, Any]) -> None:
        data = event["data"]
        thread = (event.get("actor") or {}).get("thread")
        role = data.get("bound_role")
        if not thread or not role:
            return
        self.thread_roles[thread] = role
        mapping = {"coder": "coder", "revision_coder": "revision", "runtime": "runtime", "triage": "triage",
                   "completion_review": "completion", "adv_report_controller": "checker", "adversary": "adversary"}
        agent_id = mapping.get(role)
        if agent_id is None:
            return
        self.thread_agent[thread] = agent_id
        agent = self._ensure_agent(agent_id)
        if thread not in agent.threads:
            agent.threads.append(thread)
        if agent_id in REVIEWERS and self.active_reviews.get(agent_id) is not None:
            self.active_reviews[agent_id].threads.append(thread)
        if agent_id == "coder" and self.pending_restart is not None and isinstance(data.get("generation"), int):
            self._restart_happened(data["generation"], event.get("ts"))  # the new generation's coder: the restart happened
        actor = event.get("actor") or {}
        if agent_id in REVIEWERS:
            self._reviewer_identity(agent_id, actor)  # its thread record may have come first
        if agent_id in {"coder", "revision"}:
            model = data.get("model") or actor.get("model")
            self._set_agent(agent_id, model=model or agent.model, engine=L_engine(model) or agent.engine,
                            effort=data.get("effort") or actor.get("effort") or agent.effort, hidden=False)
        if agent_id == "revision":
            self._add_node("revision", "revision", L.Label(f"Switch to the revision coder ({data.get('model') or agent.model or 'its own model'})",
                                                           "template:revision"), event["ts"], status="ok", icon="revision", skey=f"revision:{thread}",
                           details={"text": "After the first review sent the work back, Bello moved the revisions to the configured revision coder."})
            self._set_agent("revision", state="working", doing="Taking over the revisions")
            self._set_agent("coder", state="closed", doing="Handed over to the revision coder")

    def _on_thread_closed(self, event: dict[str, Any]) -> None:
        thread = (event.get("actor") or {}).get("thread")
        agent_id = self.thread_agent.get(thread or "")
        if agent_id and agent_id.startswith("sub:"):
            agent = self.agents[agent_id]
            self.timeline.delivered(agent_id, event.get("ts"))
            doing = "Closed after delivering the result" if agent.result_delivered else "Closed"
            self._set_agent(agent_id, closed=True, state="closed", doing=doing)

    def _on_thread_status(self, event: dict[str, Any]) -> None:
        return

    def _on_turn_started(self, event: dict[str, Any]) -> None:
        agent_id = self._agent_for_thread((event.get("actor") or {}).get("thread"), event)
        if agent_id in {"coder", "revision"} or (agent_id or "").startswith("sub:"):
            self.coder_started = True
            agent = self.agents[agent_id]
            agent.turn_active = True
            if isinstance(event.get("ts"), (int, float)):
                self.timeline.turn_started(agent_id, agent.role, event["ts"])
                if agent.role == "subagent":
                    self.timeline.resumed(agent_id, event["ts"])
            if agent.state not in {"working", "waiting"}:
                self._set_agent(agent_id, state="working", doing=agent.doing if agent.doing not in {"Starting", ""} else "Working")

    def _on_turn_finished(self, event: dict[str, Any]) -> None:
        data = event["data"]
        thread = (event.get("actor") or {}).get("thread")
        agent_id = self._agent_for_thread(thread, event)
        if agent_id is None:
            return
        agent = self.agents[agent_id]
        agent.turn_active = False
        if agent.role in WORKER_ROLES and isinstance(event.get("ts"), (int, float)):
            self.timeline.turn_finished(agent_id, agent.role, event["ts"])
        # The turn ended: nothing of it still waits for a slot (a next turn's queue record may have come first).
        waiting = self.waiting_jobs.get(agent_id) or {}
        turn = data.get("turn")
        ended = [item for item, entry in waiting.items() if not turn or not entry.get("turn") or entry["turn"] == turn]
        touched = {waiting[item]["batch"] for item in ended if waiting[item]["batch"] in self.nodes}
        for item in ended:
            waiting.pop(item)
        if not waiting:
            self.waiting_jobs.pop(agent_id, None)
        for batch in touched:
            self._show_waiting(batch, agent_id)
        self._settle_batch(agent_id)
        if data.get("status") == "failed" and agent_id in {"coder", "revision"} or (data.get("status") == "failed" and agent_id.startswith("sub:")):
            self._add_node(agent_id, "error", L.Label("Turn failed" + (f": {data.get('error')}" if data.get("error") else ""), "template:turn-failed"),
                           event["ts"], status="fail", icon="error", color="fail", details={"text": data.get("error") or "The provider returned a failed turn."})
        if agent_id in {"coder", "revision"} and agent.state == "working":
            waiting = self._coder_waiting_reason()
            self._set_agent(agent_id, state="waiting" if waiting else "idle", doing=waiting or "Between turns")

    def _coder_waiting_reason(self) -> str | None:
        if "completion" in self.active_reviews:
            return "Waiting for completion review"
        if "adversary" in self.active_reviews:
            return "Waiting: the adversary is attacking the build"
        if "checker" in self.active_reviews:
            return "Waiting: the adversary's report is being checked"
        if "runtime" in self.active_reviews:
            return "Waiting for the runtime check"
        return None

    # --- items
    def _on_item_unrecorded(self, event: dict[str, Any]) -> None:
        thread = (event.get("actor") or {}).get("thread")
        agent_id = self._agent_for_thread(thread, event)
        if agent_id is None and thread:
            # Not attributable yet; counted once the thread's role is known.
            self.unknown_thread_items[thread] = self.unknown_thread_items.get(thread, 0) + 1
            return
        if agent_id is None or not (agent_id in {"coder", "revision"} or agent_id.startswith("sub:")):
            return
        self.unrecorded[agent_id] = self.unrecorded.get(agent_id, 0) + 1
        self.unrecorded_total += 1
        if not self.run["activity"] and not any(note.startswith("Recorded by an older") for note in self.run["notes"]):
            self.run["notes"].append("Recorded by an older Bello version: agent messages, reasoning and most tool details "
                                     "were not recorded, so the map shows what the run's files allow. Steps that left no "
                                     "content are counted on the next node.")
            self._op(["run", {"notes": self.run["notes"]}])

    def _on_item_started(self, event: dict[str, Any]) -> None:
        self._item(event, finished=False)

    def _on_item_finished(self, event: dict[str, Any]) -> None:
        self._item(event, finished=True)

    def _item(self, event: dict[str, Any], *, finished: bool) -> None:
        data = event["data"]
        actor = event.get("actor") or {}
        thread = actor.get("thread")
        agent_id = self._agent_for_thread(thread, event)
        if agent_id is None:
            return
        item_type = data.get("type")
        item_id = data.get("item") or (event.get("refs") or {}).get("item")
        if agent_id in {"coder", "revision"} or agent_id.startswith("sub:"):
            self.coder_started = True
            if data.get("trace"):
                self._note_diff(data["trace"], event.get("ts"))
        if event.get("refs", {}).get("upgrade") and agent_id in self.unrecorded and self.unrecorded[agent_id] > 0:
            self.unrecorded[agent_id] -= 1
            self.unrecorded_total -= 1
        if agent_id in REVIEWERS:
            self._reviewer_step(agent_id, data, event, finished)
            return
        if item_type == "reasoning":
            if data.get("text"):
                self.last_reasoning[agent_id] = data["text"]
            return
        if item_type in {"userMessage", "hookPrompt"}:
            return
        if item_type == "dynamicToolCall" and str(data.get("tool") or "") in DELEGATION_TOOLS:
            agent = self.agents.get(agent_id)
            if str(data.get("tool")) in {"wait_agent", "bello_wait_agent"} and agent is not None and agent.role in WORKER_ROLES \
                    and isinstance(event.get("ts"), (int, float)):
                self.timeline.wait(agent_id, agent.role, event["ts"], ended=finished)
            return
        if item_type == "dynamicToolCall" and not data.get("tool") and self._folds_into_spawn(agent_id, event.get("ts")):
            # Older runs: the unnamed tool call right after a child started is the spawn call itself.
            return
        if item_type == "agentMessage" and not finished:
            return
        key = (thread or "", item_id or "")
        ref = self.item_nodes.get(key) if item_id else None
        if ref is not None:
            self._finish_item(ref, agent_id, data, event, finished)
            return
        if item_type == "agentMessage":
            self._message_node(agent_id, data, event, key)
            return
        if item_type == "contextCompaction":
            self._native_compaction(agent_id, data, event, key, finished)
            return
        kind, label, icon = self._item_kind_and_title(agent_id, data)
        if kind is None:
            return
        status = "run" if not finished else self._item_status(data)
        pills = self._item_pills(data, finished)
        details = self._item_details(agent_id, data, event)
        ts = event["ts"]
        t1 = ts if finished else None
        job = self.pending_jobs.pop(key, None) if item_id else None
        waited_in = None
        if job is not None:
            # It waited for a Smart Execution slot before it started.
            waited = job.get("waited_ms")
            if waited is None and job.get("queued_ts") is not None:
                waited = int(round(max(0.0, ts - job["queued_ts"]) * 1000))
            details["queued_ms"] = waited
            entry = (self.waiting_jobs.get(agent_id) or {}).pop(str(item_id), None)
            waited_in = entry["batch"] if entry else None
        node_id = self._add_node(agent_id, kind, label, ts, status=status, icon=icon, pills=pills, details=details, t1=t1,
                                 muted=(data.get("src") in {"events"}), skey=f"item:{thread}:{item_id}" if item_id and thread else None)
        if job is not None and isinstance(details.get("queued_ms"), int):
            self._update_node(node_id, q=details["queued_ms"])  # the graph draws the wait as a dotted start
        if item_id:
            self.item_nodes[key] = ItemRef(node_id)
        if isinstance(event.get("seq"), int):
            self.seq_nodes[event["seq"]] = node_id
        if kind in TOOL_KINDS:
            self.row_turn[node_id] = data.get("turn")
        if waited_in in self.nodes:
            self._show_waiting(waited_in, agent_id)  # it no longer waits
        joins = waited_in if waited_in in self.nodes else (self.late_members.pop(key, None) if item_id else None)
        if not finished and kind in TOOL_KINDS and self.agents[agent_id].role in WORKER_ROLES:
            self._tool_started(agent_id, node_id, joins=joins)
        pending_record = self.pending_batch_records.pop(key, None) if item_id else None
        if pending_record is not None:
            self._on_coder_batch(pending_record)
        if data.get("src") == "trace" and isinstance(data.get("trace"), dict):
            self._wake_check(node_id, data["trace"], ts)  # older runs: the trace row is the action itself
        self._agent_doing_from(agent_id, node_id)
        self._deliver_pending_signals(agent_id, node_id)

    def _item_kind_and_title(self, agent_id: str, data: dict[str, Any]) -> tuple[str | None, L.Label, str]:
        item_type = data.get("type")
        if item_type == "commandExecution":
            command = data.get("command")
            if not command and data.get("redacted"):
                return "exec", L.Label("Run a command (private input, not shown)", "template:redacted"), "exec"
            shape = L.command_shape(command) if command else None
            seen = self.commands_seen.setdefault(agent_id, set())
            short = shape.short if shape else ""
            rerun = bool(shape and shape.kind == "run" and short in seen)
            if shape and shape.kind == "run" and short:
                seen.add(short)
            label = L.command_title(command, rerun=rerun)
            kind = {"read": "read", "search": "search", "list": "list", "fetch": "web", "write": "write"}.get(shape.kind if shape else "run", "exec")
            icon = {"read": "read", "search": "search", "list": "list", "web": "web", "write": "write"}.get(kind, "exec")
            return kind, label, icon
        if item_type == "fileChange":
            changes = data.get("changes") or []
            paths = [change.get("path") for change in changes if change.get("path")] or data.get("paths") or []
            kinds = [change.get("kind") for change in changes if change.get("kind")]
            total = data.get("changes_total") or len(paths) or None
            if not paths and data.get("workspace_changed_total") is not None:
                return "write", L.Label("Edit files", "template:write-unknown"), "write"
            return "write", L.write_title(paths, kinds=kinds, total=total, project_root=self.config.get("project_root")), "write"
        if item_type == "fileRead":
            tool = data.get("tool")
            paths = data.get("paths") or []
            if tool == "search":
                query = data.get("query")
                return "search", L.Label(f"Search for {L._clip(query, 48)}" if query else "Search the code", "template:search"), "search"
            if tool == "list_directory":
                return "list", L.Label("List " + (L.short_path(paths[0], self.config.get("project_root")) if paths else "files"), "template:list"), "list"
            if tool == "view_image":
                return "read", L.Label("View " + (L.short_path(paths[0]) if paths else "an image"), "template:view-image"), "read"
            return "read", L.read_title(paths, self.config.get("project_root")), "read"
        if item_type == "mcpToolCall":
            return "tool", L.tool_title(data.get("tool"), data.get("server")), "tool"
        if item_type == "dynamicToolCall":
            if not data.get("tool"):
                return "tool", L.Label("Use a tool (name not recorded)", "template:tool-unknown"), "tool"
            return "tool", L.tool_title(data.get("tool")), "tool"
        if item_type == "webSearch":
            return "web", L.web_title(data.get("query"), data.get("url")), "web"
        if item_type == "imageView":
            paths = data.get("paths") or []
            return "read", L.Label("View " + (L.short_path(paths[0]) if paths else "an image"), "template:view-image"), "read"
        if item_type == "collabAgentToolCall":
            return None, L.Label("", ""), ""
        if item_type == "plan":
            return "plan", L.plan_title(None), "plan"
        if item_type in {"enteredReviewMode", "exitedReviewMode"}:
            return "think", L.Label("Review mode", "template:review-mode"), "think"
        return "unknown", L.Label(f"{item_type or 'Step'}", "template:unknown-item"), "unknown"

    def _item_status(self, data: dict[str, Any]) -> str:
        status = data.get("status")
        exit_code = data.get("exit")
        trace = data.get("trace") or {}
        if data.get("timed_out"):
            return "fail"
        if status in {"declined"}:
            return "deny"
        if status in {"interrupted", "cancelled"}:
            return "info"
        if isinstance(exit_code, int) and exit_code != 0:
            return "fail"
        if status == "failed":
            return "fail"
        if trace.get("trusted_validation_outcome") == "failed":
            return "fail"
        return "ok"

    def _item_pills(self, data: dict[str, Any], finished: bool) -> list[list[Any]]:
        pills: list[list[Any]] = []
        if not finished:
            pills.append(["running", "run", 1])
            return pills
        exit_code = data.get("exit")
        summary = test_summary(data.get("output_tail"))
        trace = data.get("trace") or {}
        if data.get("timed_out"):
            pills.append(["timed out", "fail"])
        elif data.get("status") == "declined":
            pills.append(["declined", "fail"])
        elif data.get("status") in {"interrupted", "cancelled"}:
            pills.append([data["status"], "muted"])
        elif isinstance(exit_code, int) and exit_code != 0:
            text = f"exit {exit_code}"
            if summary:
                text += f" · {summary[0]} of {summary[1]} pass"
            pills.append([text, "fail", 0, 1])
        elif summary:
            pills.append([f"{summary[0]} of {summary[1]} pass", "ok" if summary[0] == summary[1] else "fail"])
        elif trace.get("trusted_validation_outcome") == "passed" and trace.get("validation_type") in {"behavioral", "behavior_demo"}:
            pills.append(["checks pass", "ok"])
        if trace.get("should_wake_runtime_supervisor"):
            pills.append(["woke the runtime", "runtime"])
        return pills

    def _item_details(self, agent_id: str, data: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
        details = {key: data.get(key) for key in ("type", "command", "cwd", "exit", "duration_ms", "timed_out", "status",
                                                    "output_tail", "output_head", "output_chars", "tool", "server", "query", "url", "error",
                                                    "redacted", "src", "trace", "workspace_changed", "workspace_changed_total",
                                                    "actions") if data.get(key) is not None}
        changes = data.get("changes") or []
        paths = [change.get("path") for change in changes if change.get("path")] or data.get("paths") or []
        if not paths and data.get("type") == "commandExecution" and data.get("command"):
            # A shell write (echo ... >> FILE, tee, touch): its title names the files, so the panel does too.
            shape = L.command_shape(data.get("command"))
            if shape and shape.kind == "write":
                paths = list(shape.targets)
        if paths:
            details["files"] = paths
            details["files_total"] = data.get("changes_total") or len(paths)
            # a write's change per file as Bello recorded it: a new file ("add") or a changed one ("update"), the lines
            # it added and removed, and whether it made the file (a newer Bello records these; an older one does not)
            kinds = [str(change.get("kind")) for change in changes if change.get("path") and change.get("kind")]
            if kinds:
                details["change_kinds"] = kinds
            counted = [[change["added"], change["removed"]] if isinstance(change.get("added"), int) and isinstance(change.get("removed"), int)
                       else None for change in changes if change.get("path")]
            if any(counted):
                details["change_lines"] = counted
            if any(change.get("created") is True for change in changes):
                details["change_created"] = [change.get("created") is True for change in changes if change.get("path")]
        details["item"] = data.get("item")
        details["seq"] = event.get("seq")
        agent = self.agents.get(agent_id)
        last = self.nodes.get(agent.last_node or "") if agent else None
        said = self.last_message.pop(agent_id, None)
        if said and last is not None and last.get("k") == "think":
            # The agent's own statement right before this action describes it best.
            details["said_before"] = said
        reasoning = self.last_reasoning.pop(agent_id, None)
        if reasoning:
            details["reasoning"] = reasoning
        details["async_tools"] = None
        return details

    def _finish_item(self, ref: ItemRef, agent_id: str, data: dict[str, Any], event: dict[str, Any], finished: bool) -> None:
        node = self.nodes.get(ref.node)
        if node is None:
            return
        info = self.details.setdefault(ref.node, {})
        if finished:
            merged = {**info, **{k: v for k, v in self._item_details(agent_id, data, event).items() if v is not None}}
            if info.get("said_before") and "said_before" not in self._item_details(agent_id, data, event):
                merged["said_before"] = info["said_before"]
            self.details[ref.node] = merged
            status = self._item_status(data)
            pills = [pill for pill in node.get("p", []) if pill[1] in {"distill", "muted"} and pill[0] != "running"
                     and not pill[0].startswith("waiting")]
            pills = self._item_pills(data, True) + [p for p in pills if p not in self._item_pills(data, True)]
            approval = info.get("approval_pill")
            if approval:
                pills.append(approval)
            distill = info.get("distill_pill")
            if distill and distill not in pills:
                pills.append(distill)
            if data.get("type") == "commandExecution" and data.get("command") and node.get("ts") == "template:command-unknown":
                label = L.command_title(data["command"])
                self._update_node(ref.node, t=label.title, ts=label.source)
            self._update_node(ref.node, st=status, t1=event["ts"], p=pills)
            self._refresh_key(ref.node)
            self._agent_doing_from(agent_id, ref.node)
            if isinstance(event.get("seq"), int):
                self.done_seq_nodes[event["seq"]] = ref.node  # Bello's trace names the completed record
            self._tool_finished(agent_id, ref.node)
            if data.get("src") == "trace" and isinstance(data.get("trace"), dict):
                self._wake_check(ref.node, data["trace"], event.get("ts"))

    def _message_node(self, agent_id: str, data: dict[str, Any], event: dict[str, Any], key: tuple[str, str]) -> None:
        text = str(data.get("text") or "")
        if not text.strip() and not data.get("redacted"):
            return
        if READY_MARKER in text:
            self._ready_node(agent_id, event, text=text, item_key=key)
            return
        label = L.message_title(text) if text else L.Label("Message (private input, not shown)", "template:redacted")
        if label.source == "template:message-structured":
            label = L.Label("Structured result", "template:message-structured")
        node_id = self._add_node(agent_id, "think", label, event["ts"], shape="ring", status="ok", icon="think",
                                 details={"message": text, "message_chars": data.get("text_chars"), "src": data.get("src"),
                                          "item": data.get("item"), "seq": event.get("seq"),
                                          "reasoning": self.last_reasoning.pop(agent_id, None)},
                                 skey=f"item:{key[0]}:{key[1]}" if key[0] and key[1] else None)
        if key[1]:
            self.item_nodes[key] = ItemRef(node_id)
        if isinstance(event.get("seq"), int):
            self.seq_nodes[event["seq"]] = node_id
        self.last_message[agent_id] = text[:600]
        self._agent_doing_from(agent_id, node_id)
        self._deliver_pending_signals(agent_id, node_id)
        if self.pending_ready_seq is not None and event.get("seq") == self.pending_ready_seq:
            self.pending_ready_seq = None

    def _ready_node(self, agent_id: str, event: dict[str, Any], *, text: str | None = None,
                    item_key: tuple[str, str] | None = None) -> str:
        again = self.ready_node is not None
        node_id = self._add_node(agent_id, "ready", L.ready_title(again=again), event["ts"], status="ok", icon="ready",
                                 wait_after=True, skey=f"item:{item_key[0]}:{item_key[1]}" if item_key and item_key[0] and item_key[1] else None,
                                 details={
                                     "text": "The coder says the task is done. Completion review wakes up, and the coder waits.",
                                     "message": (text or "").replace(READY_MARKER, "").strip()[:600] or None,
                                     "seq": event.get("seq")})
        if item_key and item_key[1]:
            self.item_nodes[item_key] = ItemRef(node_id)
        if isinstance(event.get("seq"), int):
            self.seq_nodes[event["seq"]] = node_id
        self.ready_node = node_id
        self.ready_seq = event.get("seq")
        self._deliver_pending_signals(agent_id, node_id)
        self._set_agent(agent_id, doing="Declaring readiness", state="waiting")
        return node_id

    def _native_compaction(self, agent_id: str, data: dict[str, Any], event: dict[str, Any], key: tuple[str, str],
                           finished: bool) -> None:
        """A Codex ``contextCompaction`` item: Bello's NNFC when it is on for the thread, else Codex's own (G10).

        Both arrive as the same item; Bello turns on its own compaction only with NNFC (runtime/codex.py),
        and the thread record says whether it is on.
        """

        before = data.get("ctx_before") or self.agents[agent_id].ctx
        nnfc = self.thread_nnfc.get(key[0])
        if nnfc is None:
            nnfc = bool((self.config.get("nnfc") or {}).get("enabled"))
        text = ("No Need For Context rebuilt the context from what still matters for the task." if nnfc else
                "Codex compacted the context by itself. Bello's No Need For Context is off for this agent, so this is "
                "the engine's own compaction, not Bello's, and it does not count as tokens saved.")
        node_id = self._add_node(agent_id, "nnfc", L.compaction_title(before, None, own=not nnfc), event["ts"],
                                 skey=f"item:{key[0]}:{key[1]}" if key[0] and key[1] else None,
                                 status="run" if not finished else "ok",
                                 icon="nnfc", pills=[["compressing", "nnfc", 1]] if not finished else [],
                                 details={"engine": "codex", "before": before, "nnfc": nnfc, "text": text})
        self.item_nodes[key] = ItemRef(node_id)
        self.details[node_id]["awaiting_after"] = True
        if before is not None:
            self._update_node(node_id, nb=before)
        agent = self.agents[agent_id]
        if agent.lane != WATCH:
            self.timeline.compaction(agent_id, agent.role, node_id, event["ts"], None)
            self._ctx_point(agent_id, event["ts"], before)

    def _agent_doing_from(self, agent_id: str, node_id: str) -> None:
        node = self.nodes.get(node_id)
        agent = self.agents.get(agent_id)
        if node is None or agent is None:
            return
        title = node.get("t", "")
        short = title.removeprefix("Rerun ").removeprefix("Run ")
        if node.get("st") == "run":
            if node.get("k") == "exec":
                self._set_agent(agent_id, state="waiting", doing=f"Waiting for {short}")
                return
            self._set_agent(agent_id, state="working", doing=_ing(title))
            return
        if node.get("k") == "think":
            self._set_agent(agent_id, state="working", doing=title)
            return
        if node.get("k") == "ready":
            return
        if node.get("k") == "exec":
            info = self.details.get(node_id, {})
            exit_code = info.get("exit")
            pills = [p[0] for p in node.get("p", []) if "pass" in p[0] and not p[0].startswith("exit")]
            if node.get("st") == "fail":
                doing = f"{short} failed" + (f" (exit {exit_code})" if isinstance(exit_code, int) else "")
            else:
                doing = f"Ran {short}" + (f": {pills[0]}" if pills else "")
            self._set_agent(agent_id, state="working", doing=doing)
            return
        self._set_agent(agent_id, state="working", doing=_past(title) if node.get("st") != "fail" else f"{title} failed")

    def _deliver_pending_signals(self, agent_id: str, node_id: str) -> None:
        # The coder's next row after a supervisor's verdict is where the verdict landed: it takes the
        # signal and becomes a key step, so the map draws the arrow to it.
        if agent_id not in {"coder", "revision"} or not self.pending_signal:
            return
        self._take_signals(node_id)

    def _take_signals(self, node_id: str) -> None:
        if not self.pending_signal or node_id not in self.nodes:
            return
        for source, color, kind, _ts, graph in self.pending_signal:
            self._edge(source, node_id, kind, color, graph)
        self.pending_signal = []
        self.details.setdefault(node_id, {})["signal_in"] = True
        self._refresh_key(node_id)

    def _reviewer_compaction(self, agent_id: str, data: dict[str, Any], *, failed: bool) -> bool:
        """A supervision agent's own context compression, listed on its review node; whether the review took it."""

        use_case = agent_id if agent_id in REVIEWERS else None
        review = self._review_of(use_case, data.get("thread")) if use_case else None
        if review is None:
            return False
        info = self.details[review.node]
        entries = info.setdefault("compactions", [])
        entries.append({"before": data.get("before"), "after": data.get("after"), "failed": failed,
                        "category": data.get("category")})
        done = [entry for entry in entries if not entry["failed"] and entry["before"] and entry["after"] is not None]
        node = self.nodes[review.node]
        pills = [pill for pill in node.get("p", []) if not pill[0].startswith("NNFC") and pill[0] != "compressing"]
        if done:
            pills.append([f"NNFC ×{len(done)}" if len(done) > 1 else f"NNFC {_ktok(done[0]['before'])} → {_ktok(done[0]['after'])}", "nnfc"])
        self._update_node(review.node, p=pills)
        if not failed and data.get("before") and data.get("after") is not None and data["before"] > data["after"]:
            self.savings["nnfc_tokens"] += data["before"] - data["after"]
            self.savings["nnfc_events"] += 1
            self._push_savings()
        return True

    def _on_item_plan(self, event: dict[str, Any]) -> None:
        agent_id = self._agent_for_thread((event.get("actor") or {}).get("thread"), event)
        if agent_id is None or agent_id in REVIEWERS:
            return
        data = event["data"]
        steps = data.get("steps") or []
        label = L.plan_title(steps)
        agent = self.agents[agent_id]
        last = self.nodes.get(agent.last_node or "")
        if last is not None and last.get("k") == "plan":
            self._update_node(last["id"], t=label.title)
            self.details[last["id"]].update({"steps": steps, "explanation": data.get("explanation")})
            return
        first = (agent_id, int(self.run.get("generation") or 0))
        first_plan = agent_id in {"coder", "revision"} and first not in self.plans_seen
        if first_plan:
            self.plans_seen.add(first)
        self._add_node(agent_id, "plan", label, event["ts"], status="ok", icon="plan",
                       details={"steps": steps, "explanation": data.get("explanation"), "first_plan": first_plan})

    # --- usage and context
    def _on_usage_thread(self, event: dict[str, Any]) -> None:
        agent_id = self._agent_for_thread((event.get("actor") or {}).get("thread"), event)
        if agent_id is None:
            return
        data = event["data"]
        context = data.get("context")
        self.usage_seen = True
        if not context:
            return
        agent = self.agents[agent_id]
        previous = agent.ctx
        self._set_agent(agent_id, ctx=context)
        self._ctx_point(agent_id, event.get("ts"), context)
        if agent.last_node:
            node = self.nodes.get(agent.last_node)
            if node is not None and (previous is None or abs((node.get("cx") or 0) - context) > max(500, 0.03 * context)):
                self._update_node(agent.last_node, cx=context)
                self.details[agent.last_node]["ctx"] = context
        # Native Codex compaction: the next measured context is the size after.
        for node_id in reversed(self.rows[-40:]):
            info = self.details.get(node_id, {})
            if info.get("awaiting_after") and self.nodes[node_id].get("a") == agent_id:
                info["awaiting_after"] = False
                before = info.get("before")
                info["after"] = context
                pills = [[f"{_ktok(before)} → {_ktok(context)} tok", "nnfc"]] if before else []
                self._update_node(node_id, st="ok", p=pills, t1=event["ts"], na=context)
                if agent.lane != WATCH:
                    self.timeline.compaction(agent_id, agent.role, node_id, self.nodes[node_id].get("t0") or event["ts"], event["ts"])
                if before and before > context and info.get("nnfc", True):
                    self.savings["nnfc_tokens"] += before - context
                    self.savings["nnfc_events"] += 1
                    self._push_savings()
                break

    def _on_usage_rate_limits(self, event: dict[str, Any]) -> None:
        self.rate_limits = event["data"]
        primary = (event["data"] or {}).get("primary") or {}
        if primary.get("used_pct") is not None:
            self.run["rateLimit"] = primary.get("used_pct")
            self._op(["run", {"rateLimit": primary.get("used_pct")}])

    def _on_context_compaction_started(self, event: dict[str, Any]) -> None:
        """A compaction starts (Bello's start mark): its row is under way until the receipt comes."""

        thread = (event.get("actor") or {}).get("thread")
        agent_id = self._agent_for_thread(thread, event)
        if agent_id is None or not thread:
            return
        data = event["data"]
        agent = self.agents[agent_id]
        own = bool(data.get("own"))
        if agent.lane == WATCH:
            review = self._review_of(agent_id, thread) if agent_id in REVIEWERS else None
            if review is not None:
                node = self.nodes[review.node]
                if not any(pill[0] == "compressing" for pill in node.get("p", [])):
                    self._update_node(review.node, p=node.get("p", []) + [["compressing", "nnfc", 1]])
            # A supervision agent's compaction is also a row of its own: the graph draws it on the agent's lane.
        if thread in self.compacting:
            return
        before = data.get("before")
        label = L.compaction_title(before, None, own=own, engine=data.get("engine"))
        node_id = self._add_node(agent_id, "nnfc", label, event["ts"], status="run", icon="nnfc", pills=[["compressing", "nnfc", 1]],
                                 details={"before": before, "projected": data.get("projected"), "threshold": data.get("threshold"),
                                          "engine": data.get("engine"), "own": own, "started": event["ts"],
                                          "summarized_rounds": data.get("summarized_rounds"),
                                          "retained_rounds": data.get("retained_rounds"),
                                          "text": "The context is being compressed." if own else
                                          "No Need For Context is rebuilding the context from what still matters for the task."})
        if before is not None:
            self._update_node(node_id, nb=before)
        self.compacting[thread] = node_id
        self.timeline.compaction(agent_id, agent.role, node_id, event["ts"], None)
        self._ctx_point(agent_id, event["ts"], before)

    def _on_context_compacted(self, event: dict[str, Any]) -> None:
        self._compaction(event, failed=False)

    def _on_context_compaction_failed(self, event: dict[str, Any]) -> None:
        self._compaction(event, failed=True)

    def _on_engine_billing_switch(self, event: dict[str, Any]) -> None:
        """A role moved from its subscription route to its configured API fallback: a key step on its lane."""
        agent_id = self._agent_for_thread((event.get("actor") or {}).get("thread"), event)
        if agent_id is None or agent_id not in self.agents:
            return
        data = event.get("data") or {}
        to_model, from_model = data.get("to_model"), data.get("from_model")
        reason = {"sign_in": "its subscription is not signed in",
                  "subscription_limit": "its subscription reported a limit"}.get(data.get("switch_reason"),
                                                                                  "its subscription route failed")
        self._set_agent(agent_id, engine=data.get("to_engine"), model=to_model)
        self._add_node(agent_id, "billing", L.billing_switch_title(to_model), event["ts"], status="info", icon="billing",
                       pills=[["API fallback", "warn"], ["billed to the API", "muted"]],
                       details={"from": from_model, "to": to_model, "reason": data.get("switch_reason"),
                                "text": f"{from_model or 'The subscription route'} stopped because {reason}. This agent "
                                        f"continues on its configured API fallback {to_model or ''}, billed to the API "
                                        "provider. Bello never switches without a configured fallback."})

    def _compaction(self, event: dict[str, Any], *, failed: bool) -> None:
        agent_id = self._agent_for_thread((event.get("actor") or {}).get("thread"), event)
        if agent_id is None:
            return
        data = event["data"]
        before, after = data.get("before"), data.get("after")
        if agent_id not in self.agents:
            return
        count = True  # whether this row counts what the compaction saved
        if self.agents[agent_id].lane == WATCH:
            # A supervision agent: its review lists the compaction (and counts what it saved) ...
            count = not self._reviewer_compaction(agent_id, data, failed=failed)
            # ... and its own row puts it on the agent's lane in the graph.
        thread = (event.get("actor") or {}).get("thread") or ""
        open_row = self.compacting.pop(thread, None)
        if open_row is None and isinstance(data.get("started"), (int, float)) and data["started"] < event["ts"]:
            # Pi says when it started, with its end: the row spans the compaction.
            open_row = self._add_node(agent_id, "nnfc", L.compaction_title(before, None), data["started"], status="run",
                                      icon="nnfc", details={"before": before, "engine": data.get("engine"), "started": data["started"]})
        if open_row is not None:
            self._end_compaction(open_row, agent_id, data, event, failed=failed, count=count)
            return
        if failed:
            category = data.get("category") or data.get("failure") or data.get("stage")
            label = L.compaction_title(before, after, failed=True)
            node_id = self._add_node(agent_id, "nnfc", label, event["ts"], status="info", icon="nnfc",
                                     pills=[[f"skipped: {str(category).replace('_', ' ')}" if category else "skipped", "muted"]],
                                     muted=True, details={"before": before, "projected": data.get("projected"),
                                                          "category": category, "stage": data.get("stage"),
                                                          "text": "No Need For Context tried to compress the context and kept the original instead."})
            return
        own = bool(data.get("own"))
        label = L.compaction_title(before, after, own=own, engine=data.get("engine"))
        pills = [[f"{_ktok(before)} → {_ktok(after)} tok", "nnfc"]] if before is not None and after is not None else []
        node_id = self._add_node(agent_id, "nnfc", label, event["ts"], status="ok", icon="nnfc", pills=pills,
                                 details={"before": before, "after": after, "threshold": data.get("threshold"),
                                          "summarized_rounds": data.get("summarized_rounds"),
                                          "retained_rounds": data.get("retained_rounds"), "engine": data.get("engine"),
                                          "own": own,
                                          "text": ("Claude Code compacted the context by itself; Bello's No Need For Context is off "
                                                   "for this agent, so it does not count as tokens saved." if own else
                                                   (f"The context passed the {_ktok(data.get('threshold'))} threshold. " if data.get("threshold") else "")
                                                   + "No Need For Context rebuilt it from what still matters for the task.")})
        self._update_node(node_id, nb=before, na=after)
        self._ctx_point(agent_id, event["ts"], after)
        if after is not None:
            self._set_agent(agent_id, ctx=after)
            self._update_node(node_id, cx=after)
        if data.get("threshold") and not self.agents[agent_id].ctx_limit:
            self._set_agent(agent_id, ctx_limit=data["threshold"])
        if count and not own and before is not None and after is not None and before > after:
            self.savings["nnfc_tokens"] += before - after
            self.savings["nnfc_events"] += 1
            self._push_savings()

    def _end_compaction(self, node_id: str, agent_id: str, data: dict[str, Any], event: dict[str, Any], *, failed: bool,
                        count: bool = True) -> None:
        """The receipt of a compaction whose row is under way (it started with Bello's start mark)."""

        agent = self.agents[agent_id]
        info = self.details[node_id]
        before = data.get("before") if data.get("before") is not None else info.get("before")
        after = data.get("after")
        own = bool(data.get("own") or info.get("own"))
        ts = event["ts"]
        t0 = self.nodes[node_id].get("t0") or ts
        info.update({"before": before, "after": after, "threshold": data.get("threshold") or info.get("threshold"),
                     "summarized_rounds": data.get("summarized_rounds") or info.get("summarized_rounds"),
                     "retained_rounds": data.get("retained_rounds") or info.get("retained_rounds"),
                     "engine": data.get("engine") or info.get("engine"), "took_s": round(max(0.0, ts - t0), 3)})
        if failed:
            category = data.get("category") or data.get("failure") or data.get("stage")
            label = L.compaction_title(before, after, failed=True)
            info.update({"category": category, "stage": data.get("stage"),
                         "text": "No Need For Context tried to compress the context and kept the original instead."})
            self._update_node(node_id, t=label.title, ts=label.source, st="info", t1=ts, muted=1,
                              p=[[f"skipped: {str(category).replace('_', ' ')}" if category else "skipped", "muted"]])
        else:
            label = L.compaction_title(before, after, own=own, engine=data.get("engine") or info.get("engine"))
            pills = [[f"{_ktok(before)} → {_ktok(after)} tok", "nnfc"]] if before is not None and after is not None else []
            if own:
                info["text"] = (("Claude Code" if (data.get("engine") or info.get("engine")) == "claude-code" else "The engine")
                                + " compacted the context by itself. Bello's No Need For Context is off for this agent, so "
                                "this is the engine's own compaction, and it does not count as tokens saved.")
            else:
                info["text"] = ((f"The context passed the {_ktok(info.get('threshold'))} threshold. " if info.get("threshold") else "")
                                + "No Need For Context rebuilt it from what still matters for the task.")
            self._update_node(node_id, t=label.title, ts=label.source, st="ok", t1=ts, p=pills, nb=before, na=after)
            if after is not None:
                self._set_agent(agent_id, ctx=after)
                self._update_node(node_id, cx=after)
                self._ctx_point(agent_id, ts, after)
            if data.get("threshold") and not agent.ctx_limit:
                self._set_agent(agent_id, ctx_limit=data["threshold"])
            if count and not own and before is not None and after is not None and before > after:
                self.savings["nnfc_tokens"] += before - after
                self.savings["nnfc_events"] += 1
                self._push_savings()
        self.timeline.compaction(agent_id, agent.role, node_id, t0, ts)

    # --- reviews
    def _review_node_for(self, use_case: str, wake: Any, event: dict[str, Any], *, create: bool = True) -> Review | None:
        key = (use_case, wake if isinstance(wake, int) else None)
        review = self.reviews.get(key) if key[1] is not None else None
        if review is None and key[1] is None:
            active = self.active_reviews.get(use_case)
            if active is not None:
                review = active
        if review is not None or not create:
            return review
        return None

    def _start_review(self, use_case: str, event: dict[str, Any], *, finished: bool) -> Review:
        data = event["data"]
        wake = data.get("wake")
        agent_id = use_case  # one supervision agent per kind of check
        self._ensure_agent(agent_id)
        thread = data.get("thread")
        if thread:
            self.thread_agent.setdefault(thread, agent_id)
        ts = event["ts"]
        if use_case == "completion":
            self._set_phase("Completion review", ts)
        elif use_case in {"adversary", "checker"}:
            self._set_phase("Adversary", ts)
        kind, icon, shape = {
            "triage": ("triage", "triage", "diamond-sm"),
            "runtime": ("alert", "alert", "diamond"),
            "completion": ("review", "review", "diamond"),
            "adversary": ("attack", "attack", "diamond"),
            "checker": ("check", "funnel", "diamond-sm"),
        }[use_case]
        if use_case == "triage":
            label = L.triage_title(data.get("triggers"), None, tests=self._trigger_was_test(data))
            pills = [["checking", "muted", 1]]
        elif use_case == "runtime":
            label = L.runtime_title(None, wake=wake)
            pills = [["checking", "runtime", 1]]
        elif use_case == "completion":
            attempt = data.get("attempt")
            label = L.completion_title(None, attempt)
            pills = [["reviewing", "completion", 1]]
        elif use_case == "adversary":
            label = L.adversary_title(None, running=True, run=data.get("run"))
            pills = [["attacking", "adversary", 1]]
        else:
            label = L.checker_title(None)
            pills = [["checking", "adversary", 1]]
        if use_case == "runtime":
            icon = "watch"
        self_test = use_case == "runtime" and "self-test" in str(data.get("summary") or "").lower()
        node_id = self._add_node(agent_id, kind, label, ts, lane=WATCH, shape=shape, status="run", icon=icon, pills=pills,
                                 skey=f"review:{'adv_report' if use_case == 'checker' else use_case}:{wake}" if isinstance(wake, int) else None,
                                 muted=use_case == "triage", details={"use_case": use_case, "wake": wake, "model": data.get("model"),
                                                                      "attempt": data.get("attempt"),
                                                                      "self_test": self_test,
                                                                      "trigger_was_test": use_case == "triage" and self._trigger_was_test(data),
                                                                      "triggers": data.get("triggers"), "summary": data.get("summary"),
                                                                      "item": data.get("item"), "src": data.get("src")})
        review = Review(node=node_id, use_case=use_case, wake=wake if isinstance(wake, int) else None, started=ts, diff=self.diff_now)
        self.review_list.append(review)
        self.review_by_node[node_id] = review
        self.reviews_dirty.add(node_id)
        if use_case in {"completion", "runtime"}:
            self.last_failed_review = None  # provider trouble from here on is about this check or a later one
        if use_case == "adversary":
            self.adversary_runs += 1
        if review.wake is not None:
            self.reviews[(use_case, review.wake)] = review
        self.active_reviews[use_case] = review
        self.last_review[use_case] = review
        agent = self.agents[agent_id]
        self._set_agent(agent_id, state="working", doing=self._review_doing(use_case, data))
        if agent.model is None and data.get("model"):
            self._set_agent(agent_id, model=data["model"], engine=L_engine(data["model"]))
        # Connections into the new supervision node.
        if use_case == "triage":
            self._edge(self._trigger_source(data), node_id, "trigger", "triage")
        elif use_case == "runtime":
            triage = self.reviews.get(("triage", review.wake)) if review.wake is not None else None
            # "Human message to supervisor: …", possibly after Bello's own trigger words (runtime_review.py).
            message = _plain_text(str(data.get("summary") or "")).partition("Human message to supervisor:")[2].strip()
            asked = next((node for text, node in reversed(self.user_messages)
                          if message and (text.startswith(message.rstrip("…").rstrip()) or message.startswith(text[:40]))), None)
            if asked is not None:
                self._edge(asked, node_id, "trigger", "runtime")  # it reads your message
            elif triage is not None:
                self._edge(triage.node, node_id, "signal", "runtime", "escalate")
            else:
                self._edge(self._trigger_source(data), node_id, "trigger", "runtime")
        elif use_case == "completion":
            ready = self.ready_node
            if ready is not None:
                self._edge(ready, node_id, "signal", "completion", "ready")
        elif use_case == "adversary":
            completion = self.last_review.get("completion")
            if completion is not None and completion.decision in {"accept", None}:
                self._edge(completion.node, node_id, "signal", "completion", "accept")
            elif self._unreviewed_ready():
                self._edge(self.ready_node, node_id, "signal", "completion", "ready")
        elif use_case == "checker":
            # Right under the adversary's diamond, joined to it: the report it checks.
            adversary = self.last_review.get("adversary")
            if adversary is not None:
                self._edge(adversary.node, node_id, "join", "adversary")
        if use_case in {"completion", "adversary", "checker"}:
            coder = self.agents.get("coder")
            if coder:
                self._set_agent("coder", state="waiting", doing=self._coder_waiting_reason() or coder.doing)
        return review

    def _unreviewed_ready(self) -> bool:
        """Whether the latest "Declare ready" came after the last completion review.

        A ready that a review already answered (and sent back) is not what the
        adversary or the end of the run follows from.
        """

        if self.ready_node is None:
            return False
        review = self.last_review.get("completion")
        if review is None or review.node not in self.nodes:
            return True
        return self._index(self.ready_node) > self._index(review.node)

    def _review_doing(self, use_case: str, data: dict[str, Any]) -> str:
        if use_case == "triage":
            return f"Checking: {L.trigger_words(data.get('triggers'))}"
        if use_case == "runtime":
            wake = data.get("wake")
            return f"Checking the coder{f' (wake #{wake})' if wake is not None else ''}"
        if use_case == "completion":
            attempt = data.get("attempt")
            return f"Reviewing{f' attempt {attempt}' if attempt else ''}"
        if use_case == "checker":
            return "Checking the adversary's findings"
        run, max_runs = data.get("run"), data.get("max_runs")
        return f"Attacking the build{f' (run {run} of {max_runs})' if run and max_runs else ''}"

    def _trigger_was_test(self, data: dict[str, Any]) -> bool:
        source = self._trigger_source(data)
        node = self.nodes.get(source or "")
        if node is None or node.get("k") != "exec":
            return False
        info = self.details.get(source or "", {})
        trace = info.get("trace") or {}
        if trace.get("validation_type") in {"behavioral", "behavior_demo"}:
            return True
        if any("pass" in str(pill[0]) for pill in node.get("p", [])):
            return True
        command = str(info.get("command") or "")
        return bool(re.search(r"\b(test|tests|pytest|jest|vitest|mocha|unittest|spec)\b", command))

    def _trigger_source(self, data: dict[str, Any]) -> str | None:
        item = data.get("item")
        if item:
            for (thread, item_id), ref in self.item_nodes.items():
                if item_id == item:
                    return ref.node
        seq = data.get("seq") or (data.get("wake") - 1 if isinstance(data.get("wake"), int) else None)
        if isinstance(seq, int):
            for candidate in range(seq, max(seq - 6, 0), -1):
                if candidate in self.seq_nodes:
                    return self.seq_nodes[candidate]
        coder = self.agents.get("coder")
        return coder.last_node if coder else None

    def _on_triage_started(self, event: dict[str, Any]) -> None:
        self._start_review("triage", event, finished=False)

    def _on_triage_decision(self, event: dict[str, Any]) -> None:
        data = event["data"]
        review = self._review_node_for("triage", data.get("wake"), event)
        if review is None:
            review = self._start_review("triage", event, finished=True)
        decision = data.get("decision") or review.decision
        if review.finished and review.decision == decision:
            # The second source (log or activity) for the same triage adds details only.
            self._merge_review_details(review, data)
            return
        review.finished = True
        review.decision = decision
        self.active_reviews.pop("triage", None)
        label = L.triage_title(data.get("triggers") or self.details[review.node].get("triggers"), decision or "noop",
                               reason_code=data.get("reason_code"), tests=self.details[review.node].get("trigger_was_test", False))
        if decision is None:
            label = L.Label(f"Triage: {L.trigger_words(data.get('triggers'))}, could not decide", "template:triage-error")
        pill = ["escalate", "runtime"] if decision == "escalate" else (["no wake", "muted"] if decision == "noop" else ["error", "fail"])
        self._update_node(review.node, t=label.title, ts=label.source, st="ok" if decision else "fail", p=[pill], t1=event["ts"])
        self._merge_review_details(review, data)
        if decision == "escalate" and not self.run.get("activity") and review.wake is not None \
                and ("runtime", review.wake) not in self.reviews:
            # Without an activity log the full review is recorded only when it ends;
            # an escalation always starts it, so show it from here.
            self._start_review("runtime", {"ts": event["ts"], "data": {"wake": review.wake, "triggers": data.get("triggers"),
                                                                         "summary": data.get("summary"), "src": "inferred"}},
                               finished=False)
        if decision == "noop" and not self.details[review.node].get("counted"):
            self.details[review.node]["counted"] = True
            self.savings["triage_noops"] += 1
            if data.get("packet_chars"):
                self.savings["triage_chars"] += int(data["packet_chars"])
                self.savings["triage_measured"] += 1
            self._push_savings()
        if data.get("packet_chars"):
            self.details[review.node]["packet_chars"] = data["packet_chars"]
        self._set_agent("triage", state="idle", doing="Waiting for a trigger")

    def _kept_pills(self, node_id: str) -> list[list[Any]]:
        """Pills a review keeps when its outcome changes: NNFC, step counts, sandbox requests, provider trouble."""
        node = self.nodes.get(node_id, {})
        return [pill for pill in node.get("p", []) if str(pill[0]).startswith("NNFC")
                or str(pill[0]).endswith(" step") or str(pill[0]).endswith(" steps")
                or re.match(r"^\d+ requests? (denied|approved)$", str(pill[0])) or (pill[0] in PROVIDER_PILLS and pill[0] != "failed")]

    def _gap_before_update(self, ts: float | None, label: str) -> None:
        """A long review that ends without new rows still gets its time-gap marker."""
        if ts is None or self.last_row_ts is None or ts - self.last_row_ts < GAP_SECONDS or not self.rows:
            return
        last = self.nodes[self.rows[-1]]
        if last.get("h") in {"gap", "ph"}:
            return
        self._insert_thin("gap", f"{_minutes(ts - self.last_row_ts)} {label}", self.last_row_ts)
        self.last_row_ts = ts

    def _merge_review_details(self, review: Review, data: dict[str, Any]) -> None:
        info = self.details.setdefault(review.node, {})
        for key in ("decision", "reason", "message", "reason_code", "latency_ms", "model", "effort", "triggers", "summary",
                    "attempt", "run", "max_runs", "findings", "forward", "report_chars", "packet_chars", "status", "error",
                    "behavior_surface", "files_reviewed", "uncovered", "gaps", "fallback", "thread", "wake_offset", "ready_seq"):
            value = data.get(key)
            if value is not None and value != [] and (info.get(key) is None or key in {"decision", "reason", "message"}):
                info[key] = value
        sources = info.setdefault("sources", [])
        if data.get("src") and data["src"] not in sources:
            sources.append(data["src"])

    def _on_runtime_review_started(self, event: dict[str, Any]) -> None:
        self._start_review("runtime", event, finished=False)

    def _on_runtime_review_finished(self, event: dict[str, Any]) -> None:
        data = event["data"]
        review = self._review_node_for("runtime", data.get("wake"), event)
        if review is None:
            if data.get("status") == "error" and data.get("src") == "activity":
                review = self._start_review("runtime", event, finished=True)
            else:
                review = self._start_review("runtime", event, finished=True)
        decision = data.get("decision")
        self._merge_review_details(review, data)
        if decision is None and review.decision is not None:
            return
        if not review.finished:
            self._gap_before_update(event.get("ts"), "waiting for the runtime check")
        review.finished = True
        review.decision = decision
        self.active_reviews.pop("runtime", None)
        if data.get("status") == "error":
            label = L.review_failed_title("runtime", data.get("error"), wake=review.wake)
            review.decision = "error"
            self.last_failed_review = review
            kept = self._kept_pills(review.node)
            self._update_node(review.node, t=label.title, ts=label.source, st="fail", t1=event["ts"],
                              p=([] if any(p[0] in PROVIDER_PILLS for p in kept) else [["failed", "fail"]]) + kept)
            self._set_agent("runtime", state="idle", doing="Watching the coder")
            return
        info = self.details.get(review.node, {})
        self_test = "self-test" in str(info.get("summary") or data.get("summary") or "").lower()
        info["self_test"] = self_test
        label = L.runtime_title(decision, wake=review.wake, self_test=self_test)
        icon = "alert" if decision in {"intervene", "restart", "pause"} else "watch"
        pill = {"intervene": ["sent to the coder", "runtime"], "restart": ["restart", "runtime"], "pause": ["paused the run", "runtime"],
                "noop": ["no action", "muted"], "approve": ["approved", "ok"], "deny": ["denied", "fail"],
                "complete": ["complete", "ok"]}.get(str(decision), [str(decision), "muted"])
        self._update_node(review.node, t=label.title, ts=label.source, st="ok", p=[pill] + self._kept_pills(review.node),
                          t1=event["ts"], i=icon, muted=1 if decision == "noop" else None)
        if decision in {"intervene", "restart", "pause"}:
            if decision == "intervene":
                self.pending_signal.append((review.node, "runtime", "signal", event["ts"], "intervene"))
            if decision == "pause":
                self.paused_by = "runtime"
        message = data.get("message")
        if decision == "intervene" and message:
            self._set_agent("runtime", state="idle", doing=f"Last: steps in ({L._clip(message, 60)})")
        else:
            self._set_agent("runtime", state="idle", doing="Watching the coder")

    def _on_completion_review_started(self, event: dict[str, Any]) -> None:
        self._start_review("completion", event, finished=False)

    def _on_completion_review_finished(self, event: dict[str, Any]) -> None:
        data = event["data"]
        review = self._review_node_for("completion", data.get("wake"), event)
        if review is None:
            # Without an activity log the review is recorded only when it ends. Its
            # packet names the readiness marker, whose time is known from events.
            ready_seq = data.get("ready_seq")
            ready_ts = data.get("ready_ts") if isinstance(data.get("ready_ts"), (int, float)) else None
            if ready_seq is not None and ready_seq != self.ready_seq:
                self._ready_from_sequence(ready_seq, {"ts": ready_ts if ready_ts is not None else event["ts"], "seq": ready_seq})
            if event["ts"] - (self.last_row_ts or event["ts"]) >= GAP_SECONDS:
                self._set_phase("Completion review", self.last_row_ts)
            self._gap_before_update(event["ts"], "waiting for completion review")
            review = self._start_review("completion", event, finished=True)
        self._merge_review_details(review, data)
        decision = data.get("decision")
        if decision is None:
            if data.get("status") == "error":
                attempt = data.get("attempt") or self.details[review.node].get("attempt")
                label = L.review_failed_title("completion", data.get("error"), attempt=attempt)
                review.finished = True
                review.decision = "error"
                self.last_failed_review = review
                kept = self._kept_pills(review.node)
                self._update_node(review.node, t=label.title, ts=label.source, st="fail", t1=event["ts"],
                                  p=([] if any(p[0] in PROVIDER_PILLS for p in kept) else [["failed", "fail"]]) + kept)
                self.active_reviews.pop("completion", None)
                self._set_agent("completion", state="sleeping", doing="Its review call failed")
            return
        if not review.finished:
            self._gap_before_update(event.get("ts"), "waiting for completion review")
        review.finished = True
        review.decision = decision
        self.active_reviews.pop("completion", None)
        attempt = data.get("attempt") or self.details[review.node].get("attempt")
        label = L.completion_title(decision, attempt)
        pill = {"accept": ["accept", "completion"], "return": ["send back", "warn"], "restart": ["restart", "runtime"]}.get(decision, [decision, "muted"])
        self._update_node(review.node, t=label.title, ts=label.source, st="ok", p=[pill] + self._kept_pills(review.node),
                          t1=event["ts"])
        if decision == "accept":
            self._set_agent("completion", state="done", doing=f"Accepted{f' attempt {attempt}' if attempt else ''}")
            max_runs = self.config.get("max_adversary_runs") or 0
            runs = self.adversary_runs
            if (not self.run.get("activity") and "adversary" in self.agents and runs < max_runs
                    and "adversary" not in self.active_reviews):
                self._start_review("adversary", {"ts": event["ts"], "data": {"wake": review.wake, "src": "inferred",
                                                                              "run": runs + 1, "max_runs": max_runs}},
                                   finished=False)
        elif decision == "return":
            self._set_agent("completion", state="sleeping", doing=f"Sent the work back{f' (attempt {attempt})' if attempt else ''}")
            self.pending_signal.append((review.node, "completion", "signal", event["ts"], "ret"))
            self._set_phase_after_return()
        else:
            self._set_agent("completion", state="sleeping", doing=f"Asked for a restart{f' (attempt {attempt})' if attempt else ''}")
        coder = self.agents.get("coder")
        if coder and coder.state == "waiting" and decision != "accept":
            self._set_agent("coder", state="working", doing="Reading the review")

    def _set_phase_after_return(self) -> None:
        self._fix_phase_pending = True

    def _ready_from_sequence(self, seq: int, event: dict[str, Any]) -> None:
        node = self.seq_nodes.get(seq)
        if node is not None and self.nodes[node].get("k") == "think":
            self._update_node(node, k="ready", i="ready", t=L.ready_title(again=self.ready_node is not None).title,
                              ts="template:ready", w=1)
            self.ready_node = node
            self.ready_seq = seq
            return
        coder = "revision" if "revision" in self.agents and self.agents["revision"].threads else "coder"
        self._ready_node(coder, {"ts": event["ts"], "seq": seq})

    def _on_completion_anchor(self, event: dict[str, Any]) -> None:
        data = event["data"]
        review = self.reviews.get(("completion", data.get("wake")))
        if review is not None:
            info = self.details[review.node]
            info["changed_files"] = data.get("changed_files")
            info["validations"] = data.get("validations")
            info["packet_mode"] = data.get("packet_mode")

    def _on_adversary_started(self, event: dict[str, Any]) -> None:
        self._start_review("adversary", event, finished=False)

    def _on_adversary_report(self, event: dict[str, Any]) -> None:
        """The adversary's raw report is written. What reaches the coder is the checker's to decide."""

        data = event["data"]
        review = self.active_reviews.get("adversary") or self._review_node_for("adversary", data.get("wake"), event)
        if review is None and self.last_review.get("adversary") is not None and self.details[self.last_review["adversary"].node].get("reported"):
            review = self.last_review["adversary"]  # the second record of the same report (log after activity)
        if review is None:
            review = self._start_review("adversary", event, finished=True)
        self._merge_review_details(review, data)
        info = self.details[review.node]
        if info.get("reported"):
            return
        info["reported"] = True
        if data.get("status") == "error":
            review.finished = True
            self.active_reviews.pop("adversary", None)
            self._update_node(review.node, t="Adversary could not finish", ts="template:adversary-error", st="fail",
                              p=[["failed", "fail"]], t1=event["ts"])
            self._set_agent("adversary", state="done", doing="Failed")
            return
        # Bello reads "candidate_finding" from the report itself: the adversary's own claim, checked next.
        findings = data.get("findings")
        label = L.adversary_report_title()
        pill = (["possible findings", "adversary"] if findings else ["no findings claimed", "muted"]) if findings is not None else None
        review.finished = True
        review.decision = "report"
        self.active_reviews.pop("adversary", None)
        self._update_node(review.node, t=label.title, ts=label.source, st="ok", t1=event["ts"],
                          p=([pill] if pill else []) + self._kept_pills(review.node))
        run, max_runs = data.get("run"), data.get("max_runs")
        self._set_agent("adversary", state="done", doing="Wrote its report" + (f" (run {run} of {max_runs})" if run and max_runs else ""))

    def _on_adversary_normalizing(self, event: dict[str, Any]) -> None:
        """The findings checker starts on the adversary's report: a small diamond of its own."""

        data = event["data"]
        adversary = self.last_review.get("adversary")
        if adversary is not None and not adversary.finished:
            # The report record did not come (or not yet); the checker starts only once it exists.
            self._update_node(adversary.node, t=L.adversary_report_title().title, ts="template:adversary-report", st="ok",
                              t1=event["ts"], p=self._kept_pills(adversary.node))
            adversary.finished = True
            self.active_reviews.pop("adversary", None)
            self._set_agent("adversary", state="done", doing="Wrote its report")
        known = self._review_node_for("checker", data.get("wake"), event)
        if known is not None and not known.finished:
            return
        self._start_review("checker", event, finished=False)

    def _on_adversary_normalized(self, event: dict[str, Any]) -> None:
        """The checker's decision: what of the adversary's report reaches the coder, if anything.

        Bello writes the wake line and the activity record of a decision before it checks that the
        decision still fits the run; a stale one is then refused (adversary/report_controller_failed)
        or discarded (stale_adversary_result_discarded). The decision is final with its log row, and
        it reached the coder only with the delivery, which draws the arrow.
        """

        data = event["data"]
        review = self.active_reviews.get("checker") or self._review_node_for("checker", data.get("wake"), event)
        last = self.last_review.get("checker")
        if review is None and last is not None and self.details[last.node].get("checked") \
                and (data.get("wake") is None or last.wake in {None, data.get("wake")}):
            review = last  # another record of the same decision (log, wake file)
        if review is None:
            review = self._start_review("checker", event, finished=True)
        info = self.details[review.node]
        self._merge_review_details(review, {**data, "decision": None})
        if data.get("reason"):
            info["checker_reason"] = data["reason"]
        src = data.get("src")
        if data.get("message") and _TEXT_RANK.get(str(src), 0) >= _TEXT_RANK.get(str(info.get("report_src")), 0):
            info["report_to_coder"] = data["message"]  # the log row keeps the full text; wake and activity may cut it
            info["report_src"] = src
        if src == "log":
            info["confirmed"] = True
        if info.get("outcome") in {"failed", "discarded"}:
            return
        if info.get("checked"):
            if info.get("outcome") == "forward":
                self._show_checker_outcome(review)  # a full text can make the counts known
            if src == "log" and not self.run.get("activity") and info.get("outcome") == "forward":
                self._checker_signal(review, event["ts"])
            return
        if data.get("status") == "error":
            self._checker_failed(review, event["ts"], reason=None)
            return
        forward = data.get("forward")
        if forward is None and data.get("message"):
            forward = True
        info["checked"] = True
        info["outcome"] = "forward" if forward else "nothing"
        review.finished = True
        review.decision = "findings" if forward else "none"
        self.active_reviews.pop("checker", None)
        self._update_node(review.node, st="ok", t1=event["ts"])
        self._show_checker_outcome(review)
        if forward and (src == "log" or not self.run.get("activity")):
            # Without an activity log no delivery is recorded: the coder's next step is where it landed.
            self._checker_signal(review, event["ts"])

    def _checker_signal(self, review: Review, ts: float | None) -> None:
        if self.run.get("activity") or self.details[review.node].get("signalled"):
            return
        self.details[review.node]["signalled"] = True
        counts = self.details[review.node].get("counts") or {}
        self._fix_phase_label = "Fixes" if counts.get("kept") or (counts.get("kept") is None and counts.get("findings_section")) else "Follow-up"
        self._fix_phase_pending = True
        self.pending_signal.append((review.node, "adversary", "signal", ts, "deliver"))

    def _on_adversary_discarded(self, event: dict[str, Any]) -> None:
        """``stale_adversary_result_discarded``: the run changed (a restart, a pause) while the adversary or the
        checker worked, so Bello threw the result away (completion.py)."""

        reason = str(event["data"].get("reason") or "")
        checker = reason.startswith("adversary report controller")
        review = self.last_review.get("checker" if checker and "skipped" not in reason else "adversary")
        if review is None:
            return
        info = self.details[review.node]
        info.update({"outcome": "discarded", "checked": True, "discarded": reason})
        review.finished = True
        review.decision = "discarded"
        self.active_reviews.pop(review.use_case, None)
        self.pending_signal = [signal for signal in self.pending_signal if signal[0] != review.node]
        if review.use_case == "checker":
            label = L.Label("Findings check discarded: the run changed meanwhile", "template:checker-discarded")
        elif "skipped" in reason:
            label = L.Label("Adversary's report not checked: the run changed meanwhile", "template:adversary-discarded")
        else:
            label = L.Label("Adversary's report discarded: the run changed meanwhile", "template:adversary-discarded")
        self._update_node(review.node, t=label.title, ts=label.source, st="info", p=[["discarded", "muted"]],
                          t1=self.nodes[review.node].get("t1") or event["ts"])
        self._set_agent(review.use_case, state="done", doing="Its result was discarded: the run changed meanwhile")

    def _show_checker_outcome(self, review: Review) -> None:
        info = self.details[review.node]
        forward = info.get("outcome") == "forward"
        text = info.get("report_to_coder")
        # The wake file keeps 4,000 characters of it with no mark; the log row keeps it whole.
        cut = info.get("report_src") == "wakes" and isinstance(text, str) and len(text) >= 3990
        counts = _report_counts(text) if forward and not cut else None
        info["counts"] = counts
        info["finding_count"] = counts.get("kept") if counts else None
        label = L.checker_title(forward, counts)
        if not forward:
            pill = ["nothing sent", "muted"]
        elif counts and counts.get("kept"):
            pill = [L.plural(counts["kept"], "finding"), "adversary"]
        elif counts and counts.get("observations"):
            pill = [L.plural(counts["observations"], "observation"), "warn"]
        else:
            pill = ["sent to the coder", "warn"]
        self._update_node(review.node, t=label.title, ts=label.source, p=[pill] + self._kept_pills(review.node))
        self._set_agent("checker", state="done", doing=label.title.removeprefix("Findings checked: ").capitalize()
                        if forward or counts else "Sent nothing to the coder")

    def _checker_failed(self, review: Review, ts: float | None, *, reason: str | None) -> None:
        """No usable decision from the checker. Bello never sends the raw report then: the run ends."""

        info = self.details[review.node]
        info["checked"] = True
        info["refused"] = info.get("outcome") in {"forward", "nothing"}  # it decided; Bello refused the decision
        info["outcome"] = "failed"
        if reason:
            info["failure"] = reason
        review.finished = True
        review.decision = "error"
        self.active_reviews.pop("checker", None)
        label = L.checker_failed_title(final=reason is not None)
        self._update_node(review.node, t=label.title, ts=label.source, st="fail", p=[["failed", "fail"]],
                          t1=ts if self.nodes[review.node].get("t1") is None else self.nodes[review.node]["t1"])
        self._set_agent("checker", state="done", doing="Failed: the raw report was not sent to the coder")

    def _on_adversary_limit(self, event: dict[str, Any]) -> None:
        data = event["data"]
        run, max_runs = data.get("run"), data.get("max_runs")
        self._set_agent("adversary", doing=f"Done, {run} of {max_runs} runs used" if run and max_runs else "Run limit reached")

    # --- reviewer threads' own steps (commands run by completion review, adversary probes)
    def _review_of(self, agent_id: str, thread: str | None) -> Review | None:
        """The check a reviewer's thread worked for: the one under way, else the latest one bound to that thread.

        The runtime also judges approvals on threads of its own with no check record; their steps belong to none.
        """

        active = self.active_reviews.get(agent_id)
        if active is not None and (not thread or not active.threads or thread in active.threads):
            return active
        last = self.last_review.get(agent_id)
        if last is not None and (not thread or thread in last.threads or (not last.threads and active is None)):
            return last
        return None

    def _reviewer_step(self, agent_id: str, data: dict[str, Any], event: dict[str, Any], finished: bool) -> None:
        """A reviewer's own item: one row of its own for the terminal (``rv``: never a key step), and, once it
        finished, a step folded into its check's details, as before.

        A tool step's row comes when it starts and is completed when it ends; its title is made once, so a
        command the reviewer runs again still reads "Rerun". A message is a row when it is complete, except a
        structured answer (the check's own row says it) and the last message of a check, folded into the check
        when the check ends (``_fold_answer``).
        """

        thread = (event.get("actor") or {}).get("thread")
        review = self._review_of(agent_id, thread)
        item_type = data.get("type")
        if item_type in {"reasoning", "userMessage", "hookPrompt"}:
            return
        rv = review.node if review is not None else "-"
        ts = event.get("ts")
        if item_type == "agentMessage":
            text = str(data.get("text") or "")
            if not finished or not text.strip():
                return
            if review is not None:
                self.details[review.node]["last_message"] = text[:600]
            label = L.message_title(text)
            if label.source == "template:message-structured":
                return
            node_id = self._add_node(agent_id, "think", label, ts, shape="ring", status="ok", icon="think",
                                     details={"message": text, "message_chars": data.get("text_chars"), "item": data.get("item"),
                                              "seq": event.get("seq")},
                                     skey=f"item:{thread}:{data.get('item')}" if thread and data.get("item") else None, rv=rv)
            if review is not None:
                self.reviewer_last[review.node] = node_id
            return
        key = (str(thread or ""), str(data.get("item") or ""))
        known = self.reviewer_items.get(key) if key[1] else None
        if known is None:
            kind, label, icon = self._item_kind_and_title(agent_id, data)
            if kind is None:
                return
            node_id = self._add_node(agent_id, kind, label, ts, shape="dot", status="run" if not finished else self._item_status(data),
                                     icon=icon, pills=self._item_pills(data, finished), t1=ts if finished else None,
                                     details=self._item_details(agent_id, data, event),
                                     skey=f"item:{key[0]}:{key[1]}" if key[0] and key[1] else None, rv=rv)
            if key[1]:
                self.reviewer_items[key] = (node_id, kind, label)
        else:
            node_id, kind, label = known
            if finished:
                info = self.details.setdefault(node_id, {})
                info.update({name: value for name, value in self._item_details(agent_id, data, event).items() if value is not None})
                self._update_node(node_id, st=self._item_status(data), t1=ts, p=self._item_pills(data, True))
        if review is not None:
            self.reviewer_last[review.node] = node_id
        if not finished or review is None:
            return
        self.reviewer_items.pop(key, None)
        info = self.details[review.node]
        steps = info.setdefault("steps", [])
        steps.append({"title": label.title, "status": self._item_status(data), "ts": event["ts"],
                      "command": data.get("command"), "exit": data.get("exit"), "output_tail": data.get("output_tail")})
        if len(steps) > 200:
            del steps[:-200]
        review.steps += 1
        node = self.nodes[review.node]
        pills = [pill for pill in node.get("p", []) if not pill[0].endswith(" commands") and not pill[0].endswith(" steps")
                 and not pill[0].endswith(" step")]
        pills.append([L.plural(review.steps, "step"), "muted"])
        self._update_node(review.node, p=pills)

    def _fold_answer(self, review: Review) -> None:
        """A check ended: when its reviewer's last row is a message, that message is its answer (the report the
        check's row stands for). It stays in the log, marked ``ans``, and the terminal shows the check instead."""

        last = self.reviewer_last.pop(review.node, None)
        if last and self.nodes.get(last, {}).get("k") == "think":
            self._update_node(last, ans=1)

    # --- approvals
    def _item_ref(self, thread: str | None, item: str | None) -> ItemRef | None:
        if not item:
            return None
        if thread and (thread, item) in self.item_nodes:
            return self.item_nodes[(thread, item)]
        for (t, i), ref in self.item_nodes.items():
            if i == item:
                return ref
        return None

    def _on_approval_requested(self, event: dict[str, Any]) -> None:
        data = event["data"]
        thread = (event.get("actor") or {}).get("thread")
        ref = self._item_ref(thread, data.get("item"))
        agent_id = self._agent_for_thread(thread, event)
        if agent_id in REVIEWERS:
            # The adversary asks to leave its disposable copy: part of its attack, never sent to the coder.
            self._reviewer_approval(agent_id, data, requested=True)
            return
        if ref is None and agent_id is not None:
            # Older runs: the approval request is the only record of this command.
            command = data.get("command")
            label = L.command_title(command) if command else L.Label("Ask for approval", "template:approval-request")
            kind = {"read": "read", "search": "search", "list": "list", "fetch": "web", "write": "write"}.get(
                L.command_shape(command).kind if command else "run", "exec")
            node_id = self._add_node(agent_id, kind, label, event["ts"], status="run", icon=kind if kind != "exec" else "exec",
                                     pills=[["waiting for approval", "warn", 1]],
                                     details={"command": command, "item": data.get("item"), "src": "approval",
                                              "said_before": self.last_message.get(agent_id)})
            if data.get("item") and thread:
                self.item_nodes[(thread, data["item"])] = ItemRef(node_id)
            if command:
                self.approvals_by_command.append((command, ItemRef(node_id)))
            self._agent_doing_from(agent_id, node_id)
            return
        if ref is None:
            return
        if data.get("command"):
            self.approvals_by_command.append((data["command"], ref))
        node = self.nodes[ref.node]
        pills = [pill for pill in node.get("p", []) if pill[0] != "running"] + [["waiting for approval", "warn", 1]]
        self._update_node(ref.node, p=pills)
        self.details[ref.node]["approval_command"] = data.get("command")

    def _on_approval_resolved(self, event: dict[str, Any]) -> None:
        data = event["data"]
        thread = (event.get("actor") or {}).get("thread")
        ref = self._item_ref(thread, data.get("item"))
        self._approval_outcome(ref, thread, data, event, decision="deny" if data.get("denied") else "approve", by=data.get("by"))

    def _on_approval_reviewed(self, event: dict[str, Any]) -> None:
        data = event["data"]
        thread = (event.get("actor") or {}).get("thread")
        asker = next((self.reviewer_requests[key] for key in (data.get("request"), data.get("item")) if key in self.reviewer_requests), None)
        if asker is not None:
            decision = data.get("decision")
            self._reviewer_approval(asker, data, decision=decision, by="runtime",
                                    denied=decision in {"deny", "decline", "cancel", "abort", "denied"})
            return
        ref = self._item_ref(thread, data.get("item"))
        if ref is None and data.get("command"):
            # Wake records name the command, not the item: match the latest request for it.
            for index in range(len(self.approvals_by_command) - 1, -1, -1):
                command, candidate = self.approvals_by_command[index]
                if command == data["command"]:
                    ref = candidate
                    del self.approvals_by_command[index]
                    break
        self._approval_outcome(ref, thread, data, event, decision=data.get("decision"), by="runtime")

    def _approval_outcome(self, ref: ItemRef | None, thread: str | None, data: dict[str, Any], event: dict[str, Any], *,
                          decision: str | None, by: str | None) -> None:
        denied = decision in {"deny", "decline", "cancel", "abort", "denied"}
        agent_id = self._agent_for_thread(thread, event) if thread else None
        if agent_id in REVIEWERS:
            self._reviewer_approval(agent_id, data, decision=decision, by=by, denied=denied)
            return
        if ref is not None:
            node = self.nodes[ref.node]
            info = self.details[ref.node]
            if info.get("approval_done"):
                info.setdefault("approval", {}).update({k: v for k, v in data.items() if v is not None})
                return
            info["approval_done"] = True
            info["approval"] = {"decision": decision, "by": by, "reason": data.get("reason"), "wake": data.get("wake")}
            pill = ["denied", "fail"] if denied else [f"approved by {by or 'policy'}", "ok"]
            info["approval_pill"] = pill
            pills = [p for p in node.get("p", []) if not p[0].startswith("waiting for approval")] + [pill]
            status = node.get("st")
            if status == "run" and info.get("src") == "approval":
                status = "fail" if denied else "ok"
            self._update_node(ref.node, p=pills, st="deny" if denied else status)
        if not denied:
            return
        command = data.get("command") or (self.details[ref.node].get("command") if ref else None)
        once = (data.get("request") or data.get("item") or (ref.node if ref else None) or command or "", by)
        if once in self.denials_drawn:
            return  # the wake record and the activity record of the same denial
        self.denials_drawn.add(once)
        details = {"decision": "deny", "reason": data.get("reason"), "command": command, "by": by or "policy", "wake": data.get("wake")}
        if data.get("reason"):
            self.denial_reasons.append(_plain_text(data["reason"]))  # Bello hands this reason to the coder as it is
        if by == "runtime":
            # The runtime model judged the request.
            node_id = self._add_node("runtime", "deny", L.runtime_title("deny", command=command), event["ts"], lane=WATCH,
                                     shape="diamond", status="deny", icon="deny", denied=True, pills=[["denied", "fail"]],
                                     details=details)
        else:
            # Bello's own rules (hard rules, runtime supervision off, no answer in time): no model decided.
            node_id = self._add_node("system", "deny", L.policy_deny_title(command, data.get("reason")), event["ts"], lane=WATCH,
                                     shape="diamond-sm", status="deny", icon="deny", denied=True, color="fail",
                                     pills=[["denied", "fail"]], details=details,
                                     graph=str(self.nodes[ref.node].get("a")) if ref is not None else "coder")
        if ref is not None:
            self._edge(node_id, ref.node, "signal", "runtime" if by == "runtime" else "fail", "deny")

    def _reviewer_approval(self, agent_id: str, data: dict[str, Any], *, requested: bool = False, decision: str | None = None,
                           by: str | None = None, denied: bool = False) -> None:
        """A reviewer's request to leave its sandbox (the adversary's copy): kept on its own check."""

        for known in (data.get("request"), data.get("item")):
            if known:
                self.reviewer_requests[str(known)] = agent_id
        review = self._review_of(agent_id, data.get("thread"))
        if review is None:
            return
        info = self.details[review.node]
        entries = info.setdefault("approvals", [])
        key = data.get("request") or data.get("item") or data.get("command")
        entry = next((e for e in entries if key is not None and e.get("key") == key), None)
        if entry is None and not requested:
            entry = next((e for e in entries if e.get("decision") is None and data.get("command") in {None, e.get("command")}), None)
        if entry is None:
            entry = {"key": key, "command": data.get("command"), "decision": None}
            entries.append(entry)
        if data.get("command") and not entry.get("command"):
            entry["command"] = data["command"]
        if requested:
            return
        if entry.get("decision") is not None:
            return  # the second record of the same answer
        entry.update({"decision": "deny" if denied else "approve", "by": by or "policy", "reason": data.get("reason")})
        denials = sum(1 for e in entries if e.get("decision") == "deny")
        approvals = sum(1 for e in entries if e.get("decision") == "approve")
        pills = [pill for pill in self.nodes[review.node].get("p", []) if not re.match(r"^\d+ requests? (denied|approved)$", str(pill[0]))]
        if denials:
            pills.append([L.plural(denials, "request") + " denied", "fail"])
        if approvals:
            pills.append([L.plural(approvals, "request") + " approved", "muted"])
        self._update_node(review.node, p=pills)

    # --- milestones from the activity log
    def _on_mark_ready(self, event: dict[str, Any]) -> None:
        seq = event["data"].get("seq")
        if isinstance(seq, int) and seq in self.seq_nodes:
            node = self.seq_nodes[seq]
            if self.nodes[node].get("k") == "ready":
                self.ready_node = node
                return
            if self.nodes[node].get("k") == "think":
                self._update_node(node, k="ready", i="ready", t=L.ready_title(again=self.ready_node is not None).title,
                                  ts="template:ready", w=1)
                self.ready_node = node
                return
        coder = "revision" if "revision" in self.agents and self.agents["revision"].threads else "coder"
        self._ready_node(coder, event)

    def _unpaired_row(self, ts: float | None, flag: str) -> str | None:
        """The coder's latest row when it is a Goal continuation (``flag`` "goal") or Bello's reminder ("reminder")
        not yet paired with its other record."""

        coder = self.agents.get("revision") if "revision" in self.agents and self.agents["revision"].threads else self.agents.get("coder")
        last = coder.last_node if coder else None
        info = self.details.get(last or "", {})
        node = self.nodes.get(last or "", {})
        if not last or not info.get(flag) or info.get("paired"):
            return None
        if ts is not None and node.get("t0") is not None and abs(ts - node["t0"]) > 30:
            return None
        return last

    def _on_mark_deliver(self, event: dict[str, Any]) -> None:
        data = event["data"]
        text = str(data.get("text") or "")
        source, title, color = self._delivery_source(text)
        if source in {"goal", "reminder"}:
            last = self._unpaired_row(event["ts"], source)
            if last is not None:
                # The goal/auto_next or completion/no_marker_nudge event came first: the same message.
                self.details[last].update({"message": text, "message_chars": data.get("chars"), "paired": True})
                return
        if source == "user":
            self.pending_user_text = None
        coder = "revision" if "revision" in self.agents and self.agents["revision"].threads and self.agents["revision"].state != "sleeping" else "coder"
        checker = self.last_review.get("checker")
        if source == "adversary" and checker is not None and not self.details[checker.node].get("signalled"):
            # The checked report reached the coder: Bello's delivery is the proof, and the arrow starts at the check.
            counts = self.details[checker.node].get("counts") or {}
            self.details[checker.node]["signalled"] = True
            self._fix_phase_pending = True
            self._fix_phase_label = "Fixes" if counts.get("kept") or (counts.get("kept") is None and counts.get("findings_section")) else "Follow-up"
            self.pending_signal = [signal for signal in self.pending_signal if signal[0] != checker.node]
            self.pending_signal.append((checker.node, "adversary", "signal", event["ts"], "deliver"))
        if getattr(self, "_fix_phase_pending", False) and source in {"completion", "adversary"}:
            self._fix_phase_pending = False
            self._set_phase(getattr(self, "_fix_phase_label", "Fixes"), event["ts"])
        template = "template:no-marker-reminder" if source == "reminder" else "template:deliver"
        node_id = self._add_node(coder, "recv", L.Label(title, template), event["ts"], shape="ring", status="ok", icon="recv",
                                 details={"message": text, "message_chars": data.get("chars"), "source": source,
                                          "new_turn": data.get("new_turn"), "goal": source == "goal" or None,
                                          "reminder": source == "reminder" or None,
                                          "from_user": source == "user" or None,
                                          "text": "Bello passed your message on to the coder (runtime supervision is off)."
                                          if source == "user" else REMINDER_TEXT if source == "reminder"
                                          else "Bello delivered this message to the coder."})
        self._take_signals(node_id)
        self._set_agent(coder, state="working", doing=_ing(title))
        if source == "runtime" and "runtime" in self.agents:
            self._set_agent("runtime", doing="Watching the coder")

    def _delivery_source(self, text: str) -> tuple[str, str, str]:
        def matches(node: str | None, *keys: str) -> bool:
            if not node:
                return False
            info = self.details.get(node, {})
            for key in keys:
                value = info.get(key)
                if isinstance(value, str) and value and (value[:120] in text or text[:120] in value):
                    return True
            return False

        runtime = self.last_review.get("runtime")
        completion = self.last_review.get("completion")
        checker = self.last_review.get("checker")
        if checker and matches(checker.node, "report_to_coder", "message"):
            counts = self.details.get(checker.node, {}).get("counts") or {}
            if counts.get("kept") == 0 or (counts.get("kept") is None and not counts.get("findings_section")
                                           and counts.get("observations_section")):
                return "adversary", "Read the adversary's observations", "adversary"
            return "adversary", "Read the adversary's findings", "adversary"
        if completion and matches(completion.node, "message"):
            return "completion", "Read the review's notes", "completion"
        if runtime and matches(runtime.node, "message"):
            return "runtime", "Read the runtime intervention", "runtime"
        pending = self.pending_user_text
        delivered = _plain_text(text)
        if pending is not None and (delivered == pending or (delivered.endswith("…") and pending.startswith(delivered[:-1].rstrip()))):
            # Runtime supervision is off: Bello hands what you typed straight to the coder (controller.py).
            return "user", "Read your message", "coder"
        lowered = text.lower()
        if ("denied" in lowered and "approval" in lowered) or (delivered and delivered in self.denial_reasons[-20:]):
            return "approval", "Read why an action was denied", "runtime"
        if text.startswith(NO_MARKER_REMINDER):
            return "reminder", REMINDER_TITLE, "coder"
        if text.startswith(("Continue toward the original Goal", "Goal mode: maintain a concise GOAL_MAP.md")) \
                or ("goal" in lowered and ("continue" in lowered or "next" in lowered)):
            return "goal", "Goal: keep going", "coder"
        return "bello", "Get a message from Bello", "coder"

    def _on_mark_restart(self, event: dict[str, Any]) -> None:
        """Bello is about to restart the coder. On the runtime's path it writes this before it checks the
        restart cap, so the divider waits for the new generation's coder (G17)."""

        data = event["data"]
        self.pending_restart = {"reason": data.get("reason"), "generation": (data.get("generation") or 0) + 1}

    def _restart_happened(self, generation: int | None, ts: float | None) -> None:
        pending = self.pending_restart
        if pending is None or (generation is not None and pending["generation"] is not None and generation < pending["generation"]):
            return
        self.pending_restart = None
        self._restart_divider(pending["reason"], pending["generation"], ts)

    def _restart_divider(self, reason: str | None, generation: int | None, ts: float | None) -> None:
        key = (generation, (reason or "")[:80])
        if key in self.restart_keys:
            return
        self.restart_keys.add(key)
        label = L.restart_title(generation, reason)
        node_id = self._add_node("system", "restart", label, ts, lane=CODER, status="info", icon="restart",
                                 details={"reason": reason, "generation": generation,
                                          "text": "Bello restarted the coder with a fresh context. A new generation begins."})
        self._update_node(node_id, h="div")
        self.latest_restart = node_id
        self.phase = "Coding"
        self.ready_node = None

    # --- subagents (activity log)
    def _on_subagent_spawned(self, event: dict[str, Any]) -> None:
        data = event["data"]
        child = data.get("child")
        parent = data.get("parent")
        if not child:
            return
        agent_id = self.thread_agent.get(child)
        if agent_id is None:
            actor = {"thread": child, "parent": parent, "model": data.get("model"), "effort": data.get("effort")}
            agent_id = self._agent_for_thread(child, {"ts": event["ts"], "actor": actor})
        if agent_id is None or not agent_id.startswith("sub:"):
            return
        message = data.get("message")
        agent = self.agents[agent_id]
        agent.task = message
        agent.task_version += 1
        self._set_agent(agent_id, model=agent.model or data.get("model"), engine=agent.engine or L_engine(data.get("model")),
                        effort=agent.effort or data.get("effort"))
        self._op(["agent", agent.wire()])
        start = self.sub_start.get(agent_id)
        excerpt = L.task_excerpt(message) if message else ""
        if excerpt:
            self._set_agent(agent_id, subtitle=excerpt)
        if start is not None and message:
            self._update_node(start, sub=excerpt or None)
            self.details[start]["task"] = message
            self.details[start]["task_chars"] = data.get("message_chars")
        spawn = self._spawn_for_child(agent_id)
        if spawn is not None:
            tasks = self.details[spawn].setdefault("tasks", {})
            tasks[agent_id] = message

    def _spawn_for_child(self, agent_id: str) -> str | None:
        start = self.sub_start.get(agent_id)
        for edge in self.edge_index.get(start or "", []):
            if edge["k"] == "spawn" and edge["to"] == start:
                return edge["f"]
        return None

    def _on_subagent_wait(self, event: dict[str, Any]) -> None:
        """Bello's mark of a wait for subagents (wait_agent in its tool host): the agent waits for their results."""

        agent_id = self._agent_for_thread((event.get("actor") or {}).get("thread"), event)
        agent = self.agents.get(agent_id or "")
        if agent is None or agent.role not in WORKER_ROLES or not isinstance(event.get("ts"), (int, float)):
            return
        self.timeline.wait(agent.id, agent.role, event["ts"], ended=event["data"].get("phase") == "ended")

    def _on_subagent_message_in(self, event: dict[str, Any]) -> None:
        data = event["data"]
        agent_id = self.thread_agent.get(data.get("child") or "")
        if agent_id is None:
            return
        self._add_node(agent_id, "recv", L.Label("Get a new message from its parent", "template:child-message"), event["ts"],
                       shape="ring", status="ok", icon="recv", details={"message": data.get("message")})
        self.timeline.resumed(agent_id, event["ts"])

    def _on_subagent_result(self, event: dict[str, Any]) -> None:
        data = event["data"]
        child_agent = self.thread_agent.get(data.get("child") or "")
        parent_agent = self._agent_for_thread(data.get("parent"))
        if child_agent is None or parent_agent is None:
            return
        child = self.agents[child_agent]
        if not data.get("messages") and not data.get("text"):
            return
        if child.result_delivered and child.last_node and self.nodes[child.last_node].get("k") == "send":
            return
        last = child.last_node
        if last and self.nodes[last].get("k") == "think":
            parent_name = "the coder" if parent_agent in {"coder", "revision"} else self.agents[parent_agent].name.lower()
            title = self.nodes[last].get("t", "")
            self._update_node(last, k="send", i="send", t=f"Send to {parent_name}: {title}", ts="template:subagent-send+message")
        child_thread = data.get("child") or child_agent
        self.results_seen[child_thread] = self.results_seen.get(child_thread, 0) + 1
        recv = self._add_node(parent_agent, "recv", L.receive_result_title(child.name),
                              event["ts"], shape="ring", status="ok", icon="recv",
                              details={"message": data.get("text"), "message_chars": data.get("text_chars"),
                                       "result_from": child_agent, "text": f"The result of {child.name} arrived."},
                              skey=f"result:{child_thread}:{self.results_seen[child_thread]}", names=child_agent)
        self._edge(last, recv, "result", "subagent")
        child.result_delivered = True
        self.result_node[child_agent] = child.last_node
        self.timeline.delivered(child_agent, event["ts"])
        self._set_agent(child_agent, state="closed" if child.closed else "idle",
                        doing="Delivered its result" if not child.closed else "Closed after delivering the result")

    def _on_subagent_closed(self, event: dict[str, Any]) -> None:
        agent_id = self.thread_agent.get(event["data"].get("child") or "")
        if agent_id is None:
            return
        agent = self.agents[agent_id]
        self.timeline.delivered(agent_id, event.get("ts"))
        self._set_agent(agent_id, closed=True, state="closed",
                        doing="Closed after delivering the result" if agent.result_delivered else "Closed")

    # --- Smart Execution batches: tool steps of one agent that run side by side
    def _tool_started(self, agent_id: str, node_id: str, *, joins: str | None = None) -> None:
        running = self.running_tools.setdefault(agent_id, set())
        # A command Bello's record already put in a batch stays there; it does not start another one.
        others = sorted((row for row in running if row in self.nodes and row != node_id
                         and not self.details.get(self.nodes[row].get("bt") or "", {}).get("recorded")), key=self._index)
        running.add(node_id)
        if joins is not None and joins in self.nodes:
            # Its batch is known: it waited in it for a slot (the batch stayed open for it), or Bello's batch
            # record already counted it in before its own record came.
            self._batch_member(joins, node_id)  # it runs only now: a batch shown as over runs again until it ends
            return
        if not others:
            return
        batch = self.open_batch.get(agent_id)
        if batch is not None and self.details.get(batch, {}).get("recorded"):
            batch = None  # Bello's record closed its group (a member may still run): a new group starts a batch of its own
        if batch is None or batch not in self.nodes:
            self._open_batch(agent_id, others + [node_id])
        else:
            self._batch_member(batch, node_id)

    def _tool_finished(self, agent_id: str, node_id: str) -> None:
        running = self.running_tools.get(agent_id)
        if not running or node_id not in running:
            return
        running.discard(node_id)
        # A command that joined its batch after Bello's record (which came first): the batch ends with it.
        member_of = self.nodes[node_id].get("bt")
        if member_of in self.nodes:
            self._end_batch_if_done(member_of)
        # A command still waiting for its slot belongs to its batch: the batch stays open until that one ran.
        self._settle_batch(agent_id)

    def _open_batch(self, agent_id: str, members: list[str]) -> str:
        agent = self.agents[agent_id]
        t0 = min(self.nodes[row]["t0"] for row in members)
        label = L.batch_title([self.nodes[row]["k"] for row in members])
        batch = self._add_node(agent_id, "batch", label, t0, status="run", icon="batch", pills=[["running", "muted", 1]],
                               details={"members": list(members), "text": "Smart Execution ran these tool calls of one turn "
                                        "side by side instead of one after the other."})
        self.nodes[batch]["bm"] = list(members)
        self._op(["upd", batch, {"bm": list(members)}])
        previous = self.open_batch.get(agent_id)
        self.open_batch[agent_id] = batch
        for row in members:
            old = self.nodes[row].get("bt")
            if old and old != batch:
                self._leave_batch(old, row)
            self._update_node(row, bt=batch)
            if self.nodes[row].get("k") == "exec":
                self.timeline.command(agent_id, agent.role, row, self.nodes[row].get("t0"), self.nodes[row].get("t1"), batch)
        self.timeline.batch(agent_id, agent.role, batch, t0, None, len(members))
        if previous and previous != batch:
            self._end_batch_if_done(previous)  # the open batch it replaces (Bello recorded its group) ends with its members
        waiting = self.waiting_jobs.get(agent_id)
        if waiting:
            # Commands of this turn already waiting for a slot (their queue record came first) wait in it.
            for entry in waiting.values():
                if entry["batch"] is None and self._takes_waiting(batch, entry):
                    entry["batch"] = batch
            self._show_waiting(batch, agent_id)
        return batch

    def _batch_member(self, batch: str, row: str) -> None:
        members = self.details[batch].setdefault("members", [])
        if row in members:
            return
        old = self.nodes[row].get("bt")
        if old and old != batch:
            self._leave_batch(old, row)
        members.append(row)
        agent = self.agents.get(str(self.nodes[batch].get("a")))
        label = L.batch_title([self.nodes[member]["k"] for member in members])
        self._update_node(batch, bm=list(members), t=label.title, ts=label.source)
        self._update_node(row, bt=batch)
        if agent is not None:
            node = self.nodes[row]
            if node.get("k") == "exec":
                self.timeline.command(agent.id, agent.role, row, node.get("t0"), node.get("t1"), batch)
            self.timeline.batch(agent.id, agent.role, batch, self.nodes[batch]["t0"], self.nodes[batch].get("t1"), len(members))
            if self.nodes[row].get("t1") is None:
                self._reopen_batch(batch, agent.id)
            elif self.nodes[batch].get("st") != "run":
                self._close_batch(batch)  # counted again with the new member: its end and its failures

    def _reopen_batch(self, batch: str, agent_id: str) -> None:
        """A batch shown as over gets a member that still runs: it runs again until its members ended."""

        node = self.nodes[batch]
        if node.get("st") == "run":
            return
        pills = [pill for pill in node.get("p", []) if pill[0] != "running"] + [["running", "muted", 1]]
        self._update_node(batch, st="run", t1=None, p=pills)
        agent = self.agents.get(agent_id)
        if agent is not None:
            self.timeline.batch(agent_id, agent.role, batch, node["t0"], None, len(self.details[batch].get("members", [])))

    def _leave_batch(self, batch: str, row: str) -> None:
        """A row moves to another batch: the old one no longer counts it, and ends if nothing of it runs."""

        info = self.details.get(batch)
        if info is None or batch not in self.nodes or row not in info.get("members", []):
            return
        members = [member for member in info["members"] if member != row]
        info["members"] = members
        patch: dict[str, Any] = {"bm": list(members)}
        if members:
            label = L.batch_title([self.nodes[member]["k"] for member in members if member in self.nodes])
            patch.update(t=label.title, ts=label.source)
        self._update_node(batch, **patch)
        self._end_batch_if_done(batch)

    def _end_batch_if_done(self, batch: str) -> None:
        """A batch that is not its agent's open one (it ran again for a late member) ends with its last member."""

        node = self.nodes.get(batch)
        if node is None or node.get("st") != "run" or self.open_batch.get(str(node.get("a"))) == batch:
            return
        if all(self.nodes[row].get("t1") is not None for row in self.details[batch].get("members", []) if row in self.nodes):
            self._close_batch(batch)

    def _close_batch(self, batch: str) -> None:
        members = [row for row in self.details[batch].get("members", []) if row in self.nodes]
        ends = [self.nodes[row].get("t1") for row in members if self.nodes[row].get("t1") is not None]
        t1 = max(ends) if ends else self.nodes[batch]["t0"]
        failed = sum(1 for row in members if self.nodes[row].get("st") == "fail")
        # Counted again at every close: a batch can close again after a late member ended.
        pills = [pill for pill in self.nodes[batch].get("p", []) if pill[0] != "running"
                 and not (pill[1] == "fail" and pill[0].endswith(" failed"))]
        if failed:
            pills.append([f"{failed} failed", "fail"])
        self._update_node(batch, st="ok", t1=t1, p=pills)
        agent = self.agents.get(str(self.nodes[batch].get("a")))
        if agent is not None:
            self.timeline.batch(agent.id, agent.role, batch, self.nodes[batch]["t0"], t1, len(members))

    def _on_coder_batch(self, event: dict[str, Any]) -> None:
        """Bello's record of a Smart Execution batch: which calls ran side by side and how long each waited for a slot."""

        data = event["data"]
        thread = (event.get("actor") or {}).get("thread")
        agent_id = self._agent_for_thread(thread, event)
        agent = self.agents.get(agent_id or "")
        if agent is None:
            return
        calls = [call for call in data.get("calls") or [] if isinstance(call, dict)]
        waiting = self.waiting_jobs.get(agent.id)
        if waiting:
            # The record comes after every call of the batch ended: none of them waits any more.
            touched = {entry["batch"] for entry in waiting.values() if entry["batch"] in self.nodes}
            for call in calls:
                waiting.pop(str(call.get("item") or ""), None)
            for batch in touched:
                self._show_waiting(batch, agent.id)
        if agent.role not in WORKER_ROLES:
            review = self._review_of(agent.id, thread)
            if review is not None:
                self.details[review.node].setdefault("batches", []).append({"count": data.get("count"), "queued": data.get("queued")})
            return
        rows: list[str] = []
        call_of: dict[str, dict[str, Any]] = {}
        unseen: list[tuple[str, str]] = []
        for call in calls:
            ref = self.item_nodes.get((thread or "", str(call.get("item") or "")))
            if ref is not None and ref.node in self.nodes and ref.node not in rows:
                rows.append(ref.node)
                call_of[ref.node] = call
            elif ref is None and call.get("item"):
                unseen.append((thread or "", str(call["item"])))
        if len(rows) < 2:
            # The calls' own records have not come yet (the controller's queue lags): try again as they do.
            for key in unseen:
                self.pending_batch_records[key] = event
            while len(self.pending_batch_records) > 2000:
                self.pending_batch_records.pop(next(iter(self.pending_batch_records)))
            self._settle_batch(agent.id)
            return
        batch = next((self.nodes[row].get("bt") for row in rows if self.nodes[row].get("bt") in self.nodes), None)
        if batch is None:
            batch = self._open_batch(agent.id, rows)
            if self.open_batch.get(agent.id) == batch and not self.running_tools.get(agent.id):
                self.open_batch.pop(agent.id, None)
                self._close_batch(batch)
        for row in rows:
            if self.nodes[row].get("bt") != batch:
                self._batch_member(batch, row)
        for row in rows:
            call = call_of.get(row)
            if call is not None and isinstance(call.get("queued_ms"), int):
                self._update_node(row, q=call["queued_ms"])
                self.details[row]["queued_ms"] = call["queued_ms"]
        info = self.details[batch]
        info.update({"recorded": True, "count": data.get("count"), "parallel": data.get("parallel"), "queued": data.get("queued"),
                     "batch_t0": data.get("t0"), "batch_t1": data.get("t1")})
        # Bello's record lists every call of this batch: a command waiting in it and not listed belongs to a later group.
        listed = {str(call.get("item") or "") for call in calls}
        for item, entry in (self.waiting_jobs.get(agent.id) or {}).items():
            if entry["batch"] == batch and item not in listed:
                entry["batch"] = None
        self._show_waiting(batch, agent.id)
        queued = data.get("queued") or 0
        pills = [pill for pill in self.nodes[batch].get("p", []) if not pill[0].endswith("waited for a slot")]
        if queued:
            pills.append([f"{queued} waited for a slot", "muted"])
        self._update_node(batch, p=pills)
        # Calls whose own records have not come yet (the controller's queue lags): they join it when they do.
        for key in unseen:
            self.late_members[key] = batch
        while len(self.late_members) > 2000:
            self.late_members.pop(next(iter(self.late_members)))
        self._settle_batch(agent.id)

    # --- wake checks: Bello checked a coder action for runtime wake triggers and nothing fired
    def _wake_check(self, node_id: str | None, trace: dict[str, Any], ts: float | None) -> None:
        if trace.get("should_wake_runtime_supervisor") or ts is None:
            return
        if node_id is not None and node_id in self.ticked:
            return
        if node_id is not None:
            self.ticked.add(node_id)
        self.tick_counter += 1
        tick_id = f"w{self.tick_counter}"
        action = self.nodes.get(node_id or "", {}).get("t")
        title = f"Wake check after {action}: no trigger" if action else "Wake check: no trigger"
        wire = {"id": tick_id, "h": "tick", "a": "runtime", "k": "wcheck", "i": "watch", "t": title, "t0": ts, "of": node_id}
        self.nodes[tick_id] = wire
        self.details[tick_id] = {"trace": dict(trace), "of": node_id,
                                 "text": "Bello checked this coder action against the runtime's wake triggers. Nothing fired, "
                                         "so no runtime model was called."}
        self.ticks.append(tick_id)
        self._op(["tick", dict(wire)])

    # --- context over time, for the band around an agent's line
    def _ctx_point(self, agent_id: str | None, ts: float | None, tokens: Any) -> None:
        if agent_id is None or ts is None or not isinstance(tokens, (int, float)) or isinstance(tokens, bool) or tokens < 0:
            return
        points = self.ctx_points.setdefault(agent_id, [])
        point = [round(ts, 3), int(tokens)]
        if points and points[-1] == point:
            return
        if points and point[0] < points[-1][0]:
            return  # out of order: the band keeps time order
        points.append(point)
        if len(points) > 5000:
            del points[: len(points) - 5000]
            self.ctx_sent[agent_id] = 0
            self._op(["ctx", agent_id, None, list(points)])  # resent whole

    def _on_usage_context(self, event: dict[str, Any]) -> None:
        """The prompt size of a Claude Code model request: the agent's context now."""

        agent_id = self._agent_for_thread((event.get("actor") or {}).get("thread"), event)
        if agent_id is None:
            return
        prompt = event["data"].get("prompt")
        if not isinstance(prompt, int) or prompt <= 0:
            return
        agent = self.agents[agent_id]
        self._set_agent(agent_id, ctx=prompt)
        if agent.last_node and agent.lane != WATCH:
            node = self.nodes.get(agent.last_node)
            if node is not None and abs((node.get("cx") or 0) - prompt) > max(500, 0.03 * prompt):
                self._update_node(agent.last_node, cx=prompt)
                self.details[agent.last_node]["ctx"] = prompt
        self._ctx_point(agent_id, event.get("ts"), prompt)

    # --- distiller and Smart Execution
    def _on_coder_distill(self, event: dict[str, Any]) -> None:
        data = event["data"]
        before, after = data.get("in_bytes"), data.get("out_bytes")
        if data.get("outcome") != "changed" or not before or after is None:
            return
        self.savings["distiller_bytes"] += max(0, before - after)
        self.savings["distiller_events"] += 1
        self._push_savings()
        thread = (event.get("actor") or {}).get("thread")
        ref = self._item_ref(thread, data.get("command_item")) or self._item_ref(thread, data.get("item"))
        if ref is None and data.get("engine") == "codex":
            ref = self._running_coder_command()
        if ref is None:
            self.distill_unattributed += 1
            return
        node = self.nodes[ref.node]
        pill = [f"log {_kb(before)} → {_kb(after)}", "distill"]
        self.details[ref.node]["distill"] = {"in": before, "out": after, "engine": data.get("engine"),
                                             "matched": "by item" if data.get("item") else "by time (the only running command)"}
        self.details[ref.node]["distill_pill"] = pill
        # The graph's taper: the raw log narrows to what the coder reads, when the distiller was done.
        self._update_node(ref.node, p=[p for p in node.get("p", []) if not p[0].startswith("log ")] + [pill],
                          ds=[before, after, round(event["ts"], 3) if isinstance(event.get("ts"), (int, float)) else None])
        # The agent got the result only when the distiller was done: its track waits for it until then.
        ended, owner = node.get("t1"), node.get("a")
        if isinstance(ended, (int, float)) and isinstance(event.get("ts"), (int, float)) and event["ts"] > ended + 0.05 \
                and owner in self.agents:
            self.timeline.distill(owner, self.agents[owner].role, ref.node, ended, event["ts"])

    def _running_coder_command(self) -> ItemRef | None:
        running = [ref for ref in self.item_nodes.values() if self.nodes.get(ref.node, {}).get("st") == "run"
                   and self.nodes[ref.node].get("k") == "exec" and self.nodes[ref.node].get("a") in {"coder", "revision"}]
        return running[-1] if len(running) == 1 else None

    def _on_coder_job(self, event: dict[str, Any]) -> None:
        """Smart Execution made a command wait for a free slot (G6).

        Bello writes ``job queued`` and ``job slot`` at once, while the command's own
        ``item started`` goes through the controller's queue: the job records come first, so
        they wait here for the command's row (tools.py, controller.py).
        """

        data = event["data"]
        thread = (event.get("actor") or {}).get("thread")
        ref = self._item_ref(thread, data.get("item"))
        if ref is None:
            job = self.pending_jobs.setdefault((thread or "", data.get("item") or ""), {})
            if data.get("state") == "queued":
                job["queued_ts"] = event["ts"]
                self._job_waits(thread, data.get("item"), event)
            elif data.get("state") == "slot":
                job["waited_ms"] = data.get("waited_ms")
            if len(self.pending_jobs) > 2000:
                self.pending_jobs.pop(next(iter(self.pending_jobs)))
            return
        info = self.details.setdefault(ref.node, {})
        node = self.nodes[ref.node]
        if data.get("state") == "queued":
            self._update_node(ref.node, p=[p for p in node.get("p", []) if p[0] != "running"] + [["queued", "muted", 1]])
        elif data.get("state") == "slot":
            info["queued_ms"] = data.get("waited_ms")
            self._update_node(ref.node, p=[p for p in node.get("p", []) if p[0] != "queued"],
                              q=data.get("waited_ms") if isinstance(data.get("waited_ms"), int) else None)

    def _job_waits(self, thread: str | None, item: Any, event: dict[str, Any]) -> None:
        """A command waits for a Smart Execution slot before it starts: its batch shows it waiting until it does."""

        agent_id = self._agent_for_thread(thread, event)
        if agent_id is None or not item or not isinstance(event.get("ts"), (int, float)) \
                or self.agents[agent_id].role not in WORKER_ROLES:
            return
        entry = {"ts": round(event["ts"], 3), "turn": (event.get("data") or {}).get("turn"), "batch": None}
        self.waiting_jobs.setdefault(agent_id, {})[str(item)] = entry
        batch = self.open_batch.get(agent_id)
        if batch is not None and self._takes_waiting(batch, entry):
            entry["batch"] = batch
            self._show_waiting(batch, agent_id)

    def _takes_waiting(self, batch: str, entry: dict[str, Any]) -> bool:
        """Whether a command waiting for a slot belongs to this open batch: the same turn, and not a batch Bello
        already recorded as over (a queue record after that belongs to the turn's next group)."""

        if batch not in self.nodes or self.details.get(batch, {}).get("recorded"):
            return False
        turn = next((self.row_turn[row] for row in self.details[batch].get("members", []) if self.row_turn.get(row)), None)
        return not turn or not entry.get("turn") or turn == entry["turn"]

    def _waits_in(self, agent_id: str, batch: str) -> bool:
        return any(entry["batch"] == batch for entry in (self.waiting_jobs.get(agent_id) or {}).values())

    def _show_waiting(self, batch: str, agent_id: str) -> None:
        """The batch's commands that wait for a slot and have not started: ``bq`` = [[item, queued at], ...]."""

        waiting = self.waiting_jobs.get(agent_id) or {}
        mine = [[item, entry["ts"]] for item, entry in waiting.items() if entry["batch"] == batch]
        self._update_node(batch, bq=mine or None)

    def _settle_batch(self, agent_id: str) -> None:
        """Close the agent's open batch once none of its commands runs or waits for a slot."""

        batch = self.open_batch.get(agent_id)
        if batch is None or batch not in self.nodes:
            return
        running = self.running_tools.get(agent_id) or set()
        if any(row in running for row in self.details[batch].get("members", [])) or self._waits_in(agent_id, batch):
            return
        self.open_batch.pop(agent_id, None)
        self._close_batch(batch)

    # --- errors and controller events
    def _on_run_patch_failed(self, event: dict[str, Any]) -> None:
        """The accepted patch could not be applied to the project (a conflict): Bello's step, not a provider's (G5)."""

        data = event["data"]
        node = self.preserved_node if self.preserved_node and self.details[self.preserved_node].get("reason") == "patch_failed" else None
        if node is None:
            text = (self._accepted_words() + " but Bello could not apply the coder's changes to the project"
                    + (f"; the coder's copy is kept at {data['preserved']}" if data.get("preserved") else "") + ".")
            node = self._add_node("bello", "report", L.preserved_title("patch_failed"), event["ts"], lane=CODER, status="fail",
                                  icon="report", color="fail", details={"reason": "patch_failed", "text": text})
            self.preserved_node = node
        info = self.details[node]
        info.update({"error_type": data.get("error_type"), "error": data.get("error"), "workspace": info.get("workspace") or data.get("preserved")})
        self._update_node(node, st="fail", c="fail", p=[[str(data.get("error_type") or "patch failed"), "fail"]])

    def _accepted_words(self) -> str:
        """Who let the work end as complete: a review's accept, or Bello's own finish without one."""

        if self.finalize_kind == "review-off":
            return "Bello finished the run without a review (review is off),"
        if self.finalize_kind == "budget":
            return "Bello finished the run without another review (the review budget was used up),"
        completion = self.last_review.get("completion")
        if completion is not None and completion.decision == "accept":
            return "A completion review accepted the work,"
        return "The run was to end as complete,"

    def _on_adversary_error(self, event: dict[str, Any]) -> None:
        """``adversary_error``: the adversary's run failed. Its check shows it; nothing else (G5)."""

        data = event["data"]
        review = self.active_reviews.get("adversary") or self.last_review.get("adversary")
        if review is None:
            review = self._start_review("adversary", event, finished=True)
        info = self.details[review.node]
        info["error"] = data.get("error") or info.get("error")
        if not info.get("reported"):
            info["reported"] = True
            review.finished = True
            review.decision = "error"
            self.active_reviews.pop("adversary", None)
            self._update_node(review.node, t="Adversary could not finish", ts="template:adversary-error", st="fail",
                              p=[["failed", "fail"]] + self._kept_pills(review.node), t1=event["ts"])
            self._set_agent("adversary", state="done", doing="Failed")

    # --- the engine connection (G7): Bello restarts the engine and resumes or replaces the coder's thread
    def _transport(self, ts: float | None, **fields: Any) -> str:
        """The divider of the current engine outage, made on its first record and updated by the next ones."""

        if self.transport_node is None or self.details[self.transport_node].get("over"):
            node = self._add_node("system", "transport", L.Label("Engine connection lost: Bello restarts the engine",
                                                                 "template:transport"), ts, lane=CODER, status="info",
                                  icon="restart", details={"text": "The connection to the engine process was lost. Bello "
                                                           "restarts it up to 3 times, then resumes the coder's thread or "
                                                           "starts a new one.", "attempts": []})
            self._update_node(node, h="div")
            self.transport_node = node
        info = self.details[self.transport_node]
        for key, value in fields.items():
            if value is not None:
                info[key] = value
        title = L.transport_title(attempt=info.get("recovered_on"), failed=len(info["attempts"]), outcome=info.get("outcome"),
                                  thread=info.get("thread_outcome"))
        self._update_node(self.transport_node, t=title.title, ts=title.source)
        return self.transport_node

    def _on_transport_error(self, event: dict[str, Any]) -> None:
        self._transport(event["ts"], error=event["data"].get("reason"))

    def _on_transport_recovering(self, event: dict[str, Any]) -> None:
        self._transport(event["ts"], error=event["data"].get("error"), phase=event["data"].get("phase"))

    def _on_transport_attempt_failed(self, event: dict[str, Any]) -> None:
        node = self._transport(event["ts"])
        self.details[node]["attempts"].append({"attempt": event["data"].get("attempt"), "error": event["data"].get("error")})
        self._transport(event["ts"])

    def _on_transport_recovered(self, event: dict[str, Any]) -> None:
        # Bello writes this after the attempt returns; resume failures and a new thread come before it.
        node = self._transport(event["ts"], recovered_on=event["data"].get("attempt"), outcome="recovered")
        self.details[node]["over"] = True

    def _on_transport_exhausted(self, event: dict[str, Any]) -> None:
        node = self._transport(event["ts"], outcome="exhausted")
        self.details[node]["over"] = True

    def _on_transport_replayed(self, event: dict[str, Any]) -> None:
        if self.transport_node is not None:  # the coder's thread was resumed and its ended turn replayed
            self.details[self.transport_node]["replayed"] = True

    def _on_transport_resume_failed(self, event: dict[str, Any]) -> None:
        self._transport(event["ts"], thread_outcome="resume failed", resume_error=event["data"].get("error"))

    def _on_transport_fallback_thread(self, event: dict[str, Any]) -> None:
        data = event["data"]
        new = data.get("new_thread")
        if new:
            agent = self.agents.get("coder")
            self.thread_roles[new] = "coder"
            self.thread_agent[new] = "coder"
            if agent is not None and new not in agent.threads:
                agent.threads.append(new)
        self._transport(event["ts"], thread_outcome="new thread", new_thread=new)

    def _coder_note(self, pill: list[Any], note: str, event: dict[str, Any]) -> None:
        """A note about the coder's current step (the Codex stall probe), as a pill on its latest row."""

        agent_id = self._agent_for_thread((event.get("actor") or {}).get("thread"), event) or "coder"
        agent = self.agents.get(agent_id)
        node_id = agent.last_node if agent else None
        if node_id is None:
            return
        info = self.details[node_id]
        info.setdefault("notes", []).append(note)
        pills = [p for p in self.nodes[node_id].get("p", []) if p[0] != pill[0]] + [pill]
        self._update_node(node_id, p=pills)

    def _on_coder_stalled(self, event: dict[str, Any]) -> None:
        self._coder_note(["no progress for 5 min, checked", "warn"], event["data"].get("reason") or "", event)

    def _on_coder_recovered(self, event: dict[str, Any]) -> None:
        self._coder_note(["turn end recovered", "muted"], event["data"].get("reason") or "", event)

    def _on_health_error(self, event: dict[str, Any]) -> None:
        data = event["data"]
        thread = (event.get("actor") or {}).get("thread")
        agent_id = self._agent_for_thread(thread, event) if thread else None
        if agent_id in REVIEWERS:
            # An engine error on a reviewer's thread (Codex sends these): its check shows it, not the coder.
            retry = data.get("will_retry")
            self._reviewer_provider(agent_id, ["provider error, retrying" if retry else "provider error", "warn" if retry else "fail"],
                                    {"message": data.get("message"), "event_type": "engine error"}, event.get("ts"))
            return
        if agent_id is None or self.agents.get(agent_id) is None or self.agents[agent_id].lane == WATCH:
            agent_id = "coder"
        message = data.get("message") or event.get("summary")
        retry = data.get("will_retry")
        label = L.Label(("Provider error, retrying" if retry else "Provider error") + (f": {L._clip(message, 60)}" if message else ""),
                        "template:provider-error")
        node_id = self._add_node(agent_id, "error", label, event["ts"], status="fail", icon="error", color="fail",
                                 details={"message": message, "will_retry": retry, "text": "The model provider reported an error."})

    def _on_health_provider_recovery(self, event: dict[str, Any]) -> None:
        """``provider_failure_recovery``: a reviewer's failed call, with Bello's error text."""

        data = event["data"]
        use_case = {"completion_review": "completion", "runtime_monitor": "runtime"}.get(str(data.get("scope")))
        words = L.REVIEW_ERROR_WORDS.get(str(data.get("failure") or ""), "failed")
        self._reviewer_provider(use_case, [words, "fail"], {"failure": data.get("failure"), "message": data.get("message"),
                                                            "attempts": data.get("attempts"), "scope": data.get("scope")},
                                event.get("ts"), soft=True)

    def _reviewer_provider(self, use_case: str | None, pill: list[Any], entry: dict[str, Any], ts: float | None, *,
                           soft: bool = False) -> None:
        """Provider trouble of a reviewer's call, on that reviewer's check (G4)."""

        failed = self.last_failed_review
        if use_case in REVIEWERS and self.active_reviews.get(use_case) is not None:
            review = self.active_reviews[use_case]
        elif failed is not None and use_case in {None, failed.use_case}:
            review = failed
        elif use_case is not None:
            review = self.last_review.get(use_case)
        else:
            # The event does not say whose call it was; the files can arrive in either order: the latest such check.
            candidates = [r for r in (self.last_review.get("completion"), self.last_review.get("runtime")) if r is not None]
            review = max(candidates, key=lambda r: self._index(r.node)) if candidates else None
        if review is None:
            # No check of that reviewer on the map yet (older runs record a review only when it ends).
            self._add_node("system", "unknown", L.Label("A review call failed: " + str(pill[0]), "template:provider"), ts, lane=WATCH,
                           shape="diamond-sm", status="info", icon="unknown", muted=True,
                           details={"text": "Bello recorded trouble with a reviewer's model call.", **entry})
            return
        info = self.details[review.node]
        info.setdefault("provider", []).append({key: value for key, value in entry.items() if value is not None})
        node = self.nodes[review.node]
        known = [p for p in node.get("p", []) if p[0] in PROVIDER_PILLS]
        if soft and known:
            return  # the event already said what happened next (retrying, gave up)
        pills = [p for p in node.get("p", []) if p[0] not in PROVIDER_PILLS and p[0] != "failed"] + [pill]
        self._update_node(review.node, p=pills, st="fail")

    # --- records with no step of their own (G16): each is shown somewhere, or left out on purpose
    def _on_health_cleanup_error(self, event: dict[str, Any]) -> None:
        """Bello could not stop or archive something while cleaning up: a muted line in the terminal."""

        data = event["data"]
        what = str(data.get("cleanup_kind") or "a cleanup step").replace("_", " ")
        self._add_node("system", "cleanup", L.Label(L._clip(f"Cleanup error: {what}", 90), "template:cleanup-error"), event["ts"],
                       lane=WATCH, shape="diamond-sm", status="info", icon="unknown", muted=True,
                       details={"text": "Bello could not finish a cleanup step (stopping, interrupting or archiving a thread). "
                                        "It does not change the run's result.",
                                "error": f"{data.get('error_type') or 'error'}: {data.get('error')}" if data.get("error") else None})

    def _on_health_warning(self, event: dict[str, Any]) -> None:
        """An engine warning (Codex's warning, configWarning, deprecationNotice): Bello keeps no text, so a count."""

        self.run["warnings"] = int(self.run.get("warnings") or 0) + 1
        self._op(["run", {"warnings": self.run["warnings"]}])

    def _on_raw_error(self, event: dict[str, Any]) -> None:
        self.run["unreadable"] = int(self.run.get("unreadable") or 0) + 1  # a record the map could not read
        self._op(["run", {"unreadable": self.run["unreadable"]}])

    _on_raw_activity = _on_raw_error  # an activity kind this map does not know
    _on_raw_wake = _on_raw_error  # a review record of an unknown kind

    def _on_run_metrics(self, event: dict[str, Any]) -> None:
        """runtime_metrics.json: how many coder actions Bello checked for runtime triggers, and how many woke it."""

        data = event["data"]
        checked, woke = data.get("runtime_events_total"), data.get("runtime_wakes_total")
        if isinstance(checked, int):
            self.metrics = {"checked": checked, "woke": woke if isinstance(woke, int) else 0}

    def _on_goal_updated(self, event: dict[str, Any]) -> None:
        """Codex's own Goal notification: Bello records only that it came, with no content. Left out."""

    def _on_run_handoff(self, event: dict[str, Any]) -> None:
        """HANDOFF.md exists: the engine shows it in the latest restart's panel."""

    def _on_health_review_retry(self, event: dict[str, Any]) -> None:
        data = event["data"]
        self.health.setdefault("review_retries", 0)
        self.health["review_retries"] += 1

    def _on_controller(self, event: dict[str, Any]) -> None:
        data = event["data"]
        event_type = data.get("event_type") or ""
        ts = event["ts"]
        reason = data.get("reason")
        if event_type == "controller/restart":
            if self.pending_restart is None:
                # Without an activity log this is the only record of the request; the new generation proves it.
                self.pending_restart = {"reason": reason, "generation": (event.get("gen") or 0) + 1}
            return
        if event_type.startswith("completion/"):
            decision = event_type.split("/", 1)[1]
            review = self.last_review.get("completion")
            if decision in {"accept", "return", "restart"} and review is not None:
                self._merge_review_details(review, {"decision": decision, "reason": reason})
                return
            if decision in {"budget_finalize", "review_disabled_finalize"}:
                # Bello's own decision to end the run without (another) review: no reviewer ran (G3).
                kind = "review-off" if decision == "review_disabled_finalize" else "budget"
                self.finalize_kind = kind
                change = self._unreviewed_change()
                if kind == "review-off":
                    text = ("Completion review and the adversary are both off for this run, so the coder's readiness "
                            "marker ends the run. The work is left for you to check.")
                    pills = [["review is off", "muted"]]
                else:
                    text = ("Bello's review budget for this run is used up, so it finishes the run without another "
                            "completion review" + (f" ({reason})." if reason else "."))
                    pills = [["last edits left for you to check", "muted"]] if change is not None else []
                    if change is not None:
                        text += " " + _unreviewed_sentence(change, self.run.get("started"))
                label = L.finish_title(kind, reason)
                node = self._add_node("bello", "finish", label, ts, lane=CODER, status="ok", icon="done", color="muted",
                                      pills=pills, skey=f"finalize:{kind}",
                                      graph="completion" if kind == "budget" and "completion" in self.agents else None,
                                      details={"reason": reason, "decision_detail": data.get("decision_detail"), "text": text})
                if kind == "budget":
                    self._update_node(node, sk=1)  # the graph draws a review that did not happen
                if self._unreviewed_ready():
                    self._edge(self.ready_node, node, "signal", "muted", "skipped" if kind == "budget" else "finish")
                elif kind == "budget":
                    # Nothing new from the coder since the last review: that review's verdict leaves nothing to review.
                    done = [review for review in self.last_review.values() if review.finished and review.node in self.nodes]
                    if done:
                        last = max(done, key=lambda review: self._index(review.node))
                        self._edge(last.node, node, "signal", "muted", "skipped")
                self.finalize_node = node
                return
            if decision == "no_marker_idle_review":
                return
            if decision == "deferred_for_subagents":
                self._add_node("coder", "unknown", L.Label("Completion waits for active subagents", "template:deferred"), ts,
                               status="info", icon="gap", details={"reason": reason})
                return
            if decision == "readiness_validation_waived":
                return
            if decision == "no_marker_nudge":
                # Bello writes the delivery (mark deliver) and this event for one reminder (completion.py): one row.
                last = self._unpaired_row(ts, "reminder")
                if last is not None:
                    self.details[last]["reason"] = reason
                    self.details[last]["paired"] = True
                    return
                coder = "revision" if "revision" in self.agents and self.agents["revision"].threads and self.agents["revision"].state != "sleeping" else "coder"
                self._add_node(coder, "recv", L.Label(REMINDER_TITLE, "template:no-marker-reminder"), ts, shape="ring", status="ok",
                               icon="recv", details={"reason": reason, "source": "reminder", "reminder": True, "text": REMINDER_TEXT})
                return
        if event_type == "goal/auto_next":
            # Bello writes the delivery (mark deliver) and this event for one continuation (completion.py): one row.
            last = self._unpaired_row(ts, "goal")
            if last is not None:
                self.details[last]["reason"] = reason
                self.details[last]["paired"] = True
                return
            self._add_node("coder", "goal", L.Label("Goal: keep going", "template:goal-auto-next"), ts, status="ok", icon="goal",
                           details={"reason": reason, "goal": True, "text": "Goal mode continued the coder after a turn that ended without the readiness marker."})
            return
        if event_type == "coder/profile_switch":
            return
        if event_type.startswith("adversary/"):
            if event_type == "adversary/report_controller_failed":
                # Bello ends the run as a provider failure; the raw report never reaches the coder. A decision
                # it recorded and then found stale is refused here too: the same check, now failed.
                review = self.active_reviews.get("checker") or self.last_review.get("checker")
                adversary = self.last_review.get("adversary")
                if review is None or self.details[review.node].get("confirmed") or (
                        adversary is not None and self._index(review.node) < self._index(adversary.node)):
                    review = self._start_review("checker", {"ts": ts, "data": {"src": "events"}}, finished=True)
                self.pending_signal = [signal for signal in self.pending_signal if signal[0] != review.node]
                self._checker_failed(review, ts, reason=reason or "the checker gave no decision")
                return
            if event_type == "adversary/report_normalized":
                review = self.last_review.get("checker")
                if review is not None:
                    self.details[review.node]["controller_decision"] = data.get("decision")
                return
            if event_type == "adversary/report_ready":
                # "ready for normalization": the checker starts now. Without an activity log this event
                # is the only record of its start (with one, its own review record follows).
                active = self.active_reviews.get("checker")
                if not self.run.get("activity") and active is None:
                    adversary = self.last_review.get("adversary")
                    wake = adversary.wake if adversary is not None else None
                    self._on_adversary_normalizing({"ts": ts, "data": {"wake": wake, "src": "inferred"}})
                return
            if event_type == "adversary/unavailable":
                review = self.active_reviews.get("adversary")
                if review is not None:
                    self.details[review.node]["error"] = reason
                    self.details[review.node]["reported"] = True
                    review.finished = True
                    review.decision = "error"
                    self.active_reviews.pop("adversary", None)
                    self._update_node(review.node, t="Adversary could not run", ts="template:adversary-error", st="fail",
                                      p=[["failed", "fail"]] + self._kept_pills(review.node), t1=ts)
                    self._set_agent("adversary", state="done", doing="Could not run")
                return
            if event_type == "adversary/required_unavailable":
                self._add_node("adversary", "error", L.Label("Adversary unavailable", "template:adversary-unavailable"), ts,
                               lane=WATCH, shape="diamond", status="fail", icon="error", details={"reason": reason})
            return
        if event_type.startswith("provider/"):
            # Bello writes these only about the completion reviewer and the runtime (completion.py), never the coder.
            use_case, pill = {
                "provider/completion_timeout_retry": ("completion", ["timed out, retrying", "warn"]),
                "provider/no_message_retry": (None, ["no answer, retrying", "warn"]),
                "provider/runtime_no_message_skipped": ("runtime", ["no answer, skipped", "muted"]),
                "provider/no_message_infra_invalid": ("completion", ["no answer, gave up", "fail"]),
            }.get(event_type, (None, [L._clip(event_type.split("/", 1)[1].replace("_", " "), 40), "warn"]))
            self._reviewer_provider(use_case, pill, {"event_type": event_type, "reason": reason, "decision": data.get("decision")}, ts)
            return
        if event_type in {"subagent/profile_denied", "subagent/depth_denied"}:
            agent_id = self._agent_for_thread((event.get("actor") or {}).get("thread")) or "coder"
            self._add_node(agent_id, "deny", L.Label("Subagent not allowed: " + L._clip(reason or "outside the allowed profile", 60),
                                                     "template:subagent-denied"), ts, status="deny", icon="deny", denied=True,
                           details={"reason": reason})
            return
        if event_type.startswith("integrity/") or event_type == "runtime/restart_rejected":
            node = self._add_node("runtime", "alert", L.Label(L._clip(event_type.replace("/", ": ").replace("_", " "), 80),
                                                              "template:integrity"), ts, lane=WATCH, status="fail", icon="alert",
                                  details={"reason": reason, "event_type": event_type})
            return
        if event_type == "runtime/goal_advisory":
            self._add_node("runtime", "alert", L.Label("Runtime: Goal advice for the coder", "template:goal-advice"), ts, lane=WATCH,
                           status="ok", icon="goal", details={"reason": reason})
            return
        if event_type in {"user/input"}:
            self._user_input(reason or "", ts)
            return
        if event_type in {"completion/deferred_for_subagents"}:
            return
        # Unknown controller events: render generically with their summary.
        self._add_node("system", "unknown", L.Label(L._clip(event.get("summary") or event_type, 90), "template:unknown-event"), ts,
                       lane=WATCH, shape="diamond-sm", status="info", icon="unknown", muted=True,
                       details={"event_type": event_type, "reason": reason, "text": "Bello recorded this event; the map does not know this kind yet."})

    def _user_input(self, text: str, ts: float | None) -> None:
        """A line you typed (``user/input``), drawn where Bello sends it (controller.py, G13).

        Commands are Bello's: /pause (or Ctrl+C in the input), /resume, /restart, /status
        and /quit. Other text goes to the runtime; with runtime supervision off Bello hands
        it to the coder, and the delivery is its row.
        """

        command = text.strip()
        if command in {"/pause", "\x03"}:
            self.paused_by = "you"
            node = self._add_node("system", "pause", L.Label("You paused the run", "template:user-pause"), ts, lane=CODER,
                                  status="info", icon="pause", details={"command": "/pause", "text": "The coder and the reviews "
                                  "stop until you type /resume."})
            self._update_node(node, h="div")
        elif command == "/resume":
            if self.paused_by is not None or self.run.get("status") == "paused":
                self.paused_by = None
                node = self._add_node("system", "pause", L.Label("You resumed the run", "template:user-resume"), ts, lane=CODER,
                                      status="info", icon="play", details={"command": "/resume", "text": "The run goes on."})
                self._update_node(node, h="div")
            else:
                self._add_node("system", "user", L.Label("You typed /resume (the run was not paused)", "template:user-command"), ts,
                               lane=CODER, status="info", icon="recv", muted=True, details={"command": command, "quiet": True})
        elif command in {"/status", "/quit"}:
            # /status only prints in the terminal; /quit ends the run, which the end of the map says.
            self._add_node("system", "user", L.Label(f"You typed {command}", "template:user-command"), ts, lane=CODER, status="info",
                           icon="recv", muted=True, details={"command": command, "quiet": True})
        elif command == "/restart":
            self._add_node("system", "user", L.Label("You asked Bello to restart the coder", "template:user-restart"), ts, lane=CODER,
                           status="info", icon="restart", details={"command": command,
                                                                    "text": "Bello restarts the coder with a fresh context, if the restart limit allows it."})
        elif self.config.get("runtime_enabled") is False:
            self.pending_user_text = _plain_text(command)  # Bello delivers it to the coder: that row is its row
        else:
            node = self._add_node("system", "user", L.Label("Your message to the runtime", "template:user-message"), ts, lane=WATCH,
                                  shape="ring", status="ok", icon="recv",
                                  details={"message": text, "from_user": True,
                                           "text": "You wrote to the runtime supervisor. It reads your message on its next check "
                                                   "and may pass it on to the coder."})
            self.user_messages.append((_plain_text(command), node))

    def _on_log(self, event: dict[str, Any]) -> None:
        kind = event["kind"].removeprefix("log.")
        ts = event["ts"]
        if kind == "coder_workspace_preserved":
            data = event["data"]
            reason = data.get("reason")
            failed = reason in {"patch_failed", "runtime_integrity", "task_integrity"}
            text = ("Bello kept the coder's workspace copy so its work is not lost"
                    + (f", at {data['workspace']}" if data.get("workspace") else "") + "; the project itself was not changed.")
            if failed:
                why = {"patch_failed": "could not apply the coder's changes to the project",
                       "runtime_integrity": "found that the coder's copy failed its runtime-controls check",
                       "task_integrity": "found that the coder's copy failed its task check"}[reason]
                text = f"{self._accepted_words()} but Bello {why}. " + text
            self.preserved_node = self._add_node("bello", "report", L.preserved_title(reason), ts, lane=CODER,
                                                 status="fail" if failed else "info", icon="report",
                                                 color="fail" if failed else None,
                                                 details={"reason": reason, "workspace": data.get("workspace"), "text": text})
        elif kind == "completion_accept_gate_rejection":
            self._add_node("completion", "review", L.Label("Accept gate: the coder must address one more check", "template:accept-gate"),
                           ts, lane=WATCH, shape="diamond-sm", status="info", icon="review", details=event["data"])
        elif kind == "fresh_generation_continuation_started":
            self._restart_divider("continue in a fresh generation", None, ts)

    def _on_runtime_trigger(self, event: dict[str, Any]) -> None:
        data = event["data"]
        self._note_diff(data, event.get("ts"))
        item = (event.get("refs") or {}).get("item")
        ref = self._item_ref(None, item) if item else None
        if ref is None and isinstance(event.get("seq"), int):
            node = self.done_seq_nodes.get(event["seq"]) or self.seq_nodes.get(event["seq"])
            ref = ItemRef(node) if node else None
        self._wake_check(ref.node if ref is not None else None, data, event.get("ts"))
        if ref is None:
            return
        info = self.details.setdefault(ref.node, {})
        info["trace"] = {k: v for k, v in data.items() if v is not None}
        self._refresh_key(ref.node)
        if data.get("should_wake_runtime_supervisor"):
            node = self.nodes[ref.node]
            pills = node.get("p", [])
            if not any(p[0] == "woke the runtime" for p in pills):
                self._update_node(ref.node, p=pills + [["woke the runtime", "runtime"]])

    def _on_run_final_report(self, event: dict[str, Any]) -> None:
        self.run["finalReport"] = True
        self._op(["run", {"finalReport": True}])

    # --- the describer's texts (narration.jsonl), keyed to stable row keys
    def _narration_by(self, by: dict[str, Any] | None) -> int:
        """Index of who wrote a text (model, effort, prompt version) in the run's list of describers."""

        if not by:
            return -1
        for index, known in enumerate(self.narr_by):
            if known == by:
                return index
        self.narr_by.append(dict(by))
        self._op(["narr", {"by": [dict(entry) for entry in self.narr_by]}])
        return len(self.narr_by) - 1

    def _narration_for_this_run(self, event: dict[str, Any]) -> bool:
        """Texts of this map's runs only: a describer that outlived its run must not label the next one.

        A text that names a run waits until that run's run.meta is read (a replay hands the
        texts out before the history; a folder can hold several runs). Texts without a run id
        (``bello describe`` on a run without an activity log) apply at once.
        """

        run = event["data"].get("run") or ""
        if run and run not in self.run_ids:
            if len(self._narr_waiting) < 10000:
                self._narr_waiting.append(event)
            return False
        return True

    def _on_narration_describe(self, event: dict[str, Any]) -> None:
        data = event["data"]
        if not self._narration_for_this_run(event):
            return
        by = self._narration_by(data.get("by"))
        update: dict[str, Any] = {}
        rows: dict[str, Any] = {}
        for step in data.get("steps") or []:
            entry = {key: value for key, value in (("t", step.get("title")), ("s", step.get("summary")), ("p", step.get("plain")), ("b", by),
                                                   ("f", step.get("from")))
                     if value is not None}
            self.narr_steps[step["key"]] = entry
            node_id = self.key_row.get(step["key"])
            if node_id is not None:
                rows[node_id] = entry
        agents: dict[str, Any] = {}
        for agent in data.get("agents") or []:
            entry = {"n": agent["name"], "b": by}
            self.narr_agents[agent["key"]] = entry
            if agent["key"] in self.agents:
                agents[agent["key"]] = entry
        if rows:
            update["rows"] = rows
        if agents:
            update["agents"] = agents
        if data.get("task") and (not data.get("taskOf") or data["taskOf"] == self.task_hash):
            self.narr_task = {"t": data["task"], "b": by}
            update["task"] = self.narr_task
        self.narr_info = {**self.narr_info, "steps": len(self.narr_steps), "agents": len(self.narr_agents), "by": by}
        self.narr_info.setdefault("state", "on")
        update["info"] = dict(self.narr_info)
        self._op(["narr", update])

    def _on_narration_status(self, event: dict[str, Any]) -> None:
        data = event["data"]
        if not self._narration_for_this_run(event):
            return
        by = self._narration_by(data.get("by"))
        self.narr_info = {**self.narr_info, "state": data.get("state"), "reason": data.get("reason"),
                          "steps": len(self.narr_steps), "agents": len(self.narr_agents)}
        if by >= 0:
            self.narr_info["by"] = by
        self._op(["narr", {"info": dict(self.narr_info)}])

    def narr_view(self) -> dict[str, Any]:
        rows = {node_id: self.narr_steps[key] for key, node_id in self.key_row.items() if key in self.narr_steps}
        agents = {agent_id: entry for agent_id, entry in self.narr_agents.items() if agent_id in self.agents}
        return {"rows": rows, "agents": agents, "task": self.narr_task, "by": [dict(entry) for entry in self.narr_by],
                "info": dict(self.narr_info)}

    # ------------------------------------------------------------------ the run graph
    def _sync_graph(self) -> None:
        """Send what changed for the time graph: segments per agent, context points, stages and roles."""

        timeline = self.timeline
        started = self.run.get("started")
        if isinstance(started, (int, float)) and (timeline.start is None or started < timeline.start):
            timeline.start = started  # the run's first record: the task, where every lane begins
            timeline.dirty.update(timeline.agents)
        for node_id in sorted(self.reviews_dirty, key=lambda node_id: self.row_index.get(node_id, 0)):
            review = self.review_by_node[node_id]
            node = self.nodes.get(review.node)
            agent = self.agents.get(review.use_case)
            if node is None or agent is None:
                continue
            t1 = node.get("t1") if review.finished else None
            if t1 is None and review.finished:
                t1 = node.get("t0")
            timeline.check(agent.id, agent.role, review.started, t1, review.decision, key=review.node)
        self.reviews_dirty.clear()
        for agent_id, agent in self.agents.items():
            if agent_id not in timeline.agents and not agent.hidden:
                timeline.spans(agent_id, agent.role)  # an agent that never acted still has a track (watching, asleep)
                timeline.dirty.add(agent_id)
        end = self.nodes[self.end_node].get("t0") if self.end_node is not None and self.end_node in self.nodes else None
        if end is None and self.run.get("status") in TERMINAL:
            end = self.run.get("ended") or self.run.get("lastTs")
        timeline.finish(end)
        for agent_id in sorted(timeline.dirty):
            if agent_id not in self.agents:
                continue
            segments = timeline.segments(agent_id)
            old = self.segs_sent.get(agent_id, [])
            same = 0
            while same < min(len(old), len(segments)) and old[same] == segments[same]:
                same += 1
            if same == len(old) == len(segments):
                continue
            self.segs_sent[agent_id] = [list(segment) for segment in segments]
            self._op(["segs", agent_id, same, segments[same:]])
        timeline.dirty.clear()
        for agent_id, points in self.ctx_points.items():
            sent = self.ctx_sent.get(agent_id, 0)
            if len(points) > sent:
                self._op(["ctx", agent_id, sent, points[sent:]])
                self.ctx_sent[agent_id] = len(points)
        visits = self._visits(end)
        if visits != self.visits_sent:
            self.visits_sent = visits
            self.run["visits"] = visits
            self._op(["run", {"visits": visits}])
        roles = self._roles()
        if roles != self.roles_sent:
            self.roles_sent = roles
            self.run["roles"] = roles
            self._op(["run", {"roles": roles}])

    def _visits(self, end: float | None) -> list[list[Any]]:
        """The stages the run went through: [stage, from, to or None, result or None]."""

        out: list[list[Any]] = []
        for name, ts in self.phase_rows:
            if ts is None:
                continue
            stage = STAGES.get(name, name)
            if stage == "Follow-up" and out and out[-1][0] == "Review":
                stage = "Coding"  # the coder works again on what the review sent back
            if out and out[-1][0] == stage:
                continue
            if out:
                out[-1][2] = ts
            out.append([stage, ts, None, None])
        for visit in out:
            if visit[0] != "Review":
                continue
            decisions = [review.decision for review in self.review_list if review.use_case == "completion"
                         and visit[1] - 0.001 <= review.started and (visit[2] is None or review.started < visit[2])]
            decision = next((d for d in reversed(decisions) if d in {"accept", "return", "restart"}), None)
            visit[3] = {"accept": "accepted", "return": "returned", "restart": "restart"}.get(decision or "")
        if end is not None and out:
            if out[-1][2] is None or out[-1][2] > end:
                out[-1][2] = end
            out.append(["Done", end, None, None])
        return [[visit[0], round(visit[1], 3), round(visit[2], 3) if visit[2] is not None else None, visit[3]] for visit in out]

    def _roles(self) -> dict[str, Any]:
        """Which supervision roles this run has on (from config.json); the graph shows the others as off."""

        config = self.config
        if not config:
            return {}
        runtime = config.get("runtime_enabled") is not False
        triage = config.get("cheap_runtime")
        adversary = bool(config.get("adversary") or (config.get("max_adversary_runs") or 0) > 0)
        return {"runtime": runtime, "triage": (bool(triage) and runtime) if triage is not None else (False if not runtime else None),
                "completion": config.get("completion_review_enabled") is not False or bool(config.get("goal")),
                "adversary": adversary, "checker": adversary}

    # ------------------------------------------------------------------ now markers
    def _refresh_now(self) -> None:
        now: dict[str, dict[str, Any]] = {}
        for agent_id, agent in self.agents.items():
            if agent.hidden:
                continue
            if agent_id in REVIEWERS:
                review = self.active_reviews.get(agent_id)
                if review is not None and not review.finished:
                    now[agent_id] = {"node": review.node, "waiting": False}
                continue
            if agent.closed or agent.state in {"closed", "done"} or not agent.last_node:
                continue
            if agent.role == "subagent" and self._sub_finished(agent):
                continue  # it delivered its result: nothing of it moves until it gets new work
            if agent_id in {"coder", "revision"} and agent.state == "sleeping":
                continue
            node = self.nodes.get(agent.last_node, {})
            # A node marked as a wait stops counting once the agent works again (reading the review).
            waiting = agent.state == "waiting" or (node.get("w") == 1 and agent.state != "working")
            now[agent_id] = {"node": agent.last_node, "waiting": waiting}
        if self.run.get("status") in TERMINAL or self.stopped:
            final = self.end_node or self.done_node
            now = {"bello": {"node": final, "waiting": False}} if final else {}
        if now != self.now:
            self.now = now
            self._op(["now", now])
        if "adversary" in self.active_reviews or "checker" in self.active_reviews:
            phase = "adversary"
        elif "completion" in self.active_reviews:
            phase = "completion review"
        elif self.root is None:
            phase = "starting"
        else:
            phase = "coding"
        if self.run.get("livePhase") != phase:
            self.run["livePhase"] = phase
            self._op(["run", {"livePhase": phase}])

    # ------------------------------------------------------------------ savings
    def _push_savings(self) -> None:
        self._op(["savings", self.savings_view()])

    def savings_view(self) -> dict[str, Any]:
        s = self.savings
        activity = self.run.get("activity")
        parts = []
        distiller_off = self.config.get("log_distiller") is False
        triage_off = self.config.get("cheap_runtime") is False or self.config.get("runtime_enabled") is False
        nnfc_off = (self.config.get("nnfc") or {}).get("enabled") is False and not s["nnfc_events"]
        distill_tokens = s["distiller_bytes"] / 4.0
        parts.append({
            "key": "distiller", "label": "Log distiller",
            "recorded": bool(s["distiller_events"]) or bool(activity), "estimate": bool(s["distiller_events"]),
            "tokens": int(round(distill_tokens)),
            "text": (f"The distiller cut {L.plural(s['distiller_events'], 'command output')} by {s['distiller_bytes']:,} bytes before the coder read them."
                     if s["distiller_events"] else ("No output was distilled in this run." if activity else
                                                    "Not recorded by this Bello version.")),
            "formula": "tokens ≈ bytes removed ÷ 4" if s["distiller_events"] else None,
        })
        parts.append({
            "key": "nnfc", "label": "No Need For Context",
            "recorded": bool(s["nnfc_events"]) or bool(activity) or bool(self.run.get("nnfc")), "estimate": False,
            "tokens": int(s["nnfc_tokens"]),
            "text": (f"{L.plural(s['nnfc_events'], 'compression')} removed {s['nnfc_tokens']:,} tokens from the context (before minus after, as recorded)."
                     if s["nnfc_events"] else "No context compression in this run."),
            "formula": "sum of (tokens before − tokens after)" if s["nnfc_events"] else None,
        })
        triage_tokens = s["triage_chars"] / 4.0
        if s["triage_measured"]:
            text = (f"Triage answered {s['triage_noops']} trigger{'s' if s['triage_noops'] != 1 else ''} without waking the full runtime. "
                    f"Those packets held {s['triage_chars']:,} characters the full runtime would have read.")
        elif s["triage_noops"]:
            text = (f"Triage answered {s['triage_noops']} trigger{'s' if s['triage_noops'] != 1 else ''} without waking the full runtime; "
                    "the size of what was skipped is not recorded by this Bello version.")
        else:
            text = "Triage did not skip a runtime wake in this run."
        parts.append({
            "key": "triage", "label": "Cheap triage", "recorded": bool(s["triage_measured"]) or not s["triage_noops"],
            "estimate": bool(s["triage_measured"]), "tokens": int(round(triage_tokens)), "text": text,
            "formula": "tokens ≈ skipped packet characters ÷ 4 (input only; the runtime's own output is not counted)" if s["triage_measured"] else None,
        })
        for part, off, text in ((parts[0], distiller_off and not s["distiller_events"], "The log distiller is off for this run."),
                                (parts[1], nnfc_off, "No Need For Context is off for this run."),
                                (parts[2], triage_off and not s["triage_noops"], "Cheap triage is off for this run.")):
            if off:
                part.update({"off": True, "recorded": True, "estimate": False, "tokens": 0, "text": text, "formula": None})
        total = sum(part["tokens"] for part in parts if part["recorded"])
        return {"total": total, "parts": parts}

    # ------------------------------------------------------------------ views
    def snapshot(self) -> dict[str, Any]:
        return {
            "v": 1, "epoch": self.epoch, "cursor": self.cursor,
            "run": dict(self.run), "agents": [agent.wire() for agent in sorted(self.agents.values(), key=lambda a: a.order)],
            "rows": [self.nodes[node_id] for node_id in self.rows], "edges": list(self.edges), "now": dict(self.now),
            "savings": self.savings_view(), "narr": self.narr_view(),
            "segs": {agent: [list(segment) for segment in segments] for agent, segments in self.segs_sent.items()},
            "ctx": {agent: [list(point) for point in points] for agent, points in self.ctx_points.items()},
            "ticks": [self.nodes[tick] for tick in self.ticks],
        }

    def agent_name(self, agent_id: str) -> str:
        if agent_id == "task":
            return "Task"
        if agent_id in {"bello", "system"}:
            return "Bello"
        agent = self.agents.get(agent_id)
        return agent.name if agent else agent_id

    def node_details(self, node_id: str) -> dict[str, Any] | None:
        node = self.nodes.get(node_id)
        if node is None:
            return None
        return describe(self, node, self.details.get(node_id, {}))

    def agent_details(self, agent_id: str) -> dict[str, Any] | None:
        agent = self.agents.get(agent_id)
        if agent is None:
            return None
        blocks: list[dict[str, Any]] = []
        task = agent.task
        label = agent.task_label
        if agent.role in {"coder", "revision"}:
            task = self.task_text or ""
            label = ("Task, from the command" if self.task_from_command
                     else "Task, from " + (str(self.config.get("task_path") or "TASK.md").split("/")[-1]))
        if agent.role == "subagent" and not task:
            blocks.append({"type": "partial", "text": "The task its parent gave it is not recorded by this Bello version."})
        if agent.role == "subagent" and agent.closed and not agent.result_delivered and not self.run.get("activity"):
            blocks.append({"type": "partial", "text": "How its result reached the parent is not recorded by this Bello version."})
        if agent.ctx_limit:
            blocks.append({"type": "text", "text": f"No Need For Context compresses this agent's context at {agent.ctx_limit:,} tokens."})
        return {"id": agent_id, "roleText": ROLE_TEXT.get(agent.role, ""), "task": (task or "")[:6000] or None,
                "taskLabel": label, "blocks": blocks}


_ENGINE_NAMES = {"codex": "Codex", "claude-code": "Claude Code", "pi": "Pi", "acp": "ACP"}
# The ACP engine runs several harnesses; the model id's provider names the one used.
_ACP_HARNESS_NAMES = {"acp-claude": "Claude Agent (ACP)", "acp-opencode": "OpenCode (ACP)",
                      "acp-antigravity": "Antigravity (ACP)"}


def engine_name(engine: Any, model: Any = None) -> str | None:
    """Display name of an engine id ("claude-code" -> "Claude Code")."""
    if engine == "acp":
        return L_engine(model) or "ACP"
    if isinstance(engine, str) and engine:
        return _ENGINE_NAMES.get(engine, engine)
    return L_engine(model)


def L_engine(model: Any) -> str | None:
    if isinstance(model, str) and "/" not in model and model.startswith(("gpt-", "o3", "o4", "codex-")):
        return "Codex"  # Bello's unqualified ids are Codex models
    if not isinstance(model, str) or "/" not in model:
        return None
    provider = model.split("/", 1)[0]
    if provider.startswith("openai-codex") or provider == "codex":
        return "Codex"
    if provider.startswith("claude-code"):
        return "Claude Code"
    if provider.startswith("acp-"):
        return _ACP_HARNESS_NAMES.get(provider, "ACP")
    return "Pi"


_REPORT_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$")
# The parts of one finding the adversary must give (prompts.toml "findings"): bullets with these labels describe a
# finding, they are not findings of their own.
_FINDING_PARTS = re.compile(r"^(?:valid probe|why the probe is valid|probe|reproduction|repro|command|input|exact command(?: or input)?|"
                            r"preconditions?|relevant preconditions|raw result|raw observed (?:output|state)|observed(?: output| state)?|"
                            r"observation|expected|actual|reproducibility|ground|allowed ground|behavior family|evidence|result)\s*:",
                            re.I)
# Which record keeps the checker's full text: the log row, then the wake line (cut at 4,000), then the activity preview.
_TEXT_RANK = {"log": 3, "wakes": 2, "activity": 1}
_NUMBERED_ITEM = re.compile(r"^\d+[.)]\s+\S")
_BULLET_ITEM = re.compile(r"^[-*+]\s+(.*\S)")
PREVIEW_CHARS = 600  # activity.jsonl keeps the first 599 characters of a long text and adds "…"


def _cut_preview(text: Any) -> bool:
    """Whether a text is the activity log's cut preview rather than the full text.

    activity.text() keeps the first 599 characters, strips trailing spaces, and adds "…".
    """

    return isinstance(text, str) and len(text) >= PREVIEW_CHARS - 40 and text.endswith("…")


def _report_counts(text: Any) -> dict[str, Any] | None:
    """What the checker sent the coder, counted from the sections Bello validates.

    Bello accepts a report for the coder only with the sections "Findings requiring
    correction" and "Observations requiring investigation"; each kept finding and each
    observation is one top-level item (numbered items when the report numbers them,
    else bullets), and a downgraded finding is an observation that starts with
    "Downgraded finding:". The checker's free-text ``reason`` is never parsed. A count
    is None when its section holds text but no list items, and the whole result is None
    for a cut preview (the full text comes from log.jsonl or the wake file).
    """

    if not isinstance(text, str) or not text.strip() or _cut_preview(text):
        return None  # the activity preview: its full text comes later
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        heading = _REPORT_HEADING.match(line.strip())
        if heading:
            name = heading.group(1).strip().lower()
            current = ("findings" if name.startswith("findings requiring correction")
                       else "observations" if name.startswith("observations requiring investigation") else None)
            if current is not None:
                sections.setdefault(current, [])
            continue
        if current is not None:
            sections[current].append(line)
    if not sections:
        return None
    out: dict[str, Any] = {"findings_section": "findings" in sections, "observations_section": "observations" in sections,
                           "kept": 0, "observations": 0, "downgraded": 0}
    for name, lines in sections.items():
        numbered = [line for line in lines if _NUMBERED_ITEM.match(line)]
        bullets = [line for line in lines if _BULLET_ITEM.match(line)]
        details = [line for line in bullets if _FINDING_PARTS.match(_BULLET_ITEM.match(line).group(1).lstrip("*_` "))]
        items = numbered or bullets
        if (not items and any(line.strip() for line in lines)) or (not numbered and details):
            # Text without list items, or a finding's parts as bullets next to the findings: no count is sure.
            out["kept" if name == "findings" else "observations"] = None
            continue
        if name == "findings":
            out["kept"] = len(items)
        else:
            out["observations"] = len(items)
            out["downgraded"] = sum(1 for line in items
                                    if re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", line).lstrip("*_ ").startswith("Downgraded finding:"))
    return out


def describe(builder: MapBuilder, node: dict[str, Any], info: dict[str, Any]) -> dict[str, Any]:
    """Plain-words details for the panel. Only recorded values are used."""

    kind = node.get("k")
    agent_id = node.get("a") or "system"
    agent = builder.agents.get(agent_id)
    blocks: list[dict[str, Any]] = []
    text = info.get("text") or ""
    status_text = None
    status_color = None
    st = node.get("st")
    if node.get("h") in {"ph", "gap"}:
        return {"id": node["id"], "agentName": "", "kindLabel": KIND_LABEL.get(kind, ""), "title": node.get("t"),
                "t0": node.get("t0"), "t1": None, "status": "done", "text": text, "blocks": []}
    if node.get("h") == "tick":
        return _wake_check_details(builder, node, info)
    if st == "run":
        status_text, status_color = "in progress", "run"
    elif st == "fail":
        status_text, status_color = "failed", "fail"
    elif st == "deny":
        status_text, status_color = "denied", "fail"
    elif st == "info":
        status_text, status_color = "noted", "muted"
    else:
        status_text, status_color = "done", "ok"
    said = info.get("said_before")
    who = "The coder" if agent_id in {"coder", "revision"} else (agent.name if agent else "The agent")
    if kind in {"exec", "read", "search", "list", "web", "write", "tool"}:
        text = _action_sentence(kind, node, info, who)
        if said:
            text = f"{said}\n\n{text}" if text else said
    if info.get("redacted"):
        blocks.append({"type": "partial", "text": "This step named a private input (the coder-only plan), so its text is not recorded."})
    if kind == "think":
        message = info.get("message")
        text = ""
        if message:
            blocks.append(_quote("What the agent said", message, info.get("message_chars")))
    if kind in {"recv", "send", "user"} and info.get("message"):
        blocks.append(_quote("Message" if kind != "user" else "What you typed", info["message"], info.get("message_chars")))
    if kind == "cleanup" and info.get("error"):
        blocks.append({"type": "quote", "label": "What Bello recorded", "text": info["error"]})
    if kind == "billing":
        reason = {"sign_in": "not signed in", "subscription_limit": "subscription limit"}.get(info.get("reason"), "route failed")
        blocks.append({"type": "quote", "label": "Billing route",
                       "text": f"From: {info.get('from') or 'unknown'} (subscription)\nTo: {info.get('to') or 'unknown'} "
                               f"(API billing, the role's configured fallback)\nReason: {reason}"})
    if kind == "task" and info.get("task"):
        blocks.append({"type": "quote", "label": "Task", "text": info["task"][:3000]})
    if kind == "task":
        blocks.append(_run_facts(builder))
    if kind == "spawned":
        task = info.get("task")
        blocks.append({"type": "quote", "label": "Task from the parent", "text": task} if task else
                      {"type": "partial", "text": "The task its parent gave it is not recorded by this Bello version."})
    if kind == "batch":
        members = [member for member in info.get("members") or [] if member in builder.nodes]
        items = []
        for member in members:
            row = builder.nodes[member]
            took = (row["t1"] - row["t0"]) if row.get("t1") is not None and row.get("t0") is not None else None
            parts = [row.get("t") or ""]
            waited = builder.details.get(member, {}).get("queued_ms")
            if waited:
                parts.append(f"waited {waited / 1000:.1f} s for a slot")
            if took is not None:
                parts.append(f"ran {_duration(took)}")
            pills = [pill[0] for pill in row.get("p", []) if pill[1] in {"ok", "fail"}]
            if pills:
                parts.append(pills[0])
            items.append({"title": " · ".join(parts), "ts": row.get("t0"),
                          "clock": _clock(row.get("t0"), builder.run.get("started"))})
        if items:
            blocks.append({"type": "members", "label": f"Side by side ({len(items)})", "items": items})
        facts = []
        if info.get("parallel"):
            facts.append(["Most at once", info["parallel"]])
        if info.get("queued") is not None:
            facts.append(["Waited for a slot", info["queued"]])
        if facts:
            blocks.append({"type": "kv", "label": "Bello's batch record", "items": facts})
        elif not info.get("recorded"):
            blocks.append({"type": "partial", "text": "Seen from the commands' own start and end times; this Bello "
                                                      "version wrote no batch record with the waits for a slot."})
    if kind == "spawn":
        items = []
        for child in (info.get("spawned") or []):
            child_agent = builder.agents.get(child)
            if child_agent is None:
                continue
            items.append({"agent": child, "name": child_agent.name, "model": child_agent.model,
                          "task": (info.get("tasks") or {}).get(child) or child_agent.task, "node": builder.sub_start.get(child)})
        if items:
            blocks.append({"type": "spawns", "label": "Spawned subagents", "items": items})
    files = info.get("files") or []
    if files:
        block = {"type": "files", "label": "Files", "items": [L.short_path(f, builder.config.get("project_root")) for f in files[:24]],
                 "more": max(0, (info.get("files_total") or len(files)) - min(24, len(files)))}
        # what Bello knows of a small action's files: how much a read read; whether a write made a file or changed one
        if kind == "read" and isinstance(info.get("output_chars"), int):
            block["chars"] = info["output_chars"]
        if info.get("change_kinds"):
            block["changes"] = info["change_kinds"][:24]
        if info.get("change_lines"):
            block["lines"] = info["change_lines"][:24]
        if info.get("change_created"):
            block["created"] = info["change_created"][:24]
        blocks.append(block)
    elif kind == "write" and info.get("workspace_changed_total") is not None:
        blocks.append({"type": "partial", "text": "Which files this change touched is not recorded by this Bello version. "
                                                  f"The workspace had {L.plural(info['workspace_changed_total'], 'changed file')} at this point."})
    if info.get("command") and kind in {"exec", "read", "search", "list", "web", "write", "approval"}:
        exit_code = info.get("exit")
        result = None
        result_color = None
        if st == "run":
            result, result_color = "running", "run"
        elif info.get("timed_out"):
            result, result_color = "timed out", "fail"
        elif isinstance(exit_code, int):
            summary = test_summary(info.get("output_tail"))
            result = f"exit {exit_code}" + (f" · {summary[0]} of {summary[1]} pass" if summary else "")
            result_color = "ok" if exit_code == 0 else "fail"
        duration = info.get("duration_ms")
        note_parts = []
        if duration is not None:
            note_parts.append(f"It took {_duration(duration / 1000)}.")
        if info.get("queued_ms"):
            note_parts.append(f"Smart Execution queued it for {info['queued_ms'] / 1000:.1f} s until a slot was free.")
        if info.get("distill"):
            note_parts.append("The output went through the log distiller before the agent read it.")
        if info.get("approval"):
            approval = info["approval"]
            if approval.get("decision") in {"deny", "decline"}:
                note_parts.append(f"The {approval.get('by') or 'runtime'} denied it" + (f": {approval.get('reason')}" if approval.get("reason") else "."))
            else:
                note_parts.append(f"It needed approval; the {approval.get('by') or 'policy'} approved it" + (f": {approval.get('reason')}" if approval.get("reason") else "."))
        trace = info.get("trace") or {}
        if trace.get("validation_type"):
            outcome = trace.get("trusted_validation_outcome")
            note_parts.append(f"Bello counted it as a {str(trace['validation_type']).replace('_', ' ')} check" + (f" that {outcome}." if outcome else "."))
        blocks.append({"type": "command", "label": "Command" + (" · Smart Execution" if info.get("queued_ms") is not None else ""),
                       "cmd": L.unwrap_shell(info["command"]), "result": result, "resultColor": result_color, "cwd": None,
                       "note": " ".join(note_parts) or None})
        if info.get("output_head"):
            blocks.append({"type": "output", "label": "Output, first lines", "text": info["output_head"], "part": "head"})
        if info.get("output_tail"):
            blocks.append({"type": "output", "label": "Output, last lines", "text": info["output_tail"]})
    elif kind == "exec" and info.get("src") in {"events"}:
        blocks.append({"type": "partial", "text": "The command line is not recorded by this Bello version."})
    distill = info.get("distill")
    if distill:
        before, after = distill.get("in"), distill.get("out")
        pct = round((1 - after / before) * 100) if before else 0
        blocks.append({"type": "bars", "label": "Log distiller", "a": before, "b": after, "unit": "bytes",
                       "aLabel": "Raw command output", "bLabel": "What the agent read", "color": "distill",
                       "note": f"{pct}% less for the agent to read (≈ {int(before / 4):,} → {int(after / 4):,} tokens, estimated at 4 bytes per token)"})
        if distill.get("matched", "").startswith("by time"):
            blocks.append({"type": "partial", "text": "The native Codex distiller does not name the command; this one was matched by time."})
    if kind == "nnfc":
        before, after = info.get("before"), info.get("after")
        if before is not None and after is not None:
            blocks.append({"type": "bars", "label": "No Need For Context", "a": before, "b": after, "unit": "tok",
                           "aLabel": "Context before", "bLabel": "Context after", "color": "nnfc",
                           "note": f"The context is {round((1 - after / before) * 100) if before else 0}% smaller"})
        elif before is not None:
            blocks.append({"type": "kv", "label": "No Need For Context", "items": [["Context before", f"{before:,} tok", True],
                                                                                  ["Context after", "unchanged (skipped)" if info.get("category") else "not measured yet", False]]})
        if info.get("summarized_rounds") is not None:
            blocks.append({"type": "kv", "items": [["Rounds summarized", info.get("summarized_rounds")],
                                                   ["Rounds kept", info.get("retained_rounds")]]})
        if info.get("category"):
            blocks.append({"type": "kv", "items": [["Why it was skipped", str(info["category"]).replace("_", " ")],
                                                   ["Stage", info.get("stage")]]})
    if kind == "check":
        text, check_blocks = _checker_text(info, st)
        blocks.extend(check_blocks)
    if kind in {"triage", "alert", "review", "attack", "check", "deny"}:
        decision = info.get("decision") if kind != "check" else None
        reason = info.get("reason")
        message = info.get("message") if kind != "check" else None  # the checker's own blocks show what it sent
        if kind == "triage":
            triggers = L.trigger_words(info.get("triggers"))
            if decision == "noop":
                text = (f"Triage checked the {triggers} trigger and decided the full runtime was not needed"
                        + (f": {L.TRIAGE_REASON_WORDS.get(info.get('reason_code'), info.get('reason_code'))}." if info.get("reason_code") else "."))
            elif decision == "escalate":
                text = f"Triage checked the {triggers} trigger and escalated to the full runtime" + (f" as wake #{info.get('wake')}." if info.get("wake") else ".")
            elif st == "run":
                text = f"Triage is checking the {triggers} trigger."
            if info.get("packet_chars"):
                blocks.append({"type": "kv", "label": "Skipped runtime wake", "items": [
                    ["Packet size", f"{info['packet_chars']:,} characters", True],
                    ["≈ tokens (estimate)", f"{int(info['packet_chars'] / 4):,}", True]]})
        elif kind == "deny" and info.get("by") not in {None, "runtime"}:
            text = ("The runtime was asked but gave no usable answer in time, so Bello denied the request by its rules."
                    if str(reason or "").startswith("supervisor approval fallback failed")
                    else "Bello denied this request by its own rules; no model was asked.")
            if reason:
                blocks.append({"type": "quote", "label": "Bello's reason", "text": reason})
        elif reason:
            text = reason if not text or kind in {"alert", "review", "deny"} else text
        if kind == "attack":
            run, max_runs = info.get("run"), info.get("max_runs")
            text = (f"Attacked a separate copy of the project" + (f" (run {run} of {max_runs})." if run and max_runs else ".")
                    + (" Its report is written; the findings checker decides what of it reaches the coder."
                       if info.get("reported") and st != "fail" else ""))
        if decision or message:
            blocks.append({"type": "decision", "label": "Decision", "decision": str(decision).replace("_", " ") if decision else None,
                           "color": {"accept": "ok", "noop": "muted", "intervene": "runtime", "return": "warn", "deny": "fail",
                                     "restart": "runtime", "escalate": "runtime"}.get(str(decision), "muted"),
                           "reason": reason if kind not in {"alert", "review", "deny"} else None,
                           "message": message, "messageLabel": "Sent to the coder"})
        trouble = info.get("provider") or []
        if trouble:
            blocks.append({"type": "checklist", "label": "Its model call", "items": [
                {"text": entry.get("message") or entry.get("reason") or str(entry.get("event_type") or ""),
                 "status": L.REVIEW_ERROR_WORDS.get(str(entry.get("failure") or ""), "")
                 or str(entry.get("event_type") or "").removeprefix("provider/").replace("_", " "), "color": "warn"}
                for entry in trouble[-10:]]})
        if info.get("error") and kind in {"attack", "review", "alert"}:
            blocks.append({"type": "quote", "label": "What Bello recorded", "text": info["error"]})
        requests = [entry for entry in info.get("approvals") or [] if entry.get("command") or entry.get("decision")]
        if requests:
            blocks.append({"type": "checklist", "label": "Requests to leave its sandbox", "items": [
                {"text": L.command_title(entry.get("command")).title if entry.get("command") else "A request",
                 "status": ("denied" if entry["decision"] == "deny" else "approved") + f" by {entry.get('by') or 'policy'}"
                 if entry.get("decision") else "waiting",
                 "color": "fail" if entry.get("decision") == "deny" else ("ok" if entry.get("decision") else "warn")}
                for entry in requests[:20]]})
        surface = info.get("behavior_surface") or []
        if surface:
            blocks.append({"type": "checklist", "label": "Behavior surface", "items": [
                {"text": item.get("text") or "", "status": item.get("status") or "", "color": "ok" if item.get("status") in {"verified", "covered"} else "muted"}
                for item in surface]})
        for key, label_text in (("uncovered", "Uncovered behaviors"), ("gaps", "Validation gaps")):
            if info.get(key):
                blocks.append({"type": "checklist", "label": label_text, "items": [{"text": t, "status": "•", "color": "warn"} for t in info[key]]})
        if info.get("changed_files"):
            blocks.append({"type": "files", "label": "Files in the review", "items": [L.short_path(f) for f in info["changed_files"][:24]],
                           "more": max(0, len(info["changed_files"]) - 24)})
        compactions = [entry for entry in info.get("compactions") or [] if entry.get("before")]
        if compactions:
            blocks.append({"type": "checklist", "label": "No Need For Context (this reviewer's context)", "items": [
                {"text": (f"{entry['before']:,} → {entry['after']:,} tokens" if entry.get("after") is not None and not entry.get("failed")
                          else f"{entry['before']:,} tokens, compression skipped"
                          + (f" ({str(entry.get('category')).replace('_', ' ')})" if entry.get("category") else "")),
                 "status": "done" if not entry.get("failed") else "skip", "color": "nnfc" if not entry.get("failed") else "muted"}
                for entry in compactions]})
        steps = info.get("steps") or []
        if steps:
            blocks.append({"type": "members", "label": f"What it ran ({len(steps)})",
                           "items": [{"title": step["title"] + (f" · exit {step['exit']}" if isinstance(step.get("exit"), int) else ""),
                                      "clock": _clock(step.get("ts"), builder.run.get("started")), "ts": step.get("ts")}
                                     for step in steps[-30:]]})
        if info.get("wake_offset") is not None:
            blocks.append({"type": "packet", "offset": info["wake_offset"], "label": "What the reviewer read"})
        meta = []
        if info.get("wake") is not None:
            meta.append(["Wake", f"#{info['wake']}"])
        if info.get("latency_ms") is not None:
            meta.append(["Took", _duration(info["latency_ms"] / 1000)])
        if info.get("attempt"):
            meta.append(["Attempt", info["attempt"]])
        if info.get("report_chars"):
            meta.append(["Report", f"{info['report_chars']:,} characters"])
        if meta:
            blocks.append({"type": "kv", "items": meta})
    if kind == "restart":
        reason = info.get("reason")
        if reason:
            blocks.append({"type": "quote", "label": "Why", "text": reason})
    if kind == "transport":
        items = [["Lost", info.get("error"), True]] if info.get("error") else []
        items += [[f"Attempt {entry.get('attempt')}", f"failed: {entry.get('error')}", True] for entry in info.get("attempts") or []]
        if info.get("recovered_on"):
            items.append(["Engine", f"restarted on attempt {info['recovered_on']} of 3"])
        if info.get("replayed"):
            items.append(["Coder", "its turn had ended during the outage; Bello replayed its last message"])
        if info.get("resume_error"):
            items.append(["Resume", f"failed: {info['resume_error']}", True])
        if info.get("new_thread"):
            items.append(["New coder thread", info["new_thread"], True])
        if items:
            blocks.append({"type": "kv", "label": "What Bello recorded", "items": items})
    for note in info.get("notes") or []:
        blocks.append({"type": "quote", "label": "Bello noted", "text": note})
    if kind == "report" and (info.get("workspace") or info.get("error")):
        items = [["Kept at", info.get("workspace"), True]] if info.get("workspace") else []
        if info.get("error"):
            items.append(["Error", f"{info.get('error_type') or 'error'}: {info['error']}", True])
        blocks.append({"type": "kv", "label": "Coder's copy", "items": items})
    if kind == "end" and info.get("end_detail"):
        blocks.append({"type": "quote", "label": "What Bello recorded", "text": info["end_detail"]})
    if kind == "finish" and info.get("reason"):
        blocks.append({"type": "quote", "label": "What Bello recorded", "text": info["reason"]})
    if kind == "plan" and info.get("steps"):
        blocks.append({"type": "checklist", "label": "Plan", "items": [
            {"text": step.get("step") or "", "status": {"completed": "done", "inProgress": "now", "pending": "next"}.get(step.get("status"), step.get("status") or ""),
             "color": "ok" if step.get("status") == "completed" else ("run" if step.get("status") == "inProgress" else "muted")}
            for step in info["steps"]]})
    if kind == "done" and info.get("files"):
        pass
    if info.get("reasoning") and kind not in {"think"}:
        blocks.append({"type": "quote", "label": "Reasoning summary before this step", "text": info["reasoning"]})
    elif info.get("reasoning") and kind == "think":
        blocks.append({"type": "quote", "label": "Reasoning summary", "text": info["reasoning"]})
    if info.get("unrecorded_before"):
        blocks.append({"type": "partial", "text": f"{L.plural(info['unrecorded_before'], 'earlier step')} of this agent (messages, reasoning or tool calls) "
                                                  "left no content in this Bello version's files."})
    if agent is not None and agent.role not in {"triage"} and kind not in {"phase", "gap"}:
        model = info.get("model") or info.get("agent_model") or agent.model
        blocks.append({"type": "agent", "role": agent.role, "model": model, "effort": info.get("agent_effort") or agent.effort,
                       "ctx": node.get("cx") if node.get("cx") is not None else info.get("ctx"), "ctxLimit": agent.ctx_limit})
    links = []
    for edge in builder.edge_index.get(node["id"], []):
        other = edge["to"] if edge["f"] == node["id"] else edge["f"]
        other_node = builder.nodes.get(other)
        if other_node is None:
            continue
        links.append({"dir": "to" if edge["f"] == node["id"] else "from", "node": other, "title": other_node.get("t"), "agent": other_node.get("a")})
    if links:
        blocks.append({"type": "links", "items": links[:12]})
    source = node.get("ts") or ""
    title_source = {"message": "the agent's own words", "task": "the task file", "command": "the command line"}.get(
        source, "a fixed template from recorded data" if source.startswith("template:") else source)
    kind_label = KIND_LABEL.get(kind, kind or "")
    if kind == "alert":
        kind_label = {"intervene": "intervention", "restart": "restart request", "pause": "pause",
                      "approve": "approval", "deny": "denial"}.get(str(info.get("decision")), "check")
    elif kind == "review":
        kind_label = {"accept": "accept", "return": "send back", "restart": "restart"}.get(str(info.get("decision")), "review")
    agent_name = builder.agent_name(agent_id)
    if kind_label.lower() == agent_name.lower():
        kind_label = ""  # not "Task task"
    return {
        "id": node["id"], "agentName": agent_name, "kindLabel": kind_label,
        "title": node.get("t"), "titleSource": title_source, "t0": node.get("t0"), "t1": node.get("t1"),
        "status": "running" if st == "run" else "done", "statusText": status_text, "statusColor": status_color,
        "text": text, "blocks": blocks,
    }


def _wake_check_details(builder: MapBuilder, node: dict[str, Any], info: dict[str, Any]) -> dict[str, Any]:
    """A wake check: Bello's trace of one coder action against the runtime's wake triggers (runtime_trace.jsonl)."""

    trace = info.get("trace") or {}
    rows = [["Coder action", builder.nodes.get(info.get("of") or "", {}).get("t") or "not on the map"]]
    if trace.get("validation_type"):
        rows.append(["Bello counted it as", str(trace["validation_type"]).replace("_", " ") + " check"])
    if trace.get("changed_lines") is not None:
        rows.append(["Workspace diff", f"{L.plural(trace.get('changed_files_count') or 0, 'file')}, {L.plural(trace['changed_lines'], 'line')}"])
    rows.append(["Trigger", ", ".join(trace.get("trigger_reasons") or []) or "none fired"])
    blocks: list[dict[str, Any]] = [{"type": "kv", "label": "Bello's record (runtime_trace.jsonl)", "items": rows}]
    if info.get("of") in builder.nodes:
        action = builder.nodes[info["of"]]
        blocks.append({"type": "links", "items": [{"dir": "from", "node": info["of"], "title": action.get("t"),
                                                   "agent": action.get("a")}]})
    return {"id": node["id"], "agentName": builder.agent_name("runtime"), "kindLabel": "wake check", "title": node.get("t"),
            "titleSource": "template:wake-check", "t0": node.get("t0"), "t1": None, "status": "done",
            "statusText": "no wake", "statusColor": "muted", "text": info.get("text") or "", "blocks": blocks}


def _plain_text(text: Any) -> str:
    """A text with its whitespace runs collapsed: the normalizer collapses typed lines, deliveries keep theirs."""

    return " ".join(str(text or "").split())


def _unreviewed_sentence(change: dict[str, Any], started: float | None) -> str:
    review = {"completion": "the completion review", "adversary": "the adversary's attack"}.get(change.get("review_kind") or "")
    when = _clock(change.get("ts"), started)
    if review is None:
        return "No review looked at the coder's work, so it is left for you to check."
    return (f"The coder edited files after the last review ({review})" + (f", at {when}" if when else "")
            + "; these last edits are left for you to check.")


def _end_text(status: str | None, finalize: str | None, change: dict[str, Any] | None, started: float | None) -> str:
    """The end vertex's sentence: how the run ended, in plain words; Bello's own text follows it."""

    if status is None:
        return ("Bello's controller for this run is no longer running, but the run's status is still not final: Bello "
                "recorded no outcome. That happens when it is stopped with Ctrl+C or killed, when the computer shuts "
                "down, or when its watchdog gives up after three crash restores; the records cannot tell which.")
    if status == "complete":
        if finalize == "review-off":
            text = "Bello finished the run without a review: completion review and the adversary are off."
        elif finalize == "budget":
            text = "Bello finished the run without another review: the review budget was used up."
        else:
            text = "The run is complete."
        if change is not None and finalize != "review-off":
            text += " " + _unreviewed_sentence(change, started)
        return text
    return {"escalated": "Bello stopped the run and escalated it for a person to look at.",
            "stuck": "Bello stopped the run: the coder kept failing and restarts did not help.",
            "provider_failure": "The run stopped before it could finish.",
            "exited": "You stopped the run."}.get(status, f"Bello finished the run with status {L.status_words(status)}.")


def _checker_text(info: dict[str, Any], st: str | None) -> tuple[str, list[dict[str, Any]]]:
    """The findings checker's panel: what it did, what it sent the coder, and its own summary."""

    blocks: list[dict[str, Any]] = []
    outcome = info.get("outcome")
    sent = info.get("report_to_coder")
    counts = info.get("counts") or {}
    if st == "run" and not outcome:
        return ("The findings checker is reading the adversary's raw report and the task. It decides which findings "
                "and observations reach the coder; nothing reaches the coder until it answers."), blocks
    if outcome == "failed":
        failure = str(info.get("failure") or "")
        if failure.startswith(("adversary normalization", "adversary report is not bound")):
            why = "The findings checker decided, but Bello refused its decision because the run had changed meanwhile."
        elif "agent is unavailable" in failure:
            why = "Bello could not start the findings checker."
        else:
            why = "The findings checker gave no usable decision."
        text = (why + " Bello never sends the adversary's raw report in its place, so nothing reached the coder"
                + (" and Bello ended the run as a provider failure." if failure else "."))
        if failure:
            blocks.append({"type": "quote", "label": "What Bello recorded", "text": failure})
        return text, blocks
    if outcome == "discarded":
        return ("The run changed while the findings checker worked (a restart or a pause), so Bello discarded its "
                "result and nothing reached the coder."), [{"type": "quote", "label": "What Bello recorded", "text": info.get("discarded") or ""}]
    if outcome == "nothing":
        text = "The findings checker read the adversary's raw report and the task, and sent the coder nothing."
    else:
        parts = []
        if counts.get("kept") is not None:
            parts.append(L.plural(counts["kept"], "kept finding"))
        if counts.get("observations") is not None and (counts.get("observations") or not parts):
            parts.append(L.plural(counts["observations"], "observation"))
        text = ("The findings checker read the adversary's raw report and the task, and sent the coder "
                + (" and ".join(parts) if parts else "the report below") + ".")
        if counts.get("downgraded"):
            text += f" {L.plural(counts['downgraded'], 'observation')} of them {'is a finding' if counts['downgraded'] == 1 else 'are findings'} it downgraded."
        items = [["Findings kept", counts.get("kept") if counts.get("kept") is not None else "not counted"],
                 ["Observations passed on", counts.get("observations") if counts.get("observations") is not None else "not counted"]]
        if counts.get("downgraded"):
            items.append(["Of them, downgraded findings", counts["downgraded"]])
        if counts:
            blocks.append({"type": "kv", "label": "What reached the coder", "items": items})
        if sent:
            blocks.append({"type": "quote", "label": "Sent to the coder", "text": sent})
        if counts:
            blocks.append({"type": "partial", "text": "Counted from the sections of what it sent; its own summary below is the model's words."})
    if info.get("checker_reason"):
        blocks.append({"type": "quote", "label": "The checker's own summary", "text": info["checker_reason"]})
    return text, blocks


def _quote(label: str, text: str, chars: int | None) -> dict[str, Any]:
    """A quoted message; ``more`` is its full length when the activity log kept only a preview."""

    block: dict[str, Any] = {"type": "quote", "label": label, "text": text}
    if isinstance(chars, int) and chars > len(text):
        block["more"] = chars
    return block


def _run_facts(builder: MapBuilder) -> dict[str, Any]:
    """What the header used to show as badges, on demand with the task."""

    run = builder.run
    items: list[list[Any]] = []
    if run.get("project"):
        items.append(["Project", run["project"], True])
    items.append(["Status", L.status_words(run.get("status"))])
    if (run.get("generation") or 0) > 0 or (run.get("restarts") or 0) > 0:
        items.append(["Generation", f"{run.get('generation') or 0} ({L.plural(run.get('restarts') or 0, 'restart')})"])
    items.append(["Goal mode", "on" if run.get("goal") else "off"])
    threshold = run.get("nnfcThreshold")
    items.append(["No Need For Context", f"at {threshold:,} tokens" if threshold else ("on" if run.get("nnfc") else "off")])
    if run.get("rateLimit") is not None:
        items.append(["Rate limit used", f"{round(run['rateLimit'])}%"])
    if builder.metrics is not None:
        checked, woke = builder.metrics["checked"], builder.metrics["woke"]
        items.append(["Runtime trigger checks", f"{L.plural(checked, 'coder action')}, "
                      + (f"{woke} woke the runtime" if woke else "none woke the runtime")])
    if run.get("warnings"):
        items.append(["Engine warnings", f"{run['warnings']} (Bello keeps no text for them)"])
    if run.get("unreadable"):
        items.append(["Records the map could not read", str(run["unreadable"])])
    if run.get("version"):
        items.append(["Bello", str(run["version"])])
    items.append(["Activity log", "yes" if run.get("activity") else "no: recorded by an older Bello, partial data"])
    return {"type": "kv", "label": "This run", "items": items}


def _is_test_run(info: dict[str, Any]) -> bool:
    """A command that ran tests: a test summary in its output, Bello counted it as a behavioral check, or a test runner."""

    if test_summary(info.get("output_tail")):
        return True
    trace = info.get("trace") or {}
    if trace.get("validation_type") in {"behavioral", "behavior_demo"}:
        return True
    return L.is_test_command(info.get("command") or info.get("approval_command"))


def _duration(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    if seconds < 10:
        return f"{seconds:.1f} s"
    if seconds < 60:
        return f"{int(round(seconds))} s"
    minutes, rest = divmod(int(round(seconds)), 60)
    if minutes < 60:
        return f"{minutes} min {rest} s" if rest else f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min"


def _action_sentence(kind: str, node: dict[str, Any], info: dict[str, Any], who: str) -> str:
    """One or two plain sentences built only from recorded values."""

    running = node.get("st") == "run"
    if kind == "exec" or (kind in {"read", "search", "list", "web"} and info.get("command")):
        command = info.get("command")
        short = L.command_shape(command).short if command else "a command"
        if kind != "exec":
            short = node.get("t", short)
            short = short[0].lower() + short[1:] if short else short
            verb_sentence = f"{who} used a shell command to {short}."
        else:
            verb_sentence = f"{who} {'is running' if running else 'ran'} {short}."
        if running:
            return verb_sentence
        parts = [verb_sentence]
        exit_code = info.get("exit")
        summary = test_summary(info.get("output_tail"))
        if info.get("timed_out"):
            parts.append("It timed out.")
        elif isinstance(exit_code, int):
            if summary:
                parts.append(f"It exited with code {exit_code}: {summary[0]} of {summary[1]} tests passed."
                             if exit_code else f"{summary[0]} of {summary[1]} tests passed.")
            else:
                parts.append(f"It exited with code {exit_code}." if exit_code else "It finished without errors.")
        distill = info.get("distill")
        if distill and distill.get("in"):
            parts.append(f"The log distiller cut the output from {_kb(distill['in'])} to {_kb(distill.get('out'))} "
                         f"before {who.lower() if who.startswith('The ') else who} read it.")
        return " ".join(parts)
    if kind == "write":
        files = info.get("files") or []
        total = info.get("files_total") or len(files)
        if total:
            return f"{who} {'is writing' if running else 'wrote'} {L.plural(total, 'file')}."
        return f"{who} changed files; which ones is not recorded by this Bello version."
    if kind == "read":
        files = info.get("files") or []
        return f"{who} read {L.plural(len(files), 'file') if files else 'a file'}."
    if kind == "search":
        query = info.get("query")
        return f"{who} searched the code" + (f" for “{query}”." if query else ".")
    if kind == "list":
        return f"{who} listed files."
    if kind == "web":
        query = info.get("query")
        return f"{who} searched the web" + (f" for “{query}”." if query else ".")
    if kind == "tool":
        tool = info.get("tool")
        server = info.get("server")
        if tool:
            return f"{who} used the tool {tool}" + (f" from {server}." if server else ".")
        return f"{who} used a tool; its name is not recorded by this Bello version."
    return ""


def _clock(ts: float | None, start: float | None) -> str:
    if ts is None or start is None:
        return ""
    seconds = max(0, int(round(ts - start)))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"
