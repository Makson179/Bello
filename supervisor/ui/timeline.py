"""What each agent was doing when: the run graph's tracks.

The builder (:mod:`supervisor.ui.mapbuilder`) feeds this module spans from Bello's records
and asks for an agent's segments. A segment is ``[t0, t1, type, caption]`` in epoch
seconds; ``t1`` is ``None`` while it is still open (it runs until now). Types:

``work``     the agent's turn runs (the coder and subagents), or a supervision check runs
``wait``     waiting for someone: its subagents, its own commands, a review, the adversary
``sleep``    a reviewer before its turn comes
``watch``    the runtime supervisor between its checks
``standby``  cheap triage between its checks
``idle``     between turns, or done
``nnfc``     a context compaction runs (No Need For Context, or the engine's own)

Everything comes from records: turn starts and ends, Bello's mark of a wait for subagents
(``wait`` records, or a Codex ``wait_agent`` item), commands and Smart Execution batches,
compactions, the checks of each supervision agent and when each subagent started and
delivered. Runs recorded before the ``wait`` record existed have no wait marks: there the
coder counts as waiting while its subagents run and it does nothing until one of them reports.
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from typing import Any

LONG_COMMAND = 1.0  # seconds: a command this long is a strand of its own, and its agent waits for it
SHORT_GAP = 2.0  # seconds of Bello's own work between a turn and a check: drawn as part of the wait
SLIVER = 0.05  # seconds: a segment this short is drawn as part of the one before it
EPS = 1e-6

WORKERS = {"coder", "revision", "subagent"}
REVIEW_WORDS = {"completion": "the review", "adversary": "the adversary", "checker": "the findings check",
                "runtime": "the runtime"}


@dataclass
class Spans:
    """Everything known about one agent's time."""

    role: str
    first: float | None = None                                      # when the agent first appears
    turns: list[list[Any]] = field(default_factory=list)            # [t0, t1 | None]
    waits: list[list[Any]] = field(default_factory=list)            # wait for subagents: [t0, t1 | None]
    marks: list[float] = field(default_factory=list)                # own record times (the fallback for waits)
    commands: dict[str, list[Any]] = field(default_factory=dict)    # row -> [t0, t1 | None, batch row | None]
    batches: dict[str, list[Any]] = field(default_factory=dict)     # batch row -> [t0, t1 | None, count]
    compactions: dict[str, list[Any]] = field(default_factory=dict)  # row -> [t0, t1 | None]
    distills: dict[str, list[Any]] = field(default_factory=dict)    # row -> [command ended, distilled output delivered]
    checks: list[list[Any]] = field(default_factory=list)           # reviewer: [t0, t1 | None, outcome, key]
    check_index: dict[str, list[Any]] = field(default_factory=dict)  # key -> its entry in checks
    life: list[Any] | None = None                                   # subagent: [spawned, delivered or closed | None]
    children: list[str] = field(default_factory=list)


def _clip(span: list[Any], lo: float, hi: float | None) -> tuple[float, float | None] | None:
    a, b = span[0], span[1]
    if a is None:
        return None
    start = max(a, lo)
    if hi is not None and start >= hi - EPS:
        return None
    if b is None:
        return start, hi
    end = b if hi is None else min(b, hi)
    if end <= start + EPS:
        return None
    return start, end


def _covers(span: tuple[float, float | None], a: float, b: float | None) -> bool:
    lo, hi = span
    if lo > a + EPS:
        return False
    if hi is None:
        return True
    return b is not None and hi >= b - EPS


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


