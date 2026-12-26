"""What a run says about itself outside the map: one line while it goes, a few lines when it has ended.

The numbers are the map's own (``supervisor.ui.stats``). ``run_line_writer`` keeps them in
``.supervisor/run_line.json`` while the run goes on; Bello's terminal, the cards in Claude Code and in the
Codex app and the ``bello-delegate`` helper only read that file. This module turns the numbers into words and does nothing else.
"""
from __future__ import annotations

import json
import operator
import re
from dataclasses import asdict, dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

FILE_NAME = "run_line.json"
READ_LIMIT = 64 * 1024
RUNNING, DONE, FAILED, STOPPED = "running", "done", "failed", "stopped"

SMALLEST_SAVING = 0.01  # a smaller part is not worth a word
BAR = 24                # characters of the longer bar
SMALLEST_BAR = 8
# The stages in the order of the map's header (story.js STAGE_ORDER), under the names the line gives them.
STAGES = {"Coding": "code", "Review": "review", "Adversary": "adversary", "Fixes": "fixes"}
# What a run is doing in each stage; for the fixes see _doing.
DOING = {"Coding": "writing the code", "Review": "reviewing the work", "Adversary": "trying to break the code"}
PAUSED = "paused"
MOST_STRETCHES = 40     # of a very long run the file keeps the newest ones

GREEN, DIM, BOLD_GREEN = "32", "2", "1;32"
MARKS = {"done": "✓", "now": "●", "bar": "█"}
ASCII_MARKS = {"done": "ok", "now": "...", "bar": "#"}


@dataclass(frozen=True)
class Stage:
    name: str  # "review", or "review 2" for the second one
    now: bool


@dataclass(frozen=True)
class Stretch:
    """A stage as it came, each round of it: a branch of the line that the cards draw."""

    name: str
    since: float   # seconds after the run began


@dataclass(frozen=True)
class Saving:
    percent: int
    against: str   # what it is measured against: "all on Opus 5.5" or "without Bello"
    without: str   # what that would have cost
    spent: str     # what this run cost
    unit: str      # "API prices" or "tokens"
    share: float   # the run's part of that cost, for the bars


@dataclass(frozen=True)
class Step:
    """One of the prices that the cards draw as steps."""

    name: str      # "without Bello", "this run", or "next run": an estimate, with the saver that was off
    amount: str
    unit: str      # "API prices" or "tokens"
    share: float   # of the dearest one


@dataclass(frozen=True)
class Saver:
    """The best saver that was off."""

    name: str      # "log distiller"
    percent: int   # what it would have saved
    note: str      # its price in quality, "" when there is none to tell
    command: str   # what turns it on


