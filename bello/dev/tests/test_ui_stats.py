"""Savings and checks (``supervisor/ui/stats.py``): the request ledger and every formula of the stats screens.

The ledger is fed normalized events, hand-written here so that each number can be checked by hand, and the
scripted activity-log story through the engine, as the map server reads it. The page itself (the badge, the
card and the stats page) is checked in ``test_ui_page.py``.
"""
from __future__ import annotations

import json
import math
import warnings
from pathlib import Path
from typing import Any

import pytest

from supervisor.ui.engine import Engine
from supervisor.ui.prices import INTRODUCTORY, LONG_PROMPT, PRICES, list_price, price_key, request_cost
from supervisor.ui.safe_files import RunFiles
from supervisor.ui.server import MapServer
from supervisor.ui.stats import P, POINT_CHARS, StatsLedger, _finding_titles, _findings, poll_cost, score, tool_kind, weight
from tests.support.scripted_runs import write
from tests.test_ui_server import call, open_session

T0 = 1_000_000.0
# a model whose prices stand to one another as the weights of a run without prices do: 1, 1.25 (cache write), 0.1 (cache
# read), 5 (output); the triage's model has the same ratios at a twentieth of its price
MODEL, CHEAP = "claude-code/claude-sonnet-5", "claude-code/claude-haiku-5-5"
UNIT = 2 / 1e6  # dollars per weighted token: the price of a fresh input token of MODEL
CODER, SUPERVISOR, TRIAGE, REVIEWER, ADVERSARY, CHECKER = "coder-1", "runtime-1", "triage-1", "review-1", "adv-1", "check-1"