class Timeline:
    """Spans per agent, and the segments the page draws from them."""

    def __init__(self) -> None:
        self.agents: dict[str, Spans] = {}
        self.start: float | None = None
        self.end: float | None = None
        self.dirty: set[str] = set()

    # ------------------------------------------------------------------ input
    def spans(self, agent: str, role: str) -> Spans:
        spans = self.agents.get(agent)
        if spans is None:
            spans = self.agents[agent] = Spans(role=role)
        return spans

    def touch(self, agent: str) -> None:
        """An agent's spans changed; its parent (waiting for it) and the coder (waiting for a review) may too."""

        self.dirty.add(agent)
        spans = self.agents.get(agent)
        if spans is None:
            return
        for parent, other in self.agents.items():
            if agent in other.children:
                self.dirty.add(parent)
        if spans.role in REVIEW_WORDS:
            for name, other in self.agents.items():
                if other.role in {"coder", "revision"}:
                    self.dirty.add(name)

    def seen(self, agent: str, role: str, ts: float | None) -> None:
        if ts is None:
            return
        spans = self.spans(agent, role)
        if spans.first is None or ts < spans.first:
            spans.first = ts
            self.touch(agent)
        if self.start is None or ts < self.start:
            self.start = ts
            self.dirty.update(self.agents)

    def mark(self, agent: str, role: str, ts: float | None) -> None:
        """One of the agent's own records (an action, a message): it was busy then."""

        if ts is None:
            return
        self.seen(agent, role, ts)
        spans = self.spans(agent, role)
        if not spans.marks or ts >= spans.marks[-1]:
            spans.marks.append(ts)
        else:
            bisect.insort(spans.marks, ts)
        if len(spans.marks) > 20000:
            del spans.marks[:5000]
        self.touch(agent)

    def turn_started(self, agent: str, role: str, ts: float) -> None:
        spans = self.spans(agent, role)
        self.seen(agent, role, ts)
        if spans.turns and spans.turns[-1][1] is None:
            return  # still the same turn (a second record of its start)
        spans.turns.append([ts, None])
        self.touch(agent)

    def turn_finished(self, agent: str, role: str, ts: float) -> None:
        spans = self.spans(agent, role)
        if spans.turns and spans.turns[-1][1] is None:
            spans.turns[-1][1] = max(ts, spans.turns[-1][0])
        elif not spans.turns:
            spans.turns.append([spans.first if spans.first is not None else ts, ts])
        self.touch(agent)

    def wait(self, agent: str, role: str, ts: float, *, ended: bool) -> None:
        spans = self.spans(agent, role)
        if not ended:
            if not spans.waits or spans.waits[-1][1] is not None:
                spans.waits.append([ts, None])
        elif spans.waits and spans.waits[-1][1] is None:
            spans.waits[-1][1] = max(ts, spans.waits[-1][0])
        self.touch(agent)

    def command(self, agent: str, role: str, row: str, t0: float | None, t1: float | None, batch: str | None = None) -> None:
        if t0 is None:
            return
        spans = self.spans(agent, role)
        current = spans.commands.get(row)
        if current == [t0, t1, batch or (current[2] if current else None)]:
            return
        spans.commands[row] = [t0, t1, batch or (current[2] if current else None)]
        self.touch(agent)

    def batch(self, agent: str, role: str, row: str, t0: float, t1: float | None, count: int) -> None:
        spans = self.spans(agent, role)
        if spans.batches.get(row) == [t0, t1, count]:
            return
        spans.batches[row] = [t0, t1, count]
        self.touch(agent)

    def compaction(self, agent: str, role: str, row: str, t0: float, t1: float | None) -> None:
        spans = self.spans(agent, role)
        spans.compactions[row] = [t0, t1]
        self.touch(agent)

    def distill(self, agent: str, role: str, row: str, t0: float, t1: float) -> None:
        """The log distiller read a command's output from t0 (the command ended) to t1 (the agent got it)."""

        spans = self.spans(agent, role)
        if spans.distills.get(row) == [t0, t1]:
            return
        spans.distills[row] = [t0, t1]
        self.touch(agent)

    def check(self, agent: str, role: str, t0: float, t1: float | None, outcome: str | None, *, key: str) -> None:
        """A supervision check (runtime, completion review, adversary, findings check) ran from t0 to t1."""

        spans = self.spans(agent, role)
        entry = spans.check_index.get(key)
        if entry is not None:
            if entry[1:3] != [t1, outcome]:
                entry[1], entry[2] = t1, outcome
                self.touch(agent)
            return
        self.seen(agent, role, t0)
        entry = [t0, t1, outcome, key]
        spans.check_index[key] = entry
        if spans.checks and t0 < spans.checks[-1][0]:
            spans.checks.append(entry)
            spans.checks.sort(key=lambda item: item[0])
        else:
            spans.checks.append(entry)
        self.touch(agent)

    def child(self, parent: str, parent_role: str, child: str, t0: float) -> None:
        spans = self.spans(parent, parent_role)
        if child not in spans.children:
            spans.children.append(child)
        kid = self.spans(child, "subagent")
        self.seen(child, "subagent", t0)
        if kid.life is None:
            kid.life = [t0, None]
        self.touch(child)
        self.dirty.add(parent)

    def delivered(self, child: str, ts: float | None) -> None:
        """The subagent's result reached its parent, or it was closed: it stops working for it."""

        kid = self.agents.get(child)
        if kid is None or kid.life is None or ts is None:
            return
        if kid.life[1] is None or ts > kid.life[1]:
            kid.life[1] = ts
            self.touch(child)

    def resumed(self, child: str, ts: float | None) -> None:
        """A subagent that delivered gets new work."""

        kid = self.agents.get(child)
        if kid is None or kid.life is None or ts is None:
            return
        if kid.life[1] is not None and ts >= kid.life[1]:
            kid.life[1] = None
            self.touch(child)

    def finish(self, ts: float | None) -> None:
        if self.end != ts:
            self.end = ts
            self.dirty.update(self.agents)

    # ------------------------------------------------------------------ output
    def segments(self, agent: str) -> list[list[Any]]:
        spans = self.agents.get(agent)
        if spans is None:
            return []
        if spans.role in WORKERS:
            out = self._worker(agent, spans)
        elif spans.role == "runtime":
            out = self._watcher(spans, "watch", "watching the coder")
        elif spans.role == "triage":
            out = self._watcher(spans, "standby", "waiting for a trigger")
        else:
            out = self._reviewer(spans)
        return _merge(out)

    # --- the coder, the revision coder and subagents
    def _worker(self, agent: str, spans: Spans) -> list[list[Any]]:
        end = self.end
        out: list[list[Any]] = []
        self._long_index = self._long_commands(spans)
        self._long_starts = [entry[0] for entry in self._long_index]
        self._long_span = max(((entry[1] if entry[1] is not None else float("inf")) - entry[0] for entry in self._long_index), default=0.0)
        if self._long_span == float("inf"):
            self._long_span = max(0.0, (self.end or 1e12) - min(self._long_starts, default=0.0))
        self._reviews = self._review_spans()
        self._exact_waits = bool(spans.waits) or any(other.waits for other in self.agents.values() if other.role in WORKERS)
        turns = [list(turn) for turn in spans.turns]
        if spans.role == "subagent":
            life = spans.life or [spans.first, None]
            if life[0] is None:
                return []
            if not turns:
                turns = [[life[0], life[1]]]
            stop = life[1] if life[1] is not None else end
        else:
            if not turns:
                if not spans.marks:
                    return []
                turns = [[spans.marks[0], spans.marks[-1] if end is not None else None]]
            stop = end
        if stop is not None:
            turns = [[a, min(b, stop) if b is not None else stop] for a, b in turns if a < stop - EPS]
            if not turns:
                return []
        start = spans.first if spans.role == "subagent" else (self.start if self.start is not None else turns[0][0])
        if spans.role in {"coder", "revision"} and start is not None and start < turns[0][0] - EPS:
            out.append([start, turns[0][0], "idle", None])  # from the task to its first turn
        for index, (a, b) in enumerate(turns):
            out.extend(self._inside_turn(agent, spans, a, b))
            nxt = turns[index + 1][0] if index + 1 < len(turns) else stop
            if b is None:
                continue
            if nxt is None or nxt > b + EPS:
                out.extend(self._between_turns(agent, spans, b, nxt))
        return out

    def _review_spans(self) -> tuple[list[float], list[tuple[float, float | None, str]], float]:
        """Every supervision check of the run, in time order, for the coder's waits between turns."""

        entries = sorted(((t0, t1, other.role) for other in self.agents.values() if other.role in REVIEW_WORDS
                          for t0, t1, _outcome, _key in other.checks), key=lambda entry: entry[0])
        longest = 0.0
        for t0, t1, _role in entries:
            longest = max(longest, ((t1 if t1 is not None else (self.end or t0)) - t0))
        return [entry[0] for entry in entries], entries, longest

    def _children_alive(self, spans: Spans) -> list[tuple[float, float | None]]:
        alive = []
        for child in spans.children:
            kid = self.agents.get(child)
            if kid is not None and kid.life is not None and kid.life[0] is not None:
                alive.append((kid.life[0], kid.life[1] if kid.life[1] is not None else self.end))
        return alive

    def _long_commands(self, spans: Spans) -> list[tuple[float, float | None, int]]:
        """Its commands long enough to wait for (or still running), and its batches."""

        out = [(t0, t1, 1) for t0, t1, batch in spans.commands.values()
               if batch is None and (t1 is None or t1 - t0 >= LONG_COMMAND)]
        out.extend((t0, t1, count) for t0, t1, count in spans.batches.values())
        out.sort(key=lambda entry: entry[0])
        return out

    def _inside_turn(self, agent: str, spans: Spans, a: float, b: float | None) -> list[list[Any]]:
        """Work, broken by waits: for its own long commands, for its subagents, and compactions.

        One sweep over the turn: every span adds to a count where it starts and takes it away
        where it ends, so a turn with thousands of commands stays linear.
        """

        children = self._children_alive(spans)
        events: list[tuple[float, str, int]] = []

        def add(lo: float | None, hi: float | None, kind: str, weight: int = 1) -> None:
            clipped = _clip([lo, hi], a, b) if lo is not None else None
            if clipped is None:
                return
            events.append((clipped[0], kind, weight))
            if clipped[1] is not None:
                events.append((clipped[1], kind, -weight))

        first = bisect.bisect_left(self._long_starts, a - self._long_span - EPS)
        for t0, t1, count in self._long_index[first:]:
            if b is not None and t0 >= b:
                break
            add(t0, t1, "command", count)
        for t0, t1 in spans.compactions.values():
            add(t0, t1, "nnfc")
        for t0, t1 in spans.distills.values():
            add(t0, t1, "distill")
        if self._exact_waits:
            for t0, t1 in spans.waits:
                add(t0, t1, "wait")
        else:
            for lo, hi in self._inferred_waits(spans, children, a, b):
                add(lo, hi, "wait")
        for c0, c1 in children:
            add(min(max(c0, a), b) if b is not None else max(c0, a), c1, "child")
        events.sort(key=lambda event: event[0])
        points = sorted({a} | ({b} if b is not None else set()) | {time for time, _kind, _weight in events})
        active = {"command": 0, "nnfc": 0, "wait": 0, "child": 0, "distill": 0}
        out: list[list[Any]] = []
        cursor = 0
        for index, lo in enumerate(points):
            while cursor < len(events) and events[cursor][0] <= lo + EPS:
                active[events[cursor][1]] += events[cursor][2]
                cursor += 1
            hi = points[index + 1] if index + 1 < len(points) else None
            if hi is None and b is not None:
                break
            if hi is not None and hi <= lo + EPS:
                continue
            if active["nnfc"] > 0:
                out.append([lo, hi, "nnfc", "compressing its context"])
            elif active["command"] > 0:
                total = active["command"]
                out.append([lo, hi, "wait", "waiting for its command" if total == 1 else f"waiting for {total} commands"])
            elif active["distill"] > 0:
                out.append([lo, hi, "wait", "waiting for the log distiller"])
            elif active["wait"] > 0:
                running = active["child"]
                out.append([lo, hi, "wait", f"waiting for {plural(running, 'subagent')}" if running else "waiting for its subagents"])
            else:
                out.append([lo, hi, "work", None])
        return out

    def _inferred_waits(self, spans: Spans, children: list[tuple[float, float | None]], a: float,
                        b: float | None) -> list[tuple[float, float | None]]:
        """Older runs: no wait marks. Waiting = subagents run and the agent's next step comes only after one reports."""

        if not children:
            return []
        ends = {c1 for _c0, c1 in children if c1 is not None and c1 > a + EPS and (b is None or c1 <= b + EPS)}
        lo_index = bisect.bisect_left(spans.marks, a - EPS)
        hi_index = len(spans.marks) if b is None else bisect.bisect_right(spans.marks, b + EPS)
        marks = spans.marks[lo_index:hi_index]
        starts = [c0 for c0, _ in children if c0 > a and (b is None or c0 < b)]
        points = sorted(set([a] + marks + list(ends) + starts + ([b] if b is not None else [])))
        events = sorted([(c0, 1) for c0, _c1 in children] + [(c1, -1) for _c0, c1 in children if c1 is not None])
        own = set(marks)
        out: list[tuple[float, float | None]] = []
        alive = cursor = 0
        for index, lo in enumerate(points):
            # Alive at lo: started at or before it, not ended at or before it.
            while cursor < len(events) and events[cursor][0] <= lo + EPS:
                alive += events[cursor][1]
                cursor += 1
            hi = points[index + 1] if index + 1 < len(points) else None
            if hi is None and b is not None:
                break
            if alive <= 0:
                continue
            if hi is None or (hi in ends and hi not in own):
                out.append((lo, hi))
        return out

    def _between_turns(self, agent: str, spans: Spans, a: float, b: float | None) -> list[list[Any]]:
        """Between two turns (or after the last one): waiting for a check or for subagents, else idle."""

        if spans.role == "subagent":
            return [[a, b, "idle", None]]
        reviews = []
        starts, entries, longest = self._reviews
        first = bisect.bisect_left(starts, a - longest - EPS)
        for t0, t1, role in entries[first:]:
            if b is not None and t0 >= b:
                break
            clipped = _clip([t0, t1], a, b)
            if clipped:
                reviews.append((clipped, role))
        children = [clip for clip in (_clip([c0, c1], a, b) for c0, c1 in self._children_alive(spans)) if clip]
        points = {a} | ({b} if b is not None else set())
        for (lo, hi), _role in reviews:
            points.add(lo)
            if hi is not None:
                points.add(hi)
        for lo, hi in children:
            points.add(lo)
            if hi is not None:
                points.add(hi)
        ordered = sorted(points)
        pieces: list[list[Any]] = []
        for index, lo in enumerate(ordered):
            hi = ordered[index + 1] if index + 1 < len(ordered) else None
            if hi is None and b is not None:
                break
            if hi is not None and hi <= lo + EPS:
                continue
            roles = [role for span, role in reviews if _covers(span, lo, hi)]
            running = [span for span in children if _covers(span, lo, hi)]
            if roles:
                pieces.append([lo, hi, "wait", roles])
            elif running:
                pieces.append([lo, hi, "wait", f"waiting for {plural(len(running), 'subagent')}"])
            else:
                pieces.append([lo, hi, "idle", None])
        # Bello's own moments between a turn and a check (or two checks) are part of the wait.
        for index, piece in enumerate(pieces):
            if piece[2] != "idle" or piece[1] is None or piece[1] - piece[0] >= SHORT_GAP:
                continue
            after = pieces[index + 1] if index + 1 < len(pieces) else None
            before = pieces[index - 1] if index > 0 else None
            near = after if after is not None and after[2] == "wait" else before if before is not None and before[2] == "wait" else None
            if near is not None:
                piece[2], piece[3] = "wait", list(near[3]) if isinstance(near[3], list) else near[3]
        # One wait for the reviewers reads as one line: "waiting for the review and the adversary".
        out: list[list[Any]] = []
        for piece in pieces:
            if out and isinstance(piece[3], list) and out[-1][2] == "wait" and isinstance(out[-1][3], list) \
                    and out[-1][1] is not None and abs(out[-1][1] - piece[0]) <= EPS:
                out[-1][1] = piece[1]
                out[-1][3] = out[-1][3] + [role for role in piece[3] if role not in out[-1][3]]
            else:
                out.append(piece)
        for piece in out:
            if isinstance(piece[3], list):
                piece[3] = _review_caption(piece[3])
        return out

    # --- supervision agents
    def _watcher(self, spans: Spans, idle: str, caption: str) -> list[list[Any]]:
        start = self.start if self.start is not None else spans.first
        if start is None:
            return []
        out: list[list[Any]] = []
        cursor = start
        for t0, t1, _outcome, _key in spans.checks:
            if idle == "standby":
                continue  # triage's checks are ticks; its line stays on standby
            if t0 > cursor + EPS:
                out.append([cursor, t0, idle, caption])
            out.append([t0, t1, "work", None])
            if t1 is None:
                return out
            cursor = max(cursor, t1)
        if self.end is None or self.end > cursor + EPS:
            out.append([cursor, self.end, idle, caption])
        return out

    def _reviewer(self, spans: Spans) -> list[list[Any]]:
        start = self.start if self.start is not None else spans.first
        if start is None:
            return []
        role = spans.role
        first = {"completion": "sleeping until the coder says ready", "adversary": "sleeping until the review accepts",
                 "checker": "waits for the adversary's report"}.get(role, "sleeping")
        out: list[list[Any]] = []
        cursor = start
        caption, kind = first, "sleep"
        for index, (t0, t1, outcome, _key) in enumerate(spans.checks):
            if t0 > cursor + EPS:
                out.append([cursor, t0, kind, caption])
            out.extend(_work_with_compactions(spans, t0, t1))
            if t1 is None:
                return out
            cursor = max(cursor, t1)
            if index + 1 < len(spans.checks):
                # It ran again later: in between it slept until its next turn.
                kind, caption = "sleep", {"completion": "sleeping until the coder says ready again",
                                          "adversary": "sleeping until the review accepts again",
                                          "checker": "waits for the adversary's next report"}.get(role, "sleeping")
            else:
                kind, caption = _after_check(role, outcome)
        if self.end is None or self.end > cursor + EPS:
            out.append([cursor, self.end, kind, caption])
        return out