@dataclass(frozen=True)
class RunNumbers:
    state: str = RUNNING
    seconds: float = 0.0
    stages: tuple[Stage, ...] = ()
    stretches: tuple[Stretch, ...] = ()
    saving: Saving | None = None
    steps: tuple[Step, ...] = () # of a run that is done
    doing: str = ""              # what is going on now
    found: tuple[str, ...] = ()  # what the checks found, a sentence each
    reason: str = ""             # why the run ended before it was done
    saver: Saver | None = None
    updated: float = 0.0         # when the file was written

    # ---- from the map's numbers
    @classmethod
    def from_view(cls, view: dict[str, Any], *, state: str, seconds: float | None = None, reason: str = "",
                  paused: bool = False) -> "RunNumbers":
        """``view`` is what the map serves as ``/api/stats``."""

        done, ended = state == DONE, state != RUNNING
        saving, saver = _saving(view), _saver(view) if done else None
        return cls(state=state, seconds=max(0.0, float(view["now"] if seconds is None else seconds)),
                   stages=_stages(view["stages"], ended), saving=saving,
                   stretches=tuple(Stretch(_stage(row["name"]), row["t"]) for row in view["stages"][-MOST_STRETCHES:]),
                   steps=_steps(view, saving, saver) if done else (), doing="" if ended else PAUSED if paused else _doing(view),
                   found=_found(_problems(view)) if done else (), reason=reason if state in {FAILED, STOPPED} else "", saver=saver)

    # ---- the file
    def as_json(self) -> dict[str, Any]:
        """The file's content: the numbers, and the same as ready text."""

        head, time, sentence = said(self)
        return {"version": 1, **asdict(self), "time": duration(self.seconds), "line": line(self),
                "said": f"{head} {time}. {sentence}".rstrip(), "summary": summary(self) if self.state != RUNNING else []}

    @classmethod
    def from_json(cls, data: Any) -> "RunNumbers | None":
        """The numbers of a file; None when it is not one of ours. The coder could have written into it."""

        try:
            if data["version"] != 1 or data["state"] not in {RUNNING, DONE, FAILED, STOPPED}:
                return None
            saving, saver, seconds = data["saving"], data["saver"], min(max(0.0, float(data["seconds"])), 1e9)
            return cls(
                state=data["state"], seconds=seconds, reason=_plain(data["reason"]), doing=_plain(data["doing"]),
                stages=tuple(Stage(_plain(stage["name"], 20), bool(stage["now"])) for stage in data["stages"][:len(STAGES)]),
                # (a run of an earlier Bello has neither of the next two)
                stretches=tuple(Stretch(_plain(stretch["name"], 20), min(max(0.0, float(stretch["since"])), seconds))
                                for stretch in data.get("stretches", [])[-MOST_STRETCHES:]),
                steps=tuple(Step(*(_plain(step[key], 20) for key in ("name", "amount", "unit")), _share(step["share"]))
                            for step in data.get("steps", [])[:3]),
                saving=None if saving is None else Saving(
                    int(saving["percent"]), *(_plain(saving[key], 60) for key in ("against", "without", "spent", "unit")),
                    share=_share(saving["share"])),
                found=tuple(_plain(text) for text in data["found"][:4]),
                saver=None if saver is None else Saver(_plain(saver["name"], 60), operator.index(saver["percent"]),  # a whole number
                                                       _plain(saver["note"]), _plain(saver["command"])),
                updated=float(data["updated"]))
        except (KeyError, TypeError, ValueError, OverflowError):
            return None


def read(project: Path) -> RunNumbers | None:
    """The numbers of the latest run in *project*; None when there are none, or they cannot be read."""

    from supervisor.ui.safe_files import UnsafePath, read_regular_file

    try:
        raw, _ = read_regular_file(Path(project) / ".supervisor" / FILE_NAME, limit=READ_LIMIT)
        return RunNumbers.from_json(json.loads(raw))
    except (OSError, ValueError, UnsafePath):
        return None


# ---- the texts ---------------------------------------------------------------------------------------------------


def line(run: RunNumbers, *, width: int | None = None, colour: bool = False, ascii_only: bool = False) -> str:
    """The live line, or how the run ended; never longer than *width*."""

    if run.state != RUNNING:
        took = _took(run.seconds)
        saved = f", saved {run.saving.percent}%" if run.state == DONE and run.saving else ""
        ended = f"bello done in {took}{saved}" if run.state == DONE else f"bello {run.state} after {took}"
        return ended if width is None else ended[:max(0, width)]
    marks = ASCII_MARKS if ascii_only else MARKS
    stages = [(f"{stage.name} {marks['now']}", "") if stage.now else (f"{stage.name} {marks['done']}", DIM) for stage in run.stages]
    now = [part for part in stages if not part[1]]
    name, time = [("bello", "")], [(duration(run.seconds), "")]
    saved = [(f"saved {run.saving.percent}%", GREEN)] if run.saving else []
    # In a narrow terminal the least important parts go first.
    for parts in (name + stages + time + saved, name + now + time + saved, now + time + saved, now + time, now):
        if width is None or len("  ".join(text for text, _ in parts)) <= width:
            return "  ".join(_paint(text, code, colour) for text, code in parts)
    return "  ".join(text for text, _ in now)[:max(0, width)]


def summary(run: RunNumbers, *, width: int | None = None, colour: bool = False, ascii_only: bool = False) -> list[str]:
    """What there is to say about a run that has ended, line by line."""

    took = _took(run.seconds)
    first = [f"done in {took}." if run.state == DONE else f"{run.state} after {took}.", *run.found]
    if run.reason and run.state == FAILED:
        first.append(run.reason.rstrip(".") + ".")
    lines = [f"bello  {' '.join(first)}", ""]
    if run.state == DONE and run.saving:
        lines += [*_saving_lines(run.saving, width, colour, (ASCII_MARKS if ascii_only else MARKS)["bar"]), ""]
    if run.state == DONE and run.saver:
        lines.append(f"Save about {run.saver.percent}% more: the {run.saver.name} was off. Turn it on: {run.saver.command}")
        lines += [run.saver.note, ""] if run.saver.note else [""]
    return lines + ["See the whole run: bello ui"]