class Run:
    """A run written as the normalized events the ledger reads; times are seconds since its start."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.wake = 0

    def add(self, t: float, kind: str, thread: str | None = None, data: dict[str, Any] | None = None, refs: dict[str, Any] | None = None) -> None:
        self.events.append({"ts": T0 + t, "kind": kind, "actor": {"thread": thread} if thread else None, "data": data or {}, "refs": refs or {},
                            "cursor": f"test:{len(self.events)}"})

    def thread(self, thread: str, role: str, *, bound: str | None = None, model: str = MODEL, parent: str | None = None,
               async_tools: bool = True, t: float = 0.0, effort: str | None = None) -> None:
        if bound:
            self.add(t, "thread.bound", thread, {"bound_role": bound})
        self.add(t, "thread.started", thread, {"bello_role": role, "model": model, "effort": effort, "engine": "claude-code", "parent": parent,
                                               "async_tools": async_tools, "nnfc": False, "nnfc_threshold": 244800})

    def cast(self) -> None:
        self.thread(CODER, "coder", bound="coder")
        self.thread(SUPERVISOR, "runtime")
        self.thread(TRIAGE, "runtime", bound="triage", model=CHEAP)
        self.thread(REVIEWER, "completion_review", bound="completion_review")
        self.thread(ADVERSARY, "adversary", bound="adversary")
        self.thread(CHECKER, "completion_review", bound="adv_report_controller")

    def request(self, t: float, thread: str, *, fresh: int = 0, read: int = 0, write: int = 0, out: int = 0, turn: str = "turn") -> None:
        self.add(t, "usage.context", thread, {"turn": turn, "prompt": fresh + read + write, "input": fresh, "cache_read": read, "cache_write": write})
        if out:
            self.add(t + 0.5, "turn.finished", thread, {"turn": turn, "usage": {"output": out}})

    def tool(self, t: float, thread: str, seconds: float, *, item: str, command: str | None = None, chars: int = 0, kind: str = "commandExecution",
             paths: list[str] | None = None) -> None:
        self.add(t, "item.started", thread, {"type": kind}, {"item": item})
        self.add(t + seconds, "item.finished", thread, {"type": kind, "duration_ms": int(seconds * 1000), "command": command, "output_chars": chars,
                                                        "paths": paths, "turn": "turn"}, {"item": item})

    def review(self, use_case: str, t0: float, t1: float, **fields: Any) -> int:
        self.wake += 1
        started, finished = {"triage": ("triage.started", "triage.decision"), "runtime": ("runtime.review.started", "runtime.review.finished"),
                             "completion": ("completion.review.started", "completion.review.finished"),
                             "adversary": ("adversary.started", "adversary.report"),
                             "adv_report": ("adversary.normalizing", "adversary.normalized")}[use_case]
        self.add(t0, started, None, {"wake": self.wake})
        self.add(t1, finished, None, {"wake": self.wake, **fields})
        return self.wake

    def view(self, now: float, **more: Any) -> dict[str, Any]:
        ledger = StatsLedger()
        ledger.apply(self.events)
        view = ledger.view(now=T0 + now, started=T0, **more)
        json.dumps(view)  # everything the page gets is plain JSON
        return view


def source(view: dict[str, Any], name: str) -> float:
    [item] = [item for item in view["saved"]["sources"] if item["id"] == name]
    return item["v"]


def potential(view: dict[str, Any], name: str) -> dict[str, Any]:
    [item] = [item for item in view["potential"] if item["id"] == name]
    return item


# --------------------------------------------------------------------------- the ledger and what was spent
def test_tokens_are_weighted_by_price_and_spent_is_what_the_requests_say() -> None:
    assert weight({"fresh": 100, "write": 200, "read": 1000, "out": 10}) == 100 + 250 + 100 + 50
    run = Run()
    run.cast()
    run.request(10, CODER, fresh=2, write=5000, out=400, turn="a")
    run.request(20, CODER, fresh=2, read=5000, write=600, turn="b")
    run.request(30, REVIEWER, fresh=2, write=8000, out=100, turn="c")
    view = run.view(60)
    assert view["recorded"] is True and view["now"] == 60
    assert view["spent"]["requests"] == 3 and view["spent"]["usd"] is None
    coder = (2 + 6250 + 2000) + (2 + 500 + 750)
    reviewer = 2 + 10000 + 500
    assert view["spent"]["weighted"] == pytest.approx(coder + reviewer)
    assert view["spent"]["raw"] == 5002 + 400 + 5602 + 8002 + 100
    assert [(row["label"], row["group"], row["n"]) for row in view["byRole"]] == [("Completion review", "checks", 1), ("Coder", "coder", 2)]
    assert view["byGroup"]["coder"]["weighted"] == pytest.approx(coder) and view["byGroup"]["checks"]["weighted"] == pytest.approx(reviewer)
    assert view["cacheHit"] == pytest.approx(5000 / (5002 + 5602 + 8002))
    # the numbers are as of a moment: an earlier one has not seen the later requests
    assert run.view(15)["spent"]["requests"] == 1


def test_a_turn_without_context_records_counts_once_from_its_usage() -> None:
    run = Run()
    run.cast()
    usage = {"input": 300, "cached_input": 7000, "cache_write": 900, "output": 50, "cost_usd": 0.25}
    run.add(10, "turn.finished", CODER, {"turn": "a", "usage": usage})
    run.add(10, "turn.finished", CODER, {"turn": "a", "usage": usage})  # the same turn from another file
    view = run.view(20)
    assert view["spent"]["requests"] == 1 and view["spent"]["usd"] == 0.25
    assert view["spent"]["weighted"] == pytest.approx(300 + 900 * 1.25 + 7000 * 0.1 + 50 * 5)


def test_a_run_without_usage_is_not_recorded() -> None:
    run = Run()
    run.cast()
    run.review("triage", 5, 6, decision="noop")
    view = run.view(30)
    # (the page shows no number of such a run: it says that nothing was recorded)
    assert view["recorded"] is False and view["spent"]["requests"] == 0 and view["saved"]["weighted"] == 0 and view["series"]


def test_subagents_are_numbered_in_the_order_they_started() -> None:
    run = Run()
    run.cast()
    for index, child in enumerate(("kid-b", "kid-a")):
        run.add(5 + index, "subagent.spawned", CODER, {"child": child}, {"child": child})
        run.thread(child, "", parent=CODER, t=5 + index)
        run.request(10 + index, child, write=1000)
    run.thread("review-kid", "", parent=REVIEWER, t=20)
    run.request(21, "review-kid", write=1000)
    view = run.view(30)
    assert {row["label"]: row["group"] for row in view["byRole"]} == {"Subagent 1": "subagents", "Subagent 2": "subagents",
                                                                         "Completion review helper": "checks"}


# --------------------------------------------------------------------------- the savers that are on
def test_smart_execution_counts_parallel_time_and_the_polls_of_long_waits() -> None:
    run = Run()
    run.cast()
    run.request(10, CODER, write=20000)
    run.tool(12, CODER, 185, item="long", command="python3 -m pytest")          # a plain agent polls it 3 times
    run.tool(300, CODER, 100, item="short", command="python3 -m pytest")        # under the background limit
    run.add(400, "subagent.wait", CODER, {"phase": "started", "item": "w"})
    run.add(530, "subagent.wait", CODER, {"phase": "ended", "item": "w"})       # two polls
    run.add(600, "coder.batch", CODER, {"count": 3, "t0": T0 + 600, "t1": T0 + 610,
                                        "calls": [{"t0": T0 + 600, "t1": T0 + 610}, {"t0": T0 + 600, "t1": T0 + 604}, {"t0": T0 + 601, "t1": T0 + 603}]})
    view = run.view(700)
    se = view["se"]
    assert se["on"] and se["longWaits"] == 2 and se["polls"] == 5 and se["batches"] == 1
    assert se["parallelSec"] == pytest.approx(4 + 2)                             # the sum of the durations minus the longest
    assert se["weighted"] == pytest.approx(poll_cost(20000, 3) + poll_cost(20000, 2))
    assert poll_cost(20000, 2) == pytest.approx((20000 * 0.1 + 180 * 1.25 + 120 * 5) + (20180 * 0.1 + 180 * 1.25 + 120 * 5))
    assert [(wait["kind"], wait["polls"]) for wait in se["waits"]] == [("command", 3), ("subagents", 2)]
    assert view["time"] == {"parallelSec": 6.0, "lagSec": 60.0, "saved": 66.0, "checksAdded": 0.0}
    assert source(view, "se") == pytest.approx(se["weighted"])
    # with Smart Execution off the waits were model calls: nothing is counted as saved
    off = run.view(700, config={"async_tools": False})
    assert off["se"]["on"] is False and off["se"]["weighted"] == 0 and off["time"]["saved"] == 0


def test_cheap_triage_saves_the_full_reviews_it_closed_minus_its_own_cost() -> None:
    run = Run()
    run.cast()
    run.request(1, SUPERVISOR, write=3000, out=100, turn="selftest")
    run.review("runtime", 0.5, 2, decision="noop")                              # the self-test before the coder starts: not a review
    run.request(10, CODER, write=5000)
    for index, decision in enumerate(("noop", "noop", "escalate")):
        t = 20 + index * 10
        run.request(t + 1, TRIAGE, write=2000, out=40, turn=f"t{index}")
        run.review("triage", t, t + 2, decision=decision, packet_chars=40000)
    view = run.view(45)
    triage = view["triage"]
    cost = 3 * (2000 * 1.25 + 40 * 5) / 20      # its own model's price
    assert (triage["calls"], triage["noops"], triage["escalations"], triage["fullReviews"]) == (3, 2, 1, 0)
    # no full review ran: the skipped packets, at the cache-write price
    assert triage["avgSource"] == "packet" and triage["gross"] == pytest.approx(2 * 10000 * 1.25)
    assert triage["cost"] == pytest.approx(cost) and triage["weighted"] == pytest.approx(25000 - cost)
    # a measured full review replaces the estimate
    run.request(41, SUPERVISOR, write=12000, out=600, turn="full")
    run.review("runtime", 40.5, 42, decision="noop")
    triage = run.view(45)["triage"]
    full = 12000 * 1.25 + 600 * 5
    assert triage["avgSource"] == "measured" and triage["fullReviews"] == 1 and triage["avgFull"] == pytest.approx(full)
    assert triage["weighted"] == pytest.approx(2 * full - cost)


def test_a_distiller_and_a_compression_that_ran_are_measured_savers() -> None:
    run = Run()
    run.cast()
    run.request(10, CODER, write=10000)
    run.add(12, "coder.distill", CODER, {"in_bytes": 48000, "out_bytes": 8000})
    run.request(20, CODER, read=10000, write=2000)
    run.request(30, CODER, read=12000, write=500)
    run.request(40, CODER, read=12500, write=500)
    run.add(45, "context.compacted", CODER, {"before": 300000, "after": 30000})
    run.add(46, "context.compacted", CODER, {"before": 300000, "after": 30000, "own": True})  # the engine's own: not Bello's
    for index in range(40):
        run.request(50 + index, CODER, read=30000, write=200)
    view = run.view(100)
    assert view["distiller"]["on"] and view["distiller"]["cut"] == 10000
    assert source(view, "distiller") == pytest.approx(10000 * (1.25 + 0.1 * (43 - 1)))
    saved = 270000 * 0.1 * 40 - (300000 * 0.1 + 4000 * 5 + 30000 * 1.25)
    assert view["nnc"]["on"] and len(view["nnc"]["rows"]) == 1 and source(view, "nnc") == pytest.approx(saved)
    assert view["potential"] == [], "every saver that can be switched on is on"


# --------------------------------------------------------------------------- the savers that are off
def test_the_log_distiller_estimate_counts_each_cut_with_its_later_resends() -> None:
    assert tool_kind("commandExecution", {"command": "cd app && python3 -m pytest -q 2>&1 | tail -5"}) == "test"
    assert tool_kind("commandExecution", {"command": "cat > test_x.py <<'E'\nimport pytest\nE"}) == "read"
    assert tool_kind("commandExecution", {"command": "npm run build"}) == "build"
    assert tool_kind("commandExecution", {"command": "grep -rn foo src"}) == "grep"
    assert tool_kind("commandExecution", {"command": "ls -la"}) == "ls"
    assert tool_kind("fileRead", {"tool": "read_file"}) == "read" and tool_kind("fileRead", {"query": "x"}) == "grep"
    assert tool_kind("fileChange", {}) == "edit"
    run = Run()
    run.cast()
    run.request(10, CODER, write=5000)
    run.tool(11, CODER, 5, item="t", command="python3 -m pytest", chars=40000)   # 10,000 tokens, of which a distiller keeps 18%
    run.tool(11, REVIEWER, 5, item="r", command="python3 -m pytest", chars=40000)  # reviewers read undistilled output
    run.tool(11, CODER, 1, item="f", kind="fileRead", chars=40000, paths=["a.py"])  # a file read passes through
    for index in range(3):
        run.request(20 + index, CODER, read=5000, write=100)
    view = run.view(60)
    cut = 10000 * (1 - P["keep"]["test"])
    assert view["distiller"]["on"] is False and view["distiller"]["cut"] == pytest.approx(cut)
    assert view["distiller"]["weighted"] == pytest.approx(cut * (1.25 + 0.1 * 2))
    assert [(row["kind"], row["n"], row["resends"]) for row in view["distiller"]["kinds"]] == [("test", 1, 3)]
    # it is offered only when it would have saved 3% of the run without savers
    item = potential(view, "distiller")
    assert item["shown"] is True and item["pct"] == pytest.approx(item["weighted"] / view["saved"]["baseline"])
    assert "distiller" not in [s["id"] for s in view["saved"]["sources"]]
    run.request(30, CODER, write=2_000_000)
    assert potential(run.view(60), "distiller")["shown"] is False


def test_no_need_for_context_is_replayed_with_the_threshold() -> None:
    run = Run()
    run.cast()
    run.request(10, CODER, write=200000)
    run.request(20, CODER, read=200000, write=50000)       # passes 244,800 here
    for index in range(5):
        run.request(30 + index, CODER, read=250000, write=1000)
    view = run.view(60)
    after = P["nnc"]["retain"] + P["nnc"]["summaryOut"]
    saved = 5 * (250000 - after) * 0.1 - (250000 * 0.1 + 4000 * 5 + after * 1.25)
    assert view["nnc"]["on"] is False and view["nnc"]["weighted"] == pytest.approx(saved)
    assert view["nnc"]["rows"] == [{"label": "Coder", "t": 20.0, "before": 250000, "after": after, "cost": pytest.approx(250000 * 0.1 + 4000 * 5 + after * 1.25)}]
    assert view["nnc"]["coderCtx"] == 251000
    # the replay is for the Advanced tab only: the badge, the card and the page's switches do not offer it
    assert [item["id"] for item in view["potential"]] == ["distiller"]


def test_a_pause_longer_than_the_cache_rebuilds_the_context() -> None:
    run = Run()
    run.cast()
    run.request(10, CODER, write=40000)
    run.request(20, CODER, read=40000, write=500)
    run.request(620, CODER, write=41000)                   # ten minutes later the cache is gone
    run.request(630, CODER, read=41000, write=100)
    view = run.view(700)
    assert view["rebuilds"] == 1
    assert view["rebuildRows"] == [{"label": "Coder", "t": 620.0, "gap": 600.0, "size": 40500.0, "extra": pytest.approx(40500 * (1.25 - 0.1))}]
    # nothing is offered against it: Bello has no mode that keeps the cache warm
    assert [item["id"] for item in view["potential"]] == ["distiller"]


# --------------------------------------------------------------------------- what the checks caught
def test_the_adversary_s_claims_count_as_the_checker_sorted_them() -> None:
    message = ("## Findings requiring correction\n- 1. **`parse` accepts a trailing newline.**\n   - Cause: the regex.\n"
               "- 2. **Empty input crashes.**\n   - Probe: `parse('')`\n\n## Observations requiring investigation\n- A slow path.")
    assert _finding_titles(message) == ["parse accepts a trailing newline.", "Empty input crashes."]
    assert _finding_titles("## Findings requiring correction\n\n1. Header-only input prints no separator row.\n2. --width 0 is accepted.\n\n## Observations\n\n- x") \
        == ["Header-only input prints no separator row.", "--width 0 is accepted."]
    run = Run()
    run.cast()
    run.request(5, CODER, write=6000, out=500, turn="work")
    run.tool(6, CODER, 1, item="read", kind="fileRead", chars=8000, paths=["parse.py"])
    run.add(50, "mark.ready", CODER, {})
    run.request(52, REVIEWER, write=9000, out=200, turn="r1")
    run.review("completion", 51, 60, decision="accept")
    run.review("adversary", 60, 100, findings=True)
    run.review("adv_report", 100, 110, forward=True, reason="3 findings: 2 kept, 1 rejected, 0 downgraded; 1 observation carried.", message=message)
    run.add(110, "mark.deliver", CODER, {"text": "findings"})
    run.request(115, CODER, read=6000, write=800, out=300, turn="fix")
    view = run.view(120)
    early = view["early"]
    assert (early["caught"], early["fixed"], early["falseFiltered"]) == (2, 0, 1)
    assert [(row["id"], row["by"], row["kind"], row["outcome"], row["t"]) for row in early["rows"]] == [
        ("F1", "adversary", "defect", "fixing", 100.0), ("F2", "adversary", "defect", "fixing", 100.0), ("L1", "adversary", "false", "rejected", 100.0)]
    assert early["rows"][0]["title"] == "parse accepts a trailing newline."
    # each finding keeps the points the checker wrote under it; a rejected claim has none
    assert [row["points"] for row in early["rows"]] == [[["Cause", "the regex."]], [["Probe", "parse('')"]], []]
    assert [(band["id"], band["label"], band["group"], band["n"]) for band in view["bands"]] == [
        ("coder", "Coder", "coder", 2), ("reviewer", "Completion review", "checks", 1)]
    assert early["by"] == [{"by": "adversary", "label": "Adversary", "when": "after the work was declared ready", "n": 2}]
    # found at the end: a cold restart after handoff (the task and the files read), plus up to one more review
    cold = (6000 + 2000) * 1.25
    review = 9000 * 1.25 + 200 * 5
    assert (early["rows"][0]["low"], early["rows"][0]["mid"], early["rows"][0]["high"]) == pytest.approx((cold, cold + 0.5 * review, cold + review))
    assert early["rows"][1]["mid"] == 0                     # one restart and one review cover the whole report
    # the coder is fixing both: the repair so far, shared between them
    fix = 600 + 1000 + 1500
    assert early["rows"][0]["k"] == 1 and early["rows"][0]["fixW"] == pytest.approx(fix / 2)
    assert view["checks"]["weighted"] == pytest.approx(review) and view["time"]["checksAdded"] == pytest.approx(59.0)
    assert [mark["t"] for mark in view["markers"]] == [50.0]
    # once the review accepts the repair they are fixed, and the rejected claim is worth one repair cycle
    run.add(130, "mark.ready", CODER, {})
    run.review("completion", 131, 140, decision="accept")
    early = run.view(150)["early"]
    assert (early["caught"], early["fixed"]) == (2, 2) and {row["outcome"] for row in early["rows"]} == {"fixed", "rejected"}
    assert early["meanFix"] == pytest.approx(fix / 2) and early["rows"][2]["mid"] == pytest.approx(fix / 2)
    assert (early["rows"][2]["low"], early["rows"][2]["high"]) == pytest.approx((0.25 * fix, 0.75 * fix))
    assert [row["tag"] for row in run.view(150, ledger=True)["ledger"]] == ["fix:F1+F2", "", ""]  # the latest request first


def test_a_finding_keeps_the_points_of_its_report_as_plain_text() -> None:
    message = ("## Findings requiring correction\n- 1. **`sku.is_valid` accepts a trailing newline.**\n   - Cause: the regex uses `$`,\n"
               "     which matches before a trailing newline.\n   - Observed: `True`.\n   - Why it matters: " + "a long reason " * 60 + "\n"
               "- 2. **Empty input crashes.**\n\n## Observations requiring investigation\n- Slow: on big files.\n   - Cause: unknown.")
    first, second = _findings(message)
    assert first["title"] == "sku.is_valid accepts a trailing newline." and first["points"][:2] == [
        ["Cause", "the regex uses $, which matches before a trailing newline."], ["Observed", "True."]]
    label, text = first["points"][2]
    assert label == "Why it matters" and len(text) <= POINT_CHARS + 1 and text.endswith("reason…")
    assert second == {"title": "Empty input crashes.", "points": []}, "the observations under the next heading are not findings"
    # a report the activity file cut short gives the titles and the points it still has
    assert _findings(message[:130]) == [{"title": "sku.is_valid accepts a trailing newline.", "points": [["Cause", "the regex uses $, which ma"]]}]
    assert _findings("") == [] and _findings("No findings.") == []


def test_a_supervisor_that_stepped_in_and_a_review_that_sent_the_work_back_are_catches() -> None:
    run = Run()
    run.cast()
    run.request(10, CODER, write=10000, out=100, turn="a")
    run.review("runtime", 19, 20, decision="intervene", reason="The parser splits on every semicolon. Quoted ones break.", message="Use a tokenizer.")
    run.request(22, CODER, read=10000, write=500, out=200, turn="b")            # the repair
    run.tool(23, CODER, 1, item="edit", kind="fileChange", paths=["parser.py"])
    run.review("triage", 29, 30, decision="noop")
    run.request(40, CODER, read=10500, write=9500, out=100, turn="c")           # more context piles up...
    run.tool(41, CODER, 1, item="edit2", kind="fileChange", paths=["parser.py"])  # ...on the same file
    run.request(50, CODER, read=20000, write=100, out=100, turn="d")
    run.add(60, "mark.ready", CODER, {})
    run.review("completion", 61, 70, decision="return", reason="Nested statements are rejected.", message="Raise the recursion limit.")
    view = run.view(80)
    rows = view["early"]["rows"]
    assert [(row["id"], row["by"], row["kind"], row["outcome"]) for row in rows] == [("C1", "supervisor", "redirect", "fixed"), ("R1", "reviewer", "return", "fixing")]
    catch = rows[0]
    assert catch["title"] == "The parser splits on every semicolon." and catch["note"] == "Use a tokenizer." and catch["counterfactual"] == "readiness"
    repair = 500 * 1.25 + 10000 * 0.1 + 200 * 5
    delta = 20100 - 10000                                    # the context added between the catch and readiness
    dependent = 9500 * 1.25 + 10500 * 0.1 + 100 * 5        # the later request that touched the repaired file
    assert catch["k"] == 1 and catch["fixW"] == pytest.approx(repair) and catch["dS"] == delta
    assert catch["reload"] == pytest.approx(1 * delta * 0.1) and (catch["depN"], catch["depW"]) == (1, pytest.approx(dependent))
    assert [catch[name] for name in ("low", "mid", "high")] == pytest.approx([catch["reload"] + share * dependent for share in (0.25, 0.5, 1.0)])
    assert rows[1]["title"] == "Nested statements are rejected." and rows[1]["counterfactual"] == "handoff"
    assert view["early"]["mid"] == pytest.approx(sum(row["mid"] for row in rows)) == source(view, "rework")
    assert view["saved"]["estimated"] == view["early"]["mid"] and view["saved"]["baseline"] == pytest.approx(view["spent"]["weighted"] + view["saved"]["weighted"])
    assert view["saved"]["pct"] == pytest.approx(view["saved"]["weighted"] / view["saved"]["baseline"])
    assert {entry["by"]: entry["n"] for entry in view["early"]["by"]} == {"supervisor": 1, "reviewer": 1}


# --------------------------------------------------------------------------- how the coder did
def _role(view: dict[str, Any], name: str) -> dict[str, Any]:
    [role] = [role for role in view["perf"]["roles"] if role["id"] == name]
    return role


SURFACE = [{"text": f"behavior {n}", "status": "required"} for n in range(7)] + [{"text": "other", "status": "out_of_scope"}]


def test_a_score_never_reaches_its_ends_and_each_further_miss_costs_less() -> None:
    assert score(7, 0) == round(100 * 10 / 11) and score(7, 2) == round(100 * 10 / 12)
    assert 100 > score(1000, 0) > score(7, 0) > score(7, 1) > score(7, 100) > 50
    drops = [score(0, n) - score(0, 2 * n + 2) for n in (0, 2, 6)]
    assert drops == sorted(drops, reverse=True) and score(0, 10_000, 50) > 0
    assert score(7, 2, 1) < score(7, 2) and score(7, 2, 0, 0.5) > score(7, 2), "an error counts in full, a miss by its weight"


def test_the_coder_s_score_falls_slowly_with_what_the_checks_caught() -> None:
    def run(*adversary: str, **returned: Any) -> dict[str, Any]:
        run = Run()
        run.cast()
        run.review("runtime", 0, 1, decision="noop", summary="Startup structured-output self-test. Return decision noop.")
        run.request(5, CODER, write=6000, out=500, turn="work")
        run.add(50, "mark.ready", CODER, {})
        run.review("completion", 51, 60, behavior_surface=SURFACE, **(returned or {"decision": "accept"}))
        for reason in adversary:
            run.review("adversary", 60, 70, findings=True)
            run.review("adv_report", 70, 75, forward=True, reason=reason)
        return run.view(100)

    clean = run()
    coder = _role(clean, "coder")
    assert (coder["score"], coder["required"], coder["passed"], coder["bugs"]) == (score(7, 0), 7, 0, 0) and coder["by"] == {"supervisor": 0, "reviewer": 0, "adversary": 0}
    # only who took part: the self-test before the coder starts is no supervision
    assert [role["id"] for role in clean["perf"]["roles"]] == ["coder", "reviewer"]
    # the checker's summary comes in several spellings; a rejected or downgraded finding is no miss
    for reason in ("3 findings: 2 kept, 1 rejected, 0 downgraded; 2 observations carried.", "2 findings kept, 1 rejected, 4 downgraded",
                   "Kept 2 findings, rejected 1 finding, downgraded 0 findings, and carried 1 observation."):
        assert _role(run(reason), "coder")["score"] == score(7, 2), reason
    many = _role(run("100 findings kept", decision="return", issues=9), "coder")
    assert many["by"] == {"supervisor": 0, "reviewer": 9, "adversary": 100} and many["score"] == score(7, 109) > 55
    assert _role(run(decision="return"), "coder")["by"]["reviewer"] == 1, "work sent back without a list is one problem"


def test_a_coder_s_errors_count_in_full_and_unchecked_work_has_no_score() -> None:
    run = Run()
    run.cast()
    run.request(1, CODER, write=6000, out=500, turn="work")
    perf = run.view(2)["perf"]
    assert (perf["checked"], perf["awake"], perf["score"]) == (False, False, None) and [(role["id"], role["score"]) for role in perf["roles"]] == [("coder", None)]
    # the supervisor allows three commands and denies one; the adversary's own commands and Bello's fixed rules say nothing of the coder
    for n, (thread, fields) in enumerate([(CODER, {"decision": "accept", "by": "runtime"})] * 3 + [(CODER, {"decision": "decline", "denied": True, "by": "runtime"}),
                                          (ADVERSARY, {"decision": "decline", "denied": True, "by": "runtime"}), (CODER, {"decision": "accept", "by": "policy"})]):
        run.add(3 + n, "approval.resolved", thread, {"request": f"r{n}", **fields})
    assert run.view(15)["perf"]["awake"] is False, "commands let through are no check of the work"
    run.review("runtime", 19, 20, decision="intervene", reason="Off the task.")
    perf = run.view(30)["perf"]
    # the supervisor found something: there is something to show, and still nobody has checked the work as a whole
    assert (perf["checked"], perf["awake"], perf["score"], perf["open"]) == (False, True, None, ["Off the task."])
    assert _role(run.view(30), "coder")["score"] is None and _role(run.view(30), "supervisor")["score"] is None
    # returned twice in a row is an error; a return after the adversary's report is about something new
    run.review("completion", 40, 41, decision="return", issues=2)
    run.review("completion", 50, 51, decision="return", issues=1)
    run.review("adv_report", 60, 61, forward=True, reason="1 kept, 0 rejected")
    run.review("completion", 70, 71, decision="return", issues=1)
    run.review("completion", 80, 81, status="error")
    coder = _role(run.view(90), "coder")
    assert coder["by"] == {"supervisor": 1, "reviewer": 4, "adversary": 1} and (coder["restarts"], coder["again"], coder["denied"], coder["passed"]) == (0, 1, 1, 3)
    assert coder["score"] == score(math.log2(4), 6, 1.5)
    assert _role(run.view(45), "coder")["by"]["reviewer"] == 2, "a replay counts up to its moment"


def test_every_role_is_scored_by_the_one_after_it() -> None:
    run = Run()
    run.cast()
    run.request(5, CODER, write=6000, out=500, turn="work")
    run.review("runtime", 9, 10, decision="noop", reason="On the task.")
    run.review("runtime", 19, 20, decision="intervene", reason="Wrong module.")
    run.review("runtime", 24, 25, decision="intervene", reason="Still the wrong module.")   # the same remark again
    run.add(30, "mark.ready", CODER, {})
    run.review("completion", 31, 40, decision="return", issues=3, behavior_surface=SURFACE)
    run.add(50, "mark.ready", CODER, {})
    run.review("completion", 51, 60, decision="accept", behavior_surface=SURFACE)
    run.review("adversary", 60, 80, findings=True)
    run.review("adv_report", 80, 90, forward=True, reason="3 findings: 1 kept, 1 rejected, 1 downgraded")
    run.add(100, "mark.ready", CODER, {})
    run.review("completion", 101, 110, decision="accept", behavior_surface=SURFACE)

    # the review runs: no one has checked the supervisor yet; the review itself is at work
    perf = run.view(35)["perf"]
    assert perf["doing"] == "review" and _role(run.view(35), "reviewer") == {"id": "reviewer", "label": "Completion review", "decision": "", "slipped": 0, "since": 31.0, "score": None}
    # it sent the work back: the supervisor let three problems through, and said one thing twice
    view = run.view(45)
    assert _role(view, "supervisor")["score"] == score(1 + math.log2(2), 3, 0.5, 0.5) and (_role(view, "supervisor")["stopped"], _role(view, "supervisor")["slipped"]) == (2, 3)
    assert view["perf"]["doing"] == "coder" and view["perf"]["score"] == score(7 + math.log2(2) + math.log2(1 + 2), 3)
    # the adversary is at work: the review has no score before it is done, nor has the adversary
    view = run.view(70)
    assert view["perf"]["doing"] == "adversary" and (_role(view, "reviewer")["score"], _role(view, "reviewer")["decision"]) == (None, "accept")
    assert (_role(view, "adversary")["since"], _role(view, "adversary")["score"]) == (60.0, None)
    # its claims are sorted: what the review accepted did not hold
    view = run.view(95)
    assert _role(view, "reviewer")["score"] == score(3, 1) and _role(view, "reviewer")["slipped"] == 1
    adversary = _role(view, "adversary")
    assert (adversary["kept"], adversary["claims"], adversary["score"]) == (1, 3, score(1, 0, 1.5))
    # the end: the second accept held
    view = run.view(120, ended=True)
    assert _role(view, "reviewer")["score"] == score(3 + 1, 1) and view["perf"]["open"] == []
    assert view["perf"]["score"] == score(7 + math.log2(2) + math.log2(1 + 2 + 3 + 2), 0)
    assert [(stage["name"], stage["t"]) for stage in view["stages"]] == [
        ("Coding", 0.0), ("Review", 31.0), ("Fixes", 40.0), ("Review 2", 51.0), ("Adversary", 60.0), ("Fixes 2", 90.0), ("Review 3", 101.0)]


def test_an_adversary_that_finds_nothing_confirms_the_review_and_has_no_score_itself() -> None:
    run = Run()
    run.cast()
    run.request(5, CODER, write=6000)
    run.review("completion", 10, 20, decision="accept", behavior_surface=SURFACE)
    assert _role(run.view(25), "reviewer")["score"] is None
    run.review("adversary", 20, 30, findings=False)
    view = run.view(35)
    assert _role(view, "reviewer")["score"] == score(1, 0) and (_role(view, "adversary")["score"], _role(view, "adversary")["done"]) == (None, True)
    assert view["perf"]["doing"] == "coder"


def test_a_run_that_ended_without_handing_the_work_over_leaves_its_bugs_open() -> None:
    run = Run()
    run.cast()
    run.request(5, CODER, write=6000)
    run.review("completion", 10, 20, decision="return", issues=2, reason="Empty input crashes.", behavior_surface=SURFACE)
    run.request(25, CODER, read=6000, write=500)
    assert run.view(30)["perf"]["open"] == ["Empty input crashes."]
    given_up = run.view(30, ended=True, accepted=False)
    assert given_up["perf"]["open"] == ["Empty input crashes."] and given_up["early"]["rows"][0]["outcome"] == "open" and given_up["early"]["fixed"] == 0
    assert given_up["perf"]["score"] == score(7, 2)
    done = run.view(30, ended=True, accepted=True)
    assert done["perf"]["open"] == [] and done["perf"]["fixed"] == 1


def test_denied_commands_are_listed_once() -> None:
    run = Run()
    run.cast()
    run.request(1, CODER, write=100)
    run.add(5, "approval.resolved", CODER, {"request": "7", "denied": True, "command": "rm -rf .git", "by": "runtime"})
    run.add(5, "approval.reviewed", CODER, {"request": "7", "decision": "deny", "command": "rm -rf .git"})
    run.add(6, "approval.resolved", CODER, {"request": "8", "denied": False, "command": "ls"})
    view = run.view(10)
    assert view["blocked"] == [{"t": 5.0, "title": "rm -rf .git", "by": "runtime"}] and view["early"]["blocked"] == 1


def test_the_ledger_never_shows_a_zero_for_output_nobody_recorded() -> None:
    """Claude Code reports output once per turn: the turn's whole output stands at its last request."""

    run = Run()
    run.cast()
    run.request(10, CODER, write=4000, turn="one")
    run.request(20, CODER, read=4000, write=500, turn="one")
    run.request(30, CODER, read=4500, write=300, out=900, turn="one")   # the turn ends: 900 for all three requests
    run.request(40, CODER, read=4800, write=200, turn="two")            # a turn still going: no output known yet
    rows = run.view(60, ledger=True)["ledger"][::-1]  # as they happened
    assert [(row["out"], row["outOf"]) for row in rows] == [(None, "request"), (None, "request"), (900, "turn"), (None, "request")]
    # the money is the same as before: the output is counted once, in the turn's last request
    assert [row["weighted"] for row in rows] == [pytest.approx(5000), pytest.approx(1025), pytest.approx(450 + 375 + 4500), pytest.approx(480 + 250)]
    assert run.view(60)["spent"]["out"] == 900
    # Codex names the output of each request itself: nothing to mark
    codex = Run()
    codex.add(0, "thread.bound", CODER, {"bound_role": "coder"})
    codex.add(0, "thread.started", CODER, {"bello_role": "coder", "model": "openai-codex/gpt-5.6", "engine": "codex"})
    codex.add(5, "usage.thread", CODER, {"last": {"input": 7000, "cached_input": 5000, "output": 600}})
    assert [(row["out"], row["outOf"], row["read"], row["fresh"]) for row in codex.view(9, ledger=True)["ledger"]] == [(600, "request", 5000, 2000)]