def _work_with_compactions(spans: Spans, t0: float, t1: float | None) -> list[list[Any]]:
    """A supervision agent's working time from t0 to t1, with the compactions that ran in it."""

    out: list[list[Any]] = []
    cursor = t0
    for c0, c1 in sorted(spans.compactions.values(), key=lambda span: span[0]):
        if (t1 is not None and c0 >= t1) or (c1 is not None and c1 <= cursor):
            continue
        c0 = max(c0, cursor)
        end = c1 if t1 is None else (t1 if c1 is None else min(c1, t1))
        if c0 > cursor + EPS:
            out.append([cursor, c0, "work", None])
        out.append([c0, end, "nnfc", "compressing its context"])
        if end is None:
            return out
        cursor = max(cursor, end)
    if t1 is None or t1 > cursor + EPS:
        out.append([cursor, t1, "work", None])
    return out


def _after_check(role: str, outcome: str | None) -> tuple[str, str | None]:
    if role == "completion":
        if outcome == "accept":
            return "idle", "done: accepted"
        if outcome == "return":
            return "sleep", "sleeping until the coder says ready again"
        if outcome == "restart":
            return "sleep", "sleeping until the coder says ready"
        return "sleep", "sleeping until the coder says ready again"
    if role == "adversary":
        return "idle", "done: report written"
    if role == "checker":
        return "idle", "done"
    return "idle", None