def said(run: RunNumbers) -> tuple[str, str, str]:
    """The cards' words for how a run is going or how it ended: a head, the time, and a sentence more."""

    took = _took(run.seconds)
    if run.state == RUNNING:
        return ("Bello is paused", f"after {took}", "") if run.doing == PAUSED else \
            ("Bello is working", f"for {duration(run.seconds)}", _sentence(run.doing))
    return ("Bello is done", f"in {took}", " ".join(run.found)) if run.state == DONE else \
        (f"Bello {run.state}", f"after {took}", _sentence(run.reason))


def _sentence(words: str) -> str:
    return words and words[0].upper() + words[1:].rstrip(".") + "."


def duration(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return "under 1 min"
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60:02d} min"


def _took(seconds: float) -> str:
    return "less than a minute" if seconds < 60 else duration(seconds)


def _saving_lines(saving: Saving, width: int | None, colour: bool, block: str) -> list[str]:
    label = max(len(saving.against), len("this run"))
    value = max(len(saving.without), len(f"{saving.spent}  ({saving.unit})"))
    room = BAR if width is None else min(BAR, width - label - value - 4)
    rows = []
    for name, share, code, amount in ((saving.against, 1.0, DIM, saving.without),
                                      ("this run", saving.share, GREEN, f"{saving.spent}  ({saving.unit})")):
        bar = ""
        if room >= SMALLEST_BAR:
            length = max(1, round(room * share))
            bar = _paint(block * length, code, colour) + " " * (room - length + 2)
        rows.append(f"{name.ljust(label)}  {bar}{amount}")
    return [_paint(f"saved {saving.percent}%", BOLD_GREEN, colour), *rows]


def _paint(text: str, code: str, colour: bool) -> str:
    return f"\x1b[{code}m{text}\x1b[0m" if colour and code else text


def _plain(value: Any, limit: int = 200) -> str:
    """Text from the file on one line, without anything a terminal would act on."""

    return "".join(char for char in str(value)[:limit] if char.isprintable())


def _share(value: Any) -> float:
    return min(max(0.0, float(value)), 1.0)


# ---- from the map's numbers to words -----------------------------------------------------------------------------


def _stage(name: str) -> str:
    """The line's name for a stage of the map: "Review 2" is "review 2"."""

    stage, *number = name.split(" ")
    return " ".join([STAGES.get(stage, stage.lower()), *number])


def _stages(rows: list[dict[str, Any]], ended: bool) -> tuple[Stage, ...]:
    """Each stage once, in the map's order, with the number of its latest round."""

    latest = {row["name"].split(" ")[0]: row["name"] for row in rows}
    present = "" if ended or not rows else rows[-1]["name"]
    return tuple(Stage(_stage(latest[name]), latest[name] == present) for name in STAGES if name in latest)


def _saving(view: dict[str, Any]) -> Saving | None:
    """The saving as the map's badge shows it: from the first check on, or once the run has ended."""

    saved, perf = view["saved"], view.get("perf") or {}
    if not view["recorded"] or saved["pct"] < SMALLEST_SAVING or not (view["ended"] or perf.get("checked") or perf.get("awake")):
        return None
    mixed = any(source["id"] == "models" for source in saved["sources"])
    spent, baseline, unit = view["spent"]["weighted"], saved["baseline"], view["unit"]
    return Saving(percent=int(_fixed(saved["pct"] * 100, 0)), against=f"all on {_model(view['mix']['ref'])}" if mixed else "without Bello",
                  without=_amount(baseline, unit), spent=_amount(spent, unit), unit=_unit(unit),
                  share=spent / baseline if baseline else 1.0)


def _steps(view: dict[str, Any], saving: Saving | None, saver: Saver | None) -> tuple[Step, ...]:
    """What the run would have cost without Bello, what it cost, and about what the next one costs with *saver* on."""

    spent, unit = view["spent"]["weighted"], view["unit"]
    if not view["recorded"] or spent <= 0:
        return ()
    costs = {"without Bello": view["saved"]["baseline"]} if saving else {}
    costs["this run"] = spent
    if saver:
        costs["next run"] = spent * (1 - saver.percent / 100)
    prices, dearest = _prices([*costs.values()], unit), max(costs.values())
    return tuple(Step(name, price, _unit(unit), cost / dearest) for (name, cost), price in zip(costs.items(), prices))