# --------------------------------------------------------------------------- the whole run, as the map server reads it
def test_the_usage_curve_ends_at_the_totals() -> None:
    run = Run()
    run.cast()
    run.request(10, CODER, write=20000)
    run.tool(12, CODER, 185, item="long", command="make test")
    run.request(200, CODER, read=20000, write=500)
    view = run.view(400)
    assert view["bucket"] == 10 and len(view["series"]) == 40 and view["series"][-1]["t"] == 400
    last = view["series"][-1]
    assert last["cumActual"] == pytest.approx(view["spent"]["weighted"]) and last["cumBaseline"] == pytest.approx(view["saved"]["baseline"])
    assert all(a["cumBaseline"] <= b["cumBaseline"] and a["cumActual"] <= a["cumBaseline"] + 1e-6 for a, b in zip(view["series"], view["series"][1:]))
    # every saver's own curve ends at its total and never falls here; the roles' spend, cell by cell, is what was spent
    assert source(view, "se") > 0 and last["saved"] == pytest.approx({item["id"]: item["v"] for item in view["saved"]["sources"]})
    assert all(a["saved"]["se"] <= b["saved"]["se"] for a, b in zip(view["series"], view["series"][1:])) and view["series"][0]["saved"]["se"] == 0
    assert sum(sum(point["byBand"].values()) for point in view["series"]) == pytest.approx(view["spent"]["weighted"])
    assert [(band["id"], band["n"], band["weighted"]) for band in view["bands"]] == [("coder", 2, pytest.approx(view["spent"]["weighted"]))]