def _review_caption(roles: list[str]) -> str:
    names = [REVIEW_WORDS[role] for role in roles if role in REVIEW_WORDS]
    if not names:
        return "waiting"
    if len(names) == 1:
        return "waiting for " + names[0]
    if set(roles) <= {"completion", "adversary", "checker"} and "completion" in roles and "adversary" in roles:
        return "waiting for the review and the adversary"
    if set(roles) <= {"adversary", "checker"}:
        return "waiting for the adversary"
    return "waiting for the reviewers"


def _merge(segments: list[list[Any]]) -> list[list[Any]]:
    out: list[list[Any]] = []
    for segment in segments:
        a, b = segment[0], segment[1]
        if b is not None and b <= a + EPS:
            continue
        if out and out[-1][2] == segment[2] and out[-1][3] == segment[3] and out[-1][1] is not None \
                and abs(out[-1][1] - a) <= EPS:
            out[-1][1] = b
            continue
        out.append([round(a, 3), round(b, 3) if b is not None else None, segment[2], segment[3]])
    # A sliver (two records a few milliseconds apart) belongs to the segment before it.
    kept: list[list[Any]] = []
    for segment in out:
        if kept and segment[1] is not None and segment[1] - segment[0] < SLIVER and kept[-1][1] == segment[0]:
            kept[-1][1] = segment[1]
            continue
        if kept and kept[-1][2] == segment[2] and kept[-1][3] == segment[3] and kept[-1][1] == segment[0]:
            kept[-1][1] = segment[1]
            continue
        kept.append(segment)
    return kept
