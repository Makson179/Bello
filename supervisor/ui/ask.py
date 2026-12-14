"""Ask the mascot: a question about the run, answered by a model from Bello's record.

The map server keeps one ``Asker`` beside its engine. A click on the mascot opens an input line; the question goes
to ``POST /api/ask`` and is answered in a thread of its own, one question at a time. The model gets Bello's direct
facts (each agent's state, its last action, whether Bello waits for the model, whether Bello's process is alive,
the supervisor's step-ins) and a digest of the run as of now: in a replay, as of the replay's moment, since the
engine's map holds only what happened up to then. The map never calls a model itself: the answer comes from
``python -m supervisor.asker``, a process of its own that may read the project's files, read only. Answers are kept
in ``.supervisor/ask.jsonl`` (a reload goes on with a question still being answered); they never leave this
machine.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

ASK_FILE = "ask.jsonl"
ASK_TIMEOUT = 120.0          # s: the model's limit (supervisor/asker.py); the process gets 30 s more to start and stop
MAX_QUESTION = 500           # characters of a question
MAX_KEPT = 40                # questions kept and shown
TASK_CHARS = 3000            # of the task in the digest
RECENT_ACTIONS = 25          # last actions of each agent in the digest
VERDICT_KINDS = frozenset({"review", "attack", "check"})  # shown on the map at their end, as a verdict
REASON_KINDS = frozenset({"review", "attack", "check", "alert", "finish", "end", "restart", "triage"})

# ---- Bello's direct facts ----------------------------------------------------------------------------------------
def _clock(seconds: float | None) -> str:
    """Time since the start as the page writes it (fmt.clock): rounded seconds, mm:ss or h:mm:ss."""

    if seconds is None:
        return "?"
    seconds = max(0, int(seconds + 0.5))
    hours, rest = divmod(seconds, 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60:02d}:{rest % 60:02d}"


def _now(engine: Any) -> float:
    replay = getattr(engine, "replay", None)
    return replay.current_ts() if replay is not None else time.time()


def facts(engine: Any, *, alive: Callable[[Any], bool | None] | None = None) -> dict[str, Any]:
    """What Bello knows directly, as of now (a replay: as of its moment, from the recording)."""

    from supervisor.ui.engine import pid_alive

    alive = alive or pid_alive
    replay = getattr(engine, "replay", None) is not None
    with engine.cond:
        b = engine.builder
        now = _now(engine)
        start = b.run.get("started")
        status = str(b.run.get("status") or "")
        ended = bool(b.end_node) or status in {"complete", "escalated", "stopped", "failed", "provider_failure", "stuck"}
        # Live: the OS says whether Bello's process is alive. A recording has no process: there it is alive while the
        # record goes on after the replay's moment, as it did when this moment was live.
        if ended:
            controller = None
        elif replay:
            controller = True if engine.replay.end_ts > now + 1 else None
        else:
            controller = alive(b.run.get("pid"))
        by_agent: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for node_id, node in b.nodes.items():
            if node.get("h") in {"ph", "gap"} or not node.get("a"):
                continue
            by_agent.setdefault(node["a"], []).append((node_id, node))
        agents = []
        for agent in b.agents.values():
            if agent.hidden:
                continue
            steps = by_agent.get(agent.id, [])
            running = next(((i, n) for i, n in reversed(steps) if n.get("st") == "run"), None)
            done = [(i, n) for i, n in steps if n.get("st") != "run"]
            last = done[-1] if done else None
            last_end = (last[1].get("t1") or last[1].get("t0")) if last else None
            # at work: not closed, and not one of Bello's roles that is idle or has done its part (a review, the adversary)
            working = not agent.closed and not ended and agent.state not in {"idle", "done", "closed"}
            waiting = bool(working and agent.turn_active and running is None)
            agents.append({
                "id": agent.id, "name": (b.narr_agents.get(agent.id) or {}).get("n") or agent.name, "role": agent.role, "state": agent.state, "doing": agent.doing,
                "closed": agent.closed, "working": working,
                # Bello's agents run inside its own process: alive or not, for every agent still at work (live runs only)
                "process_alive": controller if working else None,
                "last_action": {"step": last[0], "title": last[1].get("t"), "ended": _clock(last_end - start) if last_end and start else None,
                                "minutes_ago": round((now - last_end) / 60, 1) if last_end else None} if last else None,
                "running": {"step": running[0], "title": running[1].get("t"),
                            "since": _clock(running[1].get("t0") - start) if running[1].get("t0") and start else None} if running else None,
                "waiting_for_model": waiting,
                "waiting_minutes": round((now - last_end) / 60, 1) if waiting and last_end else None,
            })
        step_ins = [(i, n) for i, n in b.nodes.items() if n.get("k") == "alert" and "steps in" in str(n.get("t") or "").lower()]
    last_step_in = None
    if step_ins:
        node_id, node = step_ins[-1]
        detail = engine.node_details(node_id) or {}
        message = next((blk.get("message") for blk in detail.get("blocks") or [] if blk.get("type") == "decision" and blk.get("message")), None)
        last_step_in = {"step": node_id, "at": _clock(node.get("t0") - start) if node.get("t0") and start else None,
                        "message": str(message)[:600] if message else None}
    return {
        "now": _clock(now - start) if start else None, "replay": replay, "run_status": status or ("ended" if ended else "running"),
        "ended": ended, "bello_process_alive": controller,
        "facts_source": "the recording, as of the replay's moment" if replay else "Bello's own state and the operating system",
        "agents": agents, "supervisor_step_ins": {"count": len(step_ins), "last": last_step_in},
    }


# ---- the run digest ----------------------------------------------------------------------------------------------
def digest(engine: Any) -> dict[str, Any]:
    """The run as of now, for the model's prompt: the task, every key step (with the describer's words, and the
    recorded reason of a review, the adversary, the checker, the supervisor, the end), the last actions of each
    agent. In a replay the engine's map holds only what happened up to the replay's moment, so the digest stops there."""

    with engine.cond:
        b = engine.builder
        start = b.run.get("started") or 0
        names = {a.id: (b.narr_agents.get(a.id) or {}).get("n") or a.name for a in b.agents.values()}
        rows = [(node_id, dict(node)) for node_id, node in b.nodes.items() if node.get("h") not in {"ph", "gap"}]
        described = {node_id: b.narr_steps.get(b.row_key.get(node_id, "")) for node_id, _ in rows}
        task = (b.task_text or "").strip()
    steps = []
    for node_id, node in rows:
        if not node.get("key"):
            continue
        step = {"id": node_id, "at": _clock((node.get("t0") or start) - start), "who": names.get(node.get("a") or "", node.get("a") or "Bello"),
                "kind": node.get("k"), "title": node.get("t") or ""}
        if node.get("k") in VERDICT_KINDS and node.get("t1") and node.get("t0") and node["t1"] - node["t0"] >= 1:
            step.update(at=_clock(node["t1"] - start), began=_clock(node["t0"] - start))
        narr = described.get(node_id)
        if isinstance(narr, dict) and narr.get("t"):
            told = narr.get("p", {}).get("summary") if isinstance(narr.get("p"), dict) else None
            step.update(described=narr.get("t"), summary=told or narr.get("s") or "")
        if node.get("k") in REASON_KINDS:
            step["detail"] = engine.node_details(node_id) or {}
        steps.append(step)
    by_agent: dict[str, list[dict[str, Any]]] = {}
    for node_id, node in rows:
        if not node.get("key") and node.get("a"):
            by_agent.setdefault(node["a"], []).append({"id": node_id, "at": _clock((node.get("t0") or start) - start),
                                                       "title": node.get("t") or "", "st": node.get("st")})
    recent = [{"who": names.get(agent_id, agent_id), "steps": items[-RECENT_ACTIONS:]} for agent_id, items in by_agent.items()]
    return {"project": str(engine.files.project_root), "task": task[:TASK_CHARS], "steps": steps, "recent": recent,
            "recent_limit": RECENT_ACTIONS}


def files_known(engine: Any) -> bool:
    """Whether the model may read the files: not in a replay stopped before its end (they hold the run's future)."""

    replay = getattr(engine, "replay", None)
    return replay is None or replay.current_ts() >= replay.end_ts - 1


def digest_ids(data: dict[str, Any]) -> set[str]:
    return {step["id"] for step in data.get("steps") or []} | {s["id"] for a in data.get("recent") or [] for s in a.get("steps") or []}


# ---- where the question is about (no model: the mascot walks there at once) --------------------------------------
# Words at their start only ("now" is not "know", "end" is not "spend"). A question in another language finds none of
# them: the mascot goes to the last key step, and the answer's own step comes with the answer.
_WHERE = (
    (re.compile(r"\b(?:stuck|doing|now\b|think|wait|hang|idle|silen)", re.I), "working"),
    (re.compile(r"\b(?:review|accept|sent back|reject)", re.I), "review"),
    (re.compile(r"\b(?:adversar|finding|checker|defect|attack)", re.I), "check"),
    (re.compile(r"\b(?:tests?\b|testing)", re.I), "test"),
    (re.compile(r"\b(?:helper|subagent|sub-agent|parallel)", re.I), "spawn"),
    (re.compile(r"\b(?:end\b|ended|finish|result|done\b)", re.I), "end"),
)


def where(engine: Any, question: str) -> str:
    """The step the question is about, by its words: the mascot goes there while the model works."""

    with engine.cond:
        b = engine.builder
        keyed = [(node_id, node) for node_id, node in b.nodes.items() if node.get("key") and node.get("h") not in {"ph", "gap"}]
        if not keyed:
            return ""
        last_of = lambda pred: next((node_id for node_id, node in reversed(keyed) if pred(node)), "")  # noqa: E731
        for pattern, kind in _WHERE:
            if not pattern.search(question or ""):
                continue
            if kind == "working":
                working = [a for a in b.agents.values() if not a.closed and not a.hidden]
                agent = next((a for a in working if a.role == "coder"), working[0] if working else None)
                found = last_of(lambda n, a=agent: a is not None and n.get("a") == a.id)
            elif kind == "test":
                found = last_of(lambda n: re.search(r"unittest|pytest|npm test|\btests?\b", str(n.get("t") or ""), re.I) is not None)
            elif kind == "check":
                found = last_of(lambda n: n.get("k") == "check") or last_of(lambda n: n.get("k") == "attack")
            else:
                found = last_of(lambda n, k=kind: n.get("k") == k)
            if found:
                return found
        return keyed[-1][0]


# ---- the model, in a process of its own ---------------------------------------------------------------------------
_WINDOWS = os.name == "nt"
# Win32 process creation flags, as Bello's app server names them (a plain number where Python exports none)
_CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def _child_command() -> tuple[list[str], str]:
    """``python -m supervisor.asker`` with the very ``supervisor`` package this server runs from."""

    import supervisor

    return [sys.executable, "-m", "supervisor.asker"], str(Path(supervisor.__file__).resolve().parents[1])


def run_child(job: dict[str, Any], *, command: list[str] | None = None, cwd: str | None = None,
              timeout: float = ASK_TIMEOUT + 30, procs: list[Any] | None = None) -> dict[str, Any]:
    """Run the answering process for one job: its one JSON line, or a failure with a plain reason. Never raises."""

    if command is None:
        command, cwd = _child_command()
    started = time.monotonic()
    # A process of its own: on POSIX a session, whose group _end_group kills; on Windows a process group, as Bello's app
    # server and watchdog start theirs. The job and the answer cross the pipes as UTF-8 on every system (on Windows a
    # pipe would otherwise use the ANSI code page, which has no Cyrillic letters).
    own = {"creationflags": _CREATE_NEW_PROCESS_GROUP} if _WINDOWS else {"start_new_session": True}
    try:
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                cwd=cwd, text=True, encoding="utf-8", **own)
    except OSError as exc:
        return {"ok": False, "error": f"the answering process did not start ({exc.strerror or type(exc).__name__})"}
    if procs is not None:
        procs.append(proc)
    try:
        out, _ = proc.communicate(json.dumps(job, ensure_ascii=False), timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop(proc)
        return {"ok": False, "error": "the model did not reply within 2 minutes", "ms": int((time.monotonic() - started) * 1000)}
    finally:
        _end_group(proc)  # what it started and left running (a Claude Code process, say) ends with it
        if procs is not None and proc in procs:
            procs.remove(proc)
    for line in reversed((out or "").splitlines()):
        try:
            reply = json.loads(line)
        except ValueError:
            continue
        if isinstance(reply, dict) and isinstance(reply.get("ok"), bool):
            return reply
    return {"ok": False, "error": f"the answering process gave no answer (exit {proc.returncode})",
            "ms": int((time.monotonic() - started) * 1000)}


def _stop(proc: Any) -> None:
    """The answering process and everything it started (Claude Code): asked to stop, then killed."""

    if _WINDOWS:
        _stop_tree_on_windows(proc)
        return
    for sig, wait in ((signal.SIGTERM, 5.0), (signal.SIGKILL, 5.0)):
        try:
            os.killpg(proc.pid, sig)
        except (OSError, ProcessLookupError):
            break
        try:
            proc.wait(timeout=wait)
            break
        except subprocess.TimeoutExpired:
            continue
    _end_group(proc)  # the process may end on SIGTERM before all of its group does


def _stop_tree_on_windows(proc: Any) -> None:
    """Windows: the answering process and its tree killed the way Bello kills a tree there, by the system's own
    taskkill at its full path (never one found through PATH or the working directory), and the process itself when
    that fails. What it started and left without it is ended by the Job Object it holds (supervisor/asker.py)."""

    from supervisor.executables import (
        ExecutableResolutionError,
        windows_system_executable,
    )

    try:
        taskkill = windows_system_executable("taskkill.exe")
        subprocess.run([taskkill, "/PID", str(proc.pid), "/T", "/F"], check=False, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, creationflags=_CREATE_NO_WINDOW)
    except (ExecutableResolutionError, OSError, ValueError, subprocess.TimeoutExpired):
        pass
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        pass


def _end_group(proc: Any) -> None:
    """Whatever still runs in an answering process's group, killed at once, when the process has ended or is given up.
    The group is the process's own (start_new_session), so nothing else is in it; a group that is already gone is no
    error. Nothing is done on Windows: once the process has ended, a tree kill by its pid finds nothing, and what it
    left running is ended by the kill-on-close Job Object it puts itself in (supervisor/asker.py), when it could."""

    if _WINDOWS:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:  # ProcessLookupError: nothing was left
        pass


# ---- the questions ------------------------------------------------------------------------------------------------
_LANGUAGE_TAG = re.compile(r"[A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8})*")


def browser_language(accept_language: Any) -> str | None:
    """The reader's preferred language, from the Accept-Language header of the request that asks the question: its
    first language, kept only when it is a plain language tag (letters, digits and hyphens, at most 35 characters).
    None for anything else ("*", an empty or missing header, junk), so nothing else of the header reaches a prompt."""

    if not isinstance(accept_language, str):
        return None
    first = accept_language.split(",", 1)[0].split(";", 1)[0].strip()
    return first if len(first) <= 35 and _LANGUAGE_TAG.fullmatch(first) else None


class Asker:
    """The questions of this map: asked one at a time, answered in a thread of their own, kept in ask.jsonl."""

    def __init__(self, engine: Any, *, runner: Callable[[dict[str, Any]], dict[str, Any]] | None = None):
        self.engine = engine
        self.procs: list[Any] = []
        self.runner = runner or (lambda job: run_child(job, procs=self.procs))
        self.lock = threading.Lock()
        self.asks: list[dict[str, Any]] = []
        self.busy = False
        self._load()

    def close(self) -> None:
        """Stop an answer still being prepared (the map is closing)."""

        for proc in list(self.procs):
            _stop(proc)

    @property
    def path(self) -> Path:
        return self.engine.files.state_dir / ASK_FILE

    def _load(self) -> None:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        for line in lines[-MAX_KEPT:]:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("id") and entry.get("state") in {"answered", "failed"}:
                self.asks.append(entry)

    def _save(self, entry: dict[str, Any]) -> None:
        try:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"v": 1, **entry}, ensure_ascii=False) + "\n")
        except OSError:
            pass  # a read-only folder: the answer stays in memory for this map

    def list(self) -> dict[str, Any]:
        with self.lock:
            return {"enabled": True, "busy": self.busy, "asks": [dict(entry) for entry in self.asks[-MAX_KEPT:]]}

    def ask(self, question: Any, *, follow_up_of: Any = None, accept_language: Any = None) -> dict[str, Any]:
        text = re.sub(r"\s+", " ", str(question or "")).strip()[:MAX_QUESTION]
        if not text:
            raise ValueError("an empty question")
        with self.lock:
            if self.busy:
                raise RuntimeError("Bello is still answering the last question")
            previous = next((e for e in self.asks if e.get("id") == follow_up_of), None) if follow_up_of else None
            f_now = _clock(_now(self.engine) - (self.engine.builder.run.get("started") or _now(self.engine)))
            entry = {"id": secrets.token_hex(6), "question": text, "asked_at": f_now, "state": "reading",
                     "where": where(self.engine, text), "follow_up_of": previous.get("id") if previous else None,
                     "started": time.time()}
            self.asks.append(entry)
            self.asks[:] = self.asks[-MAX_KEPT:]
            self.busy = True
            asked = dict(entry)  # the question as asked: the thread below may answer it before this returns
        # the reader's browser language goes with this question to the model, and is kept nowhere else
        threading.Thread(target=self._answer, args=(entry, browser_language(accept_language)), name="bello-ask",
                         daemon=True).start()
        return asked

    def _history(self, entry: dict[str, Any]) -> list[dict[str, Any]]:
        chain, current = [], entry
        while current and current.get("follow_up_of") and len(chain) < 3:
            current = next((e for e in self.asks if e.get("id") == current.get("follow_up_of")), None)
            if current and current.get("state") == "answered":
                chain.insert(0, current)
        return chain

    def _answer(self, entry: dict[str, Any], browser: str | None = None) -> None:
        job: dict[str, Any] = {}
        try:
            job = {"question": entry["question"], **digest(self.engine), "facts": facts(self.engine), "files": files_known(self.engine),
                   "history": [{"question": e["question"], "answer": e.get("answer", "")} for e in self._history(entry)]}
            if browser:
                job["browser_language"] = browser
            # the model the run's runtime supervisor really ran on: a model given to the run by a flag is in no saved
            # config, and the answer's model follows the run (as the describer beside a live run does)
            runtime = self.engine.runtime_model() if hasattr(self.engine, "runtime_model") else None
            if runtime:
                job["runtime_model"] = runtime
            reply = self.runner(job)
        except Exception as exc:  # noqa: BLE001 - every failure is a failed answer with a plain reason
            reply = {"ok": False, "error": f"no answer ({type(exc).__name__})"}
        ids = digest_ids(job)
        if reply.get("ok") and isinstance(reply.get("answer"), str) and reply["answer"].strip():
            refs = [r for r in reply.get("refs") or [] if r in ids][:5]
            # the question's language as the model read it: kept with the answer, not shown
            update = {"state": "answered", "language": str(reply.get("language") or "")[:60], "answer": reply["answer"][:3000],
                      "refs": refs,
                      "facts": [str(f)[:60] for f in reply.get("facts") or []][:3],
                      "where": reply.get("where") if reply.get("where") in ids else entry["where"],
                      "usage": reply.get("usage") or {}, "ms": reply.get("ms"), "model": reply.get("model"),
                      "steps_read": len(ids)}
        else:
            update = {"state": "failed", "error": str(reply.get("error") or "no answer")[:200],
                      "ms": int((time.time() - entry["started"]) * 1000)}
        with self.lock:
            entry.update(update)
            entry["answered_at"] = time.time()
            try:
                self._save(entry)  # in the file before list() shows the answer and before the next question is taken
            finally:
                self.busy = False