def test_a_saver_whose_cost_comes_before_its_saving_never_shows_a_loss() -> None:
    run = Run()
    run.cast()
    run.request(5, CODER, write=6000, out=200, turn="work")
    run.request(20, TRIAGE, write=3000, out=40, turn="t1")           # the triage is paid first
    run.review("triage", 19, 21, decision="noop", packet_chars=40000)
    run.request(80, TRIAGE, write=3000, out=40, turn="t2")
    run.review("triage", 79, 81, decision="noop", packet_chars=40000)
    view = run.view(100)
    curve = [point["saved"]["triage"] for point in view["series"]]
    assert source(view, "triage") > 0 and curve[-1] == pytest.approx(source(view, "triage"))
    assert min(curve) >= 0 and curve == sorted(curve) and curve[0] == 0, curve


# --------------------------------------------------------------------------- the model mix
def test_a_model_s_price_is_found_under_every_spelling_of_its_name() -> None:
    for name in ("claude-code/claude-sonnet-5-5", "openrouter/anthropic/claude-sonnet-5.5", "claude-sonnet-5-5-20260928", "claude-sonnet-5-5[1m]"):
        assert price_key(name) == "claude-sonnet-5-5", name
    assert price_key("codex/gpt-5.6-luna") == "gpt-5-6-luna" and price_key(None) == ""
    assert all(price_key(name) == name for name in PRICES) and set(LONG_PROMPT) <= set(PRICES)
    million = {"fresh": 10_000, "read": 20_000, "write": 30_000, "out": 1_000, "input": 60_000}
    assert request_cost("claude-sonnet-5-5", million) == pytest.approx((10_000 * 2 + 20_000 * 0.1 + 30_000 * 2.5 + 1_000 * 10) / 1e6)
    assert request_cost("some-model", million) is None and request_cost("", million) is None
    # Anthropic's price page, 2026-12-26: the 5.6 models cost what 5.5 costs, for a prompt of any length.
    long = {"fresh": 300_000, "read": 0, "write": 0, "out": 1_000, "input": 300_000}
    assert request_cost("claude-code/claude-sonnet-5-6", million) == request_cost("claude-sonnet-5-5", million)
    assert request_cost("claude-code/claude-opus-5-6[1m]", million) == pytest.approx((10_000 * 4 + 20_000 * 0.2 + 30_000 * 5 + 1_000 * 20) / 1e6)
    assert request_cost("claude-opus-5-6", long) == pytest.approx((300_000 * 4 + 1_000 * 20) / 1e6)


