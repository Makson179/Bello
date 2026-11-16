"""Run-map descriptions: the record format of ``.supervisor/narration.jsonl`` and its limits.

The describer (``supervisor/describer.py``, outside this package) writes one record per
model call: short titles and summaries for the map's key steps, names for subagents, a
short task title, and who wrote them (model, effort, prompt version), with the call's
token usage and duration. The run map reads the file like its other sources and shows the
texts as plain text. This module only checks and cleans; it never calls a model.

Records are versioned (``v``) and keyed to things that do not change when the map
builder's rules change: ``task``, ``item:<thread>:<item>``, ``spawned:<thread>`` and so on
(see ``MapBuilder._step_key``). Anything malformed or too long is dropped, never trimmed
into something the model did not say.
"""
from __future__ import annotations

import re
from typing import Any

NARRATION_FILE = "narration.jsonl"
FORMAT_VERSION = 1

# What the page shows, and the limits the model is held to.
TITLE_WORDS, TITLE_CHARS = 8, 80
SUMMARY_SENTENCES, SUMMARY_CHARS = 3, 420
NAME_WORDS, NAME_CHARS = 4, 40
TASK_WORDS, TASK_CHARS = 6, 60

MAX_STEPS_PER_RECORD = 24
MAX_AGENTS_PER_RECORD = 24
LINE_LIMIT = 64 * 1024

_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@#/+=-]{0,399}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f  ​-‏‪-‮⁦-⁩]")
_SPACES = re.compile(r"\s+")
# Markdown emphasis and code marks are dropped from titles and names; angle brackets mean
# the model echoed markup, so such a title is dropped (the page shows text only either way).
_EMPHASIS = re.compile(r"[`*]+")
_ANGLE = re.compile(r"[<>]")
_SENTENCE_END = re.compile(r"[.!?…]+(?=\s|$)")
_WORD = re.compile(r"\S+")
# A subagent's name also goes into Bello's own sentences, which the page renders as Markdown:
# letters, digits, spaces and a few plain marks only.
_NAME = re.compile(r"[\w][\w .'/+&,-]*")
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:/+()\[\]-]{0,119}")
_HASH = re.compile(r"[0-9a-f]{8,64}")


def valid_key(value: Any) -> str | None:
    return value if isinstance(value, str) and _KEY.fullmatch(value) else None


def _plain(value: Any, limit: int, *, marks: bool = False) -> str | None:
    """One line of plain text: no control characters, single spaces, at most ``limit`` characters."""

    if not isinstance(value, str):
        return None
    text = _CONTROL.sub(" ", value)
    if marks:
        text = _EMPHASIS.sub("", text)
    text = _SPACES.sub(" ", text).strip()
    # A title wrapped in quotes or ending with a full stop reads like a sentence, not a title.
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    if not text or len(text) > limit:
        return None
    return text


def words(text: str) -> int:
    return len(_WORD.findall(text))


def sentences(text: str) -> int:
    """Sentences in a short summary. File names ("slug.py") and numbers ("1.5") do not end one."""

    count = len(_SENTENCE_END.findall(text))
    if text and not _SENTENCE_END.search(text[-1:] + " "):
        count += 1  # a last sentence without its full stop
    return count


def clean_title(value: Any) -> str | None:
    text = _plain(value, TITLE_CHARS, marks=True)
    if text is None or _ANGLE.search(text) or words(text) > TITLE_WORDS:
        return None
    return text.rstrip(".").rstrip() or None


def clean_summary(value: Any) -> str | None:
    text = _plain(value, SUMMARY_CHARS, marks=True)
    if text is None:
        return None
    return text if 1 <= sentences(text) <= SUMMARY_SENTENCES else None