def _doing(view: dict[str, Any]) -> str:
    """What is going on now, in a few plain words."""

    stages = view["stages"]
    name = stages[-1]["name"].split(" ")[0] if stages else "Coding"
    if name != "Fixes":
        return DOING.get(name, "")
    check = stages[-2]
    by, who = ("adversary", "the adversary") if check["name"].startswith("Adversary") else ("reviewer", "the review")
    count = sum(row["n"] for row in view["early"]["rows"]
                if row["by"] == by and row["outcome"] == "fixing" and row["t"] >= check["t"])
    what = "what" if not count else "the problem" if count == 1 else f"the {count} problems"
    return f"fixing {what} {who} found"


def _problems(view: dict[str, Any]) -> list[tuple[str, int, int]]:
    """The checks that came to a verdict: which one, how many of the problems the map lists it found, how many are fixed."""

    roles = {role["id"]: role for role in (view.get("perf") or {}).get("roles") or []}
    checks = []
    for by, verdict in (("reviewer", "decision"), ("adversary", "done")):
        rows = [row for row in view["early"]["rows"] if row["by"] == by and row["kind"] != "false"]
        if rows or roles.get(by, {}).get(verdict):
            checks.append((by, sum(row["n"] for row in rows), sum(row["n"] for row in rows if row["outcome"] == "fixed")))
    return checks


def _fixed_of(count: int, fixed: int) -> str:
    return "fixed" if count == fixed == 1 else "both fixed" if count == fixed == 2 else "all fixed" if count == fixed else \
        "not fixed" if not fixed else f"{fixed} fixed"


def _count(count: int) -> str:
    return f"{count} problem{'' if count == 1 else 's'}"


def _found(problems: list[tuple[str, int, int]]) -> tuple[str, ...]:
    """What the review and the adversary found, a sentence each."""

    names = {"reviewer": "Review", "adversary": "The adversary"}
    told = [f"{names[by]} found {_count(count)}, {_fixed_of(count, fixed)}." for by, count, fixed in problems if count]
    if problems and not told:
        told.append(f"{' and '.join(names[by] for by, *_ in problems).replace('and The', 'and the')} found nothing to fix.")
    return tuple(told)


def _saver(view: dict[str, Any]) -> Saver | None:
    """The best switched-off saver the map would name, with the command that turns it on."""

    for item in view["potential"]:  # the best first
        if item["shown"]:
            return Saver(name=item["label"][:1].lower() + item["label"][1:], percent=int(_fixed(item["pct"] * 100, 0)),
                         note=re.sub(r"(?<=\d)–(?=\d)", " to ", item.get("quality") or ""), command=item["how"])
    return None


# The number formats of the map (stats.js usdText, charts.js fmtTok, story.js modelText).


def _fixed(value: float, digits: int) -> str:
    return str(Decimal(value).quantize(Decimal(1).scaleb(-digits), ROUND_HALF_UP))


def _amount(weighted: float, unit: float | None) -> str:
    if unit:
        usd = weighted * unit
        return "$" + _fixed(usd, 0 if usd >= 100 else 2 if usd >= 1 else 3 if usd >= 0.01 or usd <= 0 else 4)
    if weighted >= 1e6:
        return _fixed(weighted / 1e6, 1 if weighted >= 1e7 else 2) + "M"
    if weighted >= 1e3:
        return _fixed(weighted / 1e3, 0 if weighted >= 1e5 else 1) + "K"
    return _fixed(weighted, 0)


def _unit(unit: float | None) -> str:
    return "API prices" if unit else "tokens"


def _prices(costs: list[float], unit: float | None) -> list[str]:
    """Amounts side by side: dollars and cents, or the map's digits where cents would not tell them apart."""

    if unit and min(costs) * unit >= 0.1:
        usd = [Decimal(_fixed(cost * unit, 0 if cost * unit >= 100 else 2)) for cost in costs]
        if len(set(usd)) == len(usd):
            return [f"${amount:,}" for amount in usd]
    return [_amount(cost, unit) for cost in costs]


def _model(name: str) -> str:
    name = str(name).rpartition("/")[2]
    claude = re.match(r"claude-(haiku|sonnet|opus|fable)-(\d+)-(\d+)", name)
    return f"{claude[1].capitalize()} {claude[2]}.{claude[3]}" if claude else name