def test_a_long_prompt_costs_more_but_a_whole_turn_is_not_one_prompt() -> None:
    short = {"fresh": 0, "read": 100_000, "write": 0, "out": 1_000, "input": 100_000}
    long = {"fresh": 1, "read": 100_000, "write": 0, "out": 1_000, "input": 100_001}
    assert request_cost("claude-haiku-5-5", short) == pytest.approx((100_000 * 0.01 + 1_000 * 0.5) / 1e6)
    assert request_cost("claude-haiku-5-5", long) == pytest.approx(5 * (0.1 + 100_000 * 0.01 + 1_000 * 0.5) / 1e6)
    assert request_cost("claude-haiku-5-5", {**long, "wholeTurn": True}) == pytest.approx((0.1 + 100_000 * 0.01 + 1_000 * 0.5) / 1e6)
    gpt = {"fresh": 300_000, "read": 0, "write": 0, "out": 1_000, "input": 300_000}
    assert request_cost("gpt-6.2-sol", gpt) == pytest.approx((300_000 * 2 * 2 + 1_000 * 10 * 1.5) / 1e6)


def test_an_introductory_price_holds_for_the_requests_made_before_its_end() -> None:
    request = {"fresh": 1_000_000, "read": 0, "write": 0, "out": 0, "input": 1_000_000}
    until, _ = INTRODUCTORY["gemini-3-8-flash"]
    assert request_cost("gemini/gemini-3.8-flash", {**request, "t": until - 1}) == pytest.approx(0.75)
    assert request_cost("gemini/gemini-3.8-flash", {**request, "t": until}) == pytest.approx(1.5)
    assert list_price("gemini-3-8-flash", until - 1)[0] == 0.75 and list_price("gemini-3-8-flash")[0] == 1.5 and list_price("nobody") is None