def clean_name(value: Any) -> str | None:
    text = _plain(value, NAME_CHARS, marks=True)
    if text is None or _ANGLE.search(text) or words(text) > NAME_WORDS:
        return None
    text = text.rstrip(".").rstrip()
    # A name, not a sentence: and never one of Bello's own agent names.
    if not text or not _NAME.fullmatch(text) or text.lower().startswith(("subagent", "sub ")) or text.lower() in {
            "coder", "runtime", "completion", "adversary", "triage", "bello"}:
        return None
    return text


def clean_task_title(value: Any) -> str | None:
    text = _plain(value, TASK_CHARS, marks=True)
    if text is None or _ANGLE.search(text) or words(text) > TASK_WORDS:
        return None
    return text.rstrip(".").rstrip() or None


def _label(value: Any, limit: int = 120) -> str | None:
    if isinstance(value, str) and _LABEL.fullmatch(value) and len(value) <= limit:
        return value
    return None


def _count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value < 0 or value > 10**12:  # NaN or out of range
        return None
    return int(value)


def _usage(value: Any) -> dict[str, int]:
    if not isinstance(value, dict):
        return {}
    out: dict[str, int] = {}
    for key in ("input", "cached_input", "cache_write", "output", "reasoning", "input_total"):
        number = _count(value.get(key))
        if number is not None:
            out[key] = number
    return out


def by_of(record: dict[str, Any]) -> dict[str, Any] | None:
    by = record.get("by") if isinstance(record.get("by"), dict) else {}
    model = _label(by.get("model"))
    if model is None:
        return None
    return {"model": model, "effort": _label(by.get("effort"), 20), "prompt": _label(by.get("prompt"), 40)}


def parse_record(data: Any) -> dict[str, Any] | None:
    """A clean copy of one narration line, or None when it is not a valid record.

    ``kind`` is ``describe`` (texts) or ``status`` (the describer started, stopped or
    failed). Each text is checked again here, so a hand-edited or damaged file can never
    put markup, control characters or long texts on the page.
    """

    if not isinstance(data, dict) or data.get("v") != FORMAT_VERSION:
        return None
    kind = data.get("kind")
    run = data.get("run") if isinstance(data.get("run"), str) and len(data.get("run")) <= 200 else ""
    if kind == "status":
        state = data.get("state")
        if state not in {"on", "done", "failed", "off"}:
            return None
        reason = _plain(data.get("reason"), 200) if data.get("reason") is not None else None
        return {"kind": "status", "run": run, "state": state, "by": by_of(data), "reason": reason,
                "calls": _count(data.get("calls")), "steps": _count(data.get("steps"))}
    if kind != "describe":
        return None
    by = by_of(data)
    if by is None:
        return None
    steps = []
    for entry in (data.get("steps") or [])[:MAX_STEPS_PER_RECORD] if isinstance(data.get("steps"), list) else []:
        if not isinstance(entry, dict):
            continue
        key = valid_key(entry.get("key"))
        title = clean_title(entry.get("title"))
        summary = clean_summary(entry.get("summary"))
        if key is None or (title is None and summary is None):
            continue
        steps.append({"key": key, "title": title, "summary": summary})
    agents = []
    for entry in (data.get("agents") or [])[:MAX_AGENTS_PER_RECORD] if isinstance(data.get("agents"), list) else []:
        if not isinstance(entry, dict):
            continue
        key = valid_key(entry.get("key"))
        name = clean_name(entry.get("name"))
        if key is not None and name is not None:
            agents.append({"key": key, "name": name})
    task = data.get("task") if isinstance(data.get("task"), dict) else {}
    task_title = clean_task_title(task.get("title")) if task else None
    # Which task text the title describes (a hash): a new task in the same folder needs a new title.
    task_of = task.get("of") if task and isinstance(task.get("of"), str) and _HASH.fullmatch(task["of"]) else None
    if not steps and not agents and task_title is None:
        return None
    return {"kind": "describe", "run": run, "by": by, "steps": steps, "agents": agents, "task": task_title,
            "taskOf": task_of, "usage": _usage(data.get("usage")), "ms": _count(data.get("ms"))}
