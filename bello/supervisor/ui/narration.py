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
TITLE_WORDS, TITLE_CHARS = 10, 80
SUMMARY_SENTENCES, SUMMARY_CHARS = 4, 600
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


# describer-v2: plain texts for the step panel's Summary tab, and a plain label per command for its
# Details tab. Optional per step ("plain"); each part is checked on its own and a bad part is dropped,
# not the step.
PLAIN_SENTENCES, PLAIN_CHARS = 4, 600
LINE_CHARS = 200
FACTS, FACT_WORDS, FACT_CHARS = 3, 6, 48
STORY_ITEMS, STORY_CHARS = 5, 140
COMMAND_LABELS, COMMAND_WORDS, COMMAND_CHARS = 12, 6, 48


def _sentence(value: Any, limit: int, most: int) -> str | None:
    text = _plain(value, limit, marks=True)
    return text if text is not None and not _ANGLE.search(text) and 1 <= sentences(text) <= most else None


def _first_sentences(value: Any, limit: int, most: int) -> str | None:
    """A plain summary over its limits keeps its first whole sentences that fit (at least two) instead of being
    dropped: the describer's words on what happened stay, only the end is cut."""

    text = _sentence(value, limit, most)
    if text is not None:
        return text
    text = _plain(value, 4 * limit, marks=True)
    if text is None or _ANGLE.search(text):
        return None
    fit = [end for end in (m.end() for m in list(_SENTENCE_END.finditer(text))[:most]) if end <= limit]
    return text[:fit[-1]].strip() if len(fit) >= 2 else None


def _short(value: Any, limit: int, most_words: int) -> str | None:
    text = _plain(value, limit, marks=True)
    if text is None or _ANGLE.search(text) or words(text) > most_words:
        return None
    return text.rstrip(".").rstrip() or None


# ---- The fact check: a key fact that repeats or contradicts the title or an earlier fact is dropped.
# The page runs the same check on the facts it derives itself (steppanel.js checkFacts).
_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
                 "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}
_STOP = frozenset("a an the of at in on to and or by for with as is are was were be all every each it its its "
                  "their them this that than then so up out once again still only no not".split())
_TOKEN = re.compile(r"[a-z]+|\d+(?:[.,]\d+)?")


def _stem(word: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3 and not (suffix == "s" and word.endswith("ss")):
            return word[: -len(suffix)]
    return word


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(text.lower().replace(",", ""))


def _number(token: str) -> float | None:
    if token in _NUMBER_WORDS:
        return float(_NUMBER_WORDS[token])
    try:
        return float(token)
    except ValueError:
        return None


def _counts(text: str) -> list[tuple[float, frozenset[str]]]:
    """Each number with the nouns it counts: "5 code checks at once" -> (5, {code, check})."""

    tokens = _tokens(text)
    out = []
    for at, token in enumerate(tokens):
        value = _number(token)
        if value is None:
            continue
        nouns = []
        for word in tokens[at + 1:]:
            if _number(word) is not None or word in _STOP:
                continue
            nouns.append(_stem(word))
            if len(nouns) == 2:
                break
        if nouns:
            out.append((value, frozenset(nouns)))
    return out


def _content(text: str) -> set[str]:
    return {_stem(word) for word in _tokens(text) if word not in _STOP and _number(word) is None}


def fact_clash(fact: str, other: str) -> bool:
    """``fact`` repeats or contradicts ``other``: the same count of the same thing, a different count of
    it ("5 checks at once" / "4 checks ran together"), or nearly the same words."""

    mine, theirs = _counts(fact), _counts(other)
    for value, nouns in mine:
        for other_value, other_nouns in theirs:
            if nouns & other_nouns:
                return True  # same number: a repeat; a different one: a contradiction
    words_in = _content(fact)
    if not words_in:
        return False
    shared = len(words_in & _content(other))
    return shared / len(words_in) >= 0.75 and (shared >= 2 or len(words_in) == 1)


def check_facts(facts: list[str], title: str | None = None) -> list[str]:
    """The facts that neither repeat nor contradict the title or a fact kept before them."""

    kept: list[str] = []
    for fact in facts:
        if any(fact_clash(fact, other) for other in ([title] if title else []) + kept):
            continue
        kept.append(fact)
    return kept


# (and Bello's report words, said plainly by the describer: "1 review sent work back", not "1 completion return")
_MACHINERY = re.compile(r"^decision\b|\bexit (code|value|status)\b|\btook \d+(\.\d+)? s(ec(ond)?s?)?\b"
                        r"|\bcompletion (return|restart)s?\b|\bno-marker\b|\bidle nudges?\b", re.IGNORECASE)
# A "why" that only says something did not match the record (or the steps, the task, the report), or another empty
# phrase, tells a reader nothing: it is dropped. "The output did not match the expected HTML" says something: it stays.
_EMPTY_WHY = re.compile(r"\b(do|does|did)(n['’]t| not) match (the )?(record|ledger|steps?|task|process|report|requirements?)\b"
                        r"|\bprocess gaps?\b|\bfound (some|no) (issues|problems)\b", re.IGNORECASE)


def clean_plain(value: Any, title: str | None = None) -> dict[str, Any] | None:
    """describer-v2's ``plain`` object, checked part by part; ``title``: the step's title, for the fact check."""

    if not isinstance(value, dict):
        return None
    out: dict[str, Any] = {}
    for name, limit, most in (("summary", PLAIN_CHARS, PLAIN_SENTENCES), ("outcome", LINE_CHARS, 1), ("why", LINE_CHARS, 1)):
        text = (_first_sentences if name == "summary" else _sentence)(value.get(name), limit, most)
        if text and not (name == "why" and _EMPTY_WHY.search(text)):
            out[name] = text

    def items(key: str, cap: int) -> list[Any]:
        found = value.get(key)
        return found[:cap] if isinstance(found, list) else []

    # A few more than shown are read, so a fact the check drops can make room for the next one. A "fact" that is only
    # Bello's machinery ("Decision: escalate", "Exit code 0") tells a reader nothing and is dropped.
    facts = check_facts([fact for fact in (_short(item, FACT_CHARS, FACT_WORDS) for item in items("facts", 2 * FACTS))
                         if fact and not _MACHINERY.search(fact)], title)[:FACTS]
    story = [line for line in (_sentence(item, STORY_CHARS, 1) for item in items("story", STORY_ITEMS)) if line]
    # Command labels keep their places (one per command, in order): a bad one becomes "".
    labels = [_short(item, COMMAND_CHARS, COMMAND_WORDS) or "" for item in items("commands", COMMAND_LABELS)]
    if facts:
        out["facts"] = facts
    if story:
        out["story"] = story
    if any(labels):
        out["commands"] = labels
    return out or None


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
        entry_out = {"key": key, "title": title, "summary": summary}
        # Bello's own title of the step when it was described: a step whose title has changed since (a split that
        # went from one helper to four) is described again, and its old texts are not shown meanwhile
        source = _plain(entry.get("from"), 300) if isinstance(entry.get("from"), str) else None
        if source:
            entry_out["from"] = source
        plain = clean_plain(entry.get("plain"), title)
        if plain:
            entry_out["plain"] = plain
        steps.append(entry_out)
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