def test_the_model_mix_prices_the_same_tokens_at_the_dearest_model_of_the_run() -> None:
    run = Run()
    run.cast()
    run.thread(CODER, "coder", bound="coder", model="claude-code/claude-sonnet-5-5")
    run.request(10, CODER, write=10_000, out=1_000, turn="a")
    run.request(20, TRIAGE, write=10_000, out=1_000, turn="b")
    view = run.view(60)
    mix = view["mix"]
    sonnet, haiku = (10_000 * 2.5 + 1_000 * 10) / 1e6, (10_000 * 0.125 + 1_000 * 0.5) / 1e6
    assert mix["shown"] and mix["ref"] == "claude-sonnet-5-5" and mix["unpriced"] == [] and mix["budget"] is False
    assert mix["usd"] == pytest.approx(sonnet + haiku) and mix["refUsd"] == pytest.approx(2 * sonnet)
    assert mix["pct"] == pytest.approx(1 - (sonnet + haiku) / (2 * sonnet))
    assert {(row["label"], row["model"]): pytest.approx(row["refUsd"]) for row in mix["rows"]} == {
        ("Coder", "claude-sonnet-5-5"): sonnet, ("Cheap triage", "claude-haiku-5-5"): sonnet}
    assert view["saved"]["baseline"] == pytest.approx(view["spent"]["weighted"] + view["saved"]["weighted"])


def test_what_was_saved_is_one_number_with_the_cheaper_models_in_it() -> None:
    run = Run()
    run.cast()
    run.thread("checker-2", "completion_review", bound="adv_report_controller", model=CHEAP)
    run.request(10, CODER, write=10_000, out=1_000, turn="a")
    run.request(20, TRIAGE, write=2_000, out=40, turn="b")
    run.review("triage", 19, 21, decision="noop", packet_chars=40_000)
    run.request(30, "checker-2", write=10_000, out=1_000, turn="c")
    view = run.view(60)
    dollars = lambda weighted: weighted * view["unit"]  # noqa: E731
    paid = ((10_000 * 2.5 + 1_000 * 10) + (2_000 * 0.125 + 40 * 0.5) + (10_000 * 0.125 + 1_000 * 0.5)) / 1e6
    assert view["unit"] == pytest.approx(UNIT) and dollars(view["spent"]["weighted"]) == pytest.approx(paid)
    # the checker's request on the dearest model, and the review the triage closed (its packet to read, at that model's price)
    models = (10_000 * 2.5 + 1_000 * 10 - 10_000 * 0.125 - 1_000 * 0.5) / 1e6
    triage = (10_000 * 2.5 - 2_000 * 0.125 - 40 * 0.5) / 1e6
    assert dollars(source(view, "models")) == pytest.approx(models), "the triage's own cheaper model is in the triage's saving, not here too"
    assert dollars(source(view, "triage")) == pytest.approx(triage)
    assert dollars(view["saved"]["weighted"]) == pytest.approx(models + triage)
    assert view["saved"]["pct"] == pytest.approx((models + triage) / (paid + models + triage))
    assert view["P"]["w"] == {"fresh": 1.0, "write": 1.25, "read": 0.1, "out": 5.0}
    # the card's chart ends at the same totals, and never shows more paid than it would have been
    assert view["curve"][-1][1:] == pytest.approx([view["spent"]["weighted"], view["saved"]["baseline"]])
    assert all(point[1] <= point[2] for point in view["curve"]) and [point[0] for point in view["curve"]] == sorted(point[0] for point in view["curve"])


def test_the_weights_are_the_dearest_model_s_prices() -> None:
    run = Run()
    run.thread(CODER, "coder", bound="coder", model="claude-code/claude-sonnet-5-5")
    run.request(10, CODER, read=100_000, out=1_000)
    view = run.view(60)
    assert view["P"]["w"] == {"fresh": 1.0, "write": 1.25, "read": 0.05, "out": 5.0} and view["spent"]["weighted"] == pytest.approx(5_000 + 5_000)
    assert "models" not in [item["id"] for item in view["saved"]["sources"]], "one model: nothing is cheaper than it"
    # a model without a price: tokens, weighted as ever, and no dollars
    run.thread(REVIEWER, "completion_review", bound="completion_review", model="openrouter/nobody/new-model")
    run.request(20, REVIEWER, read=1_000)
    view = run.view(60)
    assert view["unit"] is None and view["P"]["w"] == P["w"] and view["spent"]["weighted"] == pytest.approx(10_000 + 5_000 + 100)


def test_the_model_mix_is_silent_with_one_model_or_an_unknown_price() -> None:
    run = Run()
    run.cast()
    run.request(10, CODER, write=10_000, out=1_000, turn="a")
    run.request(20, REVIEWER, write=10_000, out=1_000, turn="b")
    one = run.view(60)["mix"]
    assert one["shown"] is False and one["pct"] == pytest.approx(0) and len(one["rows"]) == 2
    run.thread("other-1", "adversary", bound="adversary", model="openrouter/nobody/new-model")
    run.request(30, "other-1", write=10_000, out=1_000, turn="c")
    unknown = run.view(60)["mix"]
    assert unknown["shown"] is False and unknown["unpriced"] == ["new-model"] and unknown["rows"] == []
    assert Run().view(60)["mix"]["shown"] is False


def test_the_efficient_budget_is_known_by_its_models_and_efforts() -> None:
    def budget(**changed: str) -> bool:
        run = Run()
        for thread, role, bound, effort in ((CODER, "coder", "coder", "xhigh"), (REVIEWER, "completion_review", "completion_review", "xhigh"),
                                            (ADVERSARY, "adversary", "adversary", "xhigh"), (SUPERVISOR, "runtime", None, "high")):
            run.thread(thread, role, bound=bound, model=changed.get("model", "codex/gpt-5.6-luna") if thread == CODER else "codex/gpt-5.6-luna",
                       effort=changed.get("effort", effort) if thread == CODER else effort)
            run.request(10, thread, write=1_000, out=10, turn=thread)
        return run.view(60)["mix"]["budget"]

    assert budget() is True
    assert budget(effort="high") is False and budget(model="codex/gpt-6.2-sol") is False


def test_the_scripted_story_through_the_engine(tmp_path: Path) -> None:
    project, _ = write("activity-story", tmp_path)
    engine = Engine(RunFiles.for_project(project))
    engine.step()
    view = json.loads(engine.stats_view(ledger=True))
    assert view["recorded"] and view["spent"]["requests"] == len(view["ledger"]) > 0
    assert view["saved"]["weighted"] == pytest.approx(sum(item["v"] for item in view["saved"]["sources"]))
    assert view["saved"]["baseline"] == pytest.approx(view["spent"]["weighted"] + view["saved"]["weighted"])
    # the story's catches: the runtime stepped in once, the checker kept two of the adversary's claims
    assert [(row["by"], row["outcome"]) for row in view["early"]["rows"]] == [("supervisor", "fixed"), ("adversary", "fixed"), ("adversary", "fixed")]
    assert [row["title"] for row in view["early"]["rows"]][1:] == ["Header-only input prints no separator row.",
                                                                  "--width 0 is accepted and truncates every cell to nothing."]
    assert view["triage"]["noops"] == 3 and view["se"]["longWaits"] == 2 and view["distiller"]["on"]
    # the same numbers whatever asks: the view is computed once per moment
    assert json.loads(engine.stats_view(ledger=True)) == view
    # a run of an older Bello has no usage to count
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        legacy, sample = write("legacy-codex", tmp_path)
    old = Engine(RunFiles.for_project(legacy), sample_layout=sample)
    old.step()
    assert json.loads(old.stats_view())["recorded"] is False


def test_the_map_server_serves_the_stats_to_its_own_page_only(tmp_path: Path) -> None:
    project, _ = write("activity-story", tmp_path)
    engine = Engine(RunFiles.for_project(project))
    engine.step()
    server = MapServer(engine, port=0)
    server.start()
    try:
        assert call(server, "GET", "/api/stats").status == 401
        cookie = open_session(server)
        assert call(server, "GET", "/api/map", headers={"Cookie": cookie}).header("X-Bello-Stats") == "1"
        reply = call(server, "GET", "/api/stats", headers={"Cookie": cookie})
        assert reply.status == 200 and reply.header("Content-Type").startswith("application/json") and reply.header("Cache-Control") == "no-store"
        assert reply.json()["recorded"] is True and "ledger" not in reply.json()
        assert len(call(server, "GET", "/api/stats?ledger=1", headers={"Cookie": cookie}).json()["ledger"]) > 0
    finally:
        server.stop()
