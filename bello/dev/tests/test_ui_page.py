"""The run-graph page in a real headless browser.

Each test serves a run with the real engine and server, opens the page in Chrome or Chromium
over the DevTools protocol and drives it with real mouse, wheel, touch and key events. Any
JavaScript exception, unhandled rejection, console error or CSP violation fails the test.
Without an installed Chrome, Chromium or Edge, or when it cannot start, the tests are skipped
(``BELLO_TEST_CHROME`` points at a browser explicitly).

The graph is variant D: a row per agent that has acted, named in a column on the left (a
subagent indented under the agent that started it, with a "Subagent 1" tag), its steps evenly
spaced left to right with story captions ("Story") or none ("On hover"). ``geometry()`` hands the
tests what the page laid out; the checks read the drawn page where it matters.

The page draws asynchronously: every check of what it shows waits for it. What changes while
somebody watches moves to its new state (a step fades in, a row makes room, words crossfade), so
the checks measure the settled page: ``geometry()`` lets everything that is on its way arrive first,
and ``settled()`` says that nothing is on its way. The tests of the motion itself (the last section)
record the page at every frame instead.

The pages run on the tests' own clock (``FRAME_CLOCK`` in tests/support/browser.py): each frame the
browser draws is one sixtieth of a second after the one before, however long the machine takes to draw
it, and a replay plays by the same clock. So what moves goes through as many frames, and the run's next
records come at the same point of its way, on a fast machine and on a slow one. The pages never take the
host's motion setting either: they ask for less motion only where a test says so.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from supervisor.ui.engine import Engine
from supervisor.ui.safe_files import RunFiles
from supervisor.ui.server import MapServer
from supervisor.ui.sources import ReplayReader
from tests.support import fanout_run
from tests.support import narration as NS
from tests.support.activity_story import write_run
from tests.support.browser import LESS_MOTION, MOTION, SLOWER, Browser, BrowserUnavailable, find_browser
from tests.support.real_run import CODER, REVIEW_MODEL, WORK, RealRun
from tests.support.scripted_runs import write
from tests.test_ui_graph_builder import finish_queued_run, queued_run

CHROME = find_browser()
pytestmark = pytest.mark.skipif(CHROME is None, reason="no Chrome, Chromium or Edge installed")

PANEL_OPEN = "!document.getElementById('panel').hidden"
PANEL_TITLE = "((document.querySelector('#panel:not([hidden]) h2') || {}).textContent || '')"
PANEL_TEXT = "((document.querySelector('#panel:not([hidden])') || {}).textContent || '')"
SELECTED = "window.__belloMap.graph.sel"
FOLLOW = "window.__belloMap.graph.follow"
NEXT_FRAMES = "new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))"
# The panel keeps what it shows until the next view has loaded: mark it, then wait for the mark to go.
MARK_PANEL = "document.querySelectorAll('#panel > *').forEach((e) => { e.dataset.stale = '1'; }); 0"
PANEL_REDRAWN = "!document.querySelector('#panel > [data-stale]')"
GEO = "window.__belloMap.geometry()"
ROW_NAMES = "window.__belloMap.geometry().rows.map((r) => r.name)"
CAPTIONS = "window.__belloMap.geometry().captions.map((c) => c.lines.join(' '))"
ENDED = "!!(window.__belloMap.graph.story && window.__belloMap.graph.story.ended)"
SETTLED = "window.__belloMap.settled()"
# What is on its way carries a transform, an opacity or a passing class, and loses it when it arrives: on a
# settled page this finds nothing.
ON_THE_WAY = ("[...document.querySelectorAll('#gSvg [transform], #gSvg [style*=\"opacity\"], #gSvg .dGone, #gSvg .dGhost, "
              "#gHeads [style*=\"opacity\"], #gHeads [style*=\"transform\"], #gHeads .gHeadWas, #gHeads .gHeadGhost, "
              "#gTip[style*=\"opacity\"], #termInner .tl.in, #stepper.moving, #stepper [style*=\"transform\"], #stepper .in, "
              ".panel.ghost, #panel .in')].map((e) => e.getAttribute('class') || e.tagName)")
TIP = "(document.getElementById('gTip').hidden ? null : document.getElementById('gTip').textContent)"
# Recorded runs live beside the repository on the maintainer's machine; their layout tests skip elsewhere.
RUNS_ROOT = Path(os.environ.get("BELLO_UI_RUNS", str(Path.home() / "cc-bridge/work/bello-ui")))


def _js(value: object) -> str:
    """A JavaScript (and CSS) string literal; non-ASCII characters such as "…" stay as they are."""

    return json.dumps(value, ensure_ascii=False)


# Every page the tests open lives on this day of the year, whatever day they run on: the mascot wears its hat, and the
# New Year mood can be on, only from November 15 to January 15 (mascot.js HAT_SEASON). A test that needs the hat, or
# needs it off, says so and gets its day (_dated).
TODAY = (7, 1)
_DAYS: dict[Browser, tuple[str, tuple[int, int]]] = {}
# What a replay plays by (serving): the clock of the pages the tests' browser opens, in steps of POLL. The map server's
# engine looks for what is new every POLL of the real time: by the real clock a replay goes a step of POLL each time, a
# message for the page; by the page's clock in steps of POLL of the page's time, so however slowly the machine draws,
# the page gets as many steps of the run's time for each second of its own.
_REPLAY_CLOCK: Callable[[], float] = time.monotonic
POLL = 0.05


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    global _REPLAY_CLOCK
    assert CHROME is not None
    with contextlib.ExitStack() as stack:
        try:
            instance = stack.enter_context(Browser(CHROME))
        except BrowserUnavailable as exc:
            pytest.skip(f"the browser {CHROME} could not start: {exc}")
        clock = instance.frame_clock()
        _REPLAY_CLOCK = lambda: math.floor(clock() / POLL) * POLL  # noqa: E731
        _day(instance, *TODAY)
        try:
            yield instance
        finally:
            _REPLAY_CLOCK = time.monotonic
            _DAYS.pop(instance, None)


def _day(browser: Browser, month: int, day: int) -> None:
    """The pages the browser opens from now on live on this day of this year, at the time of day it is. Only the calendar
    moves (``new Date()``, which is how the page reads the day); the clock (``Date.now()``) runs as it is, as the records
    of a live run do."""

    was = _DAYS.pop(browser, None)
    if was:
        browser.call("Page.removeScriptToEvaluateOnNewDocument", identifier=was[0])
    source = f"""(() => {{ const Real = Date;
        window.Date = class extends Real {{ constructor(...a) {{ if (a.length) super(...a); else {{ const now = new Real(Real.now());
          super(now.getFullYear(), {month - 1}, {day}, now.getHours(), now.getMinutes(), now.getSeconds(), now.getMilliseconds()); }} }} }}; }})();"""
    _DAYS[browser] = (browser.call("Page.addScriptToEvaluateOnNewDocument", source=source)["identifier"], (month, day))


@contextlib.contextmanager
def _dated(browser: Browser, month: int, day: int) -> Iterator[None]:
    """The pages opened meanwhile live on this day (in the hat's season or out of it); then on the tests' day again."""

    was = _DAYS[browser][1]
    _day(browser, month, day)
    try:
        yield
    finally:
        _day(browser, *was)


@contextlib.contextmanager
def serving(project: Path, *, sample: bool = False, until: float | None = None, live: bool = False,
            speed: float = 0, readers: list[ReplayReader] | None = None,
            asker: Callable[[Engine], Any] | None = None) -> Iterator[str]:
    """Serve the run in ``project``; a replay's reader is added to ``readers`` (a test moves its clock); ``asker``
    makes the map's questions (none: an older map that takes no questions)."""

    files = RunFiles.for_project(project)
    replay = None if live else ReplayReader(files, speed=speed, until=until, clock=_REPLAY_CLOCK)
    if replay is not None and readers is not None:
        readers.append(replay)
    engine = Engine(files, replay=replay, poll_seconds=POLL, sample_layout=sample)
    engine.start()
    server = MapServer(engine, port=0, asker=asker(engine) if asker else None)
    server.start()
    try:
        yield server.url
    finally:
        done = threading.Event()

        def nudge() -> None:  # wake each listener's 0.25 s poll at once
            while not done.wait(0.01):
                for address in server.addresses:
                    host, _, port = address.rpartition(":")
                    with contextlib.suppress(OSError):
                        socket.create_connection((host, int(port)), timeout=0.2).close()

        threading.Thread(target=nudge, daemon=True).start()
        try:
            server.stop()
        finally:
            done.set()
            engine.stop()


def _project(kind: str, tmp_path: Path) -> tuple[Path, bool]:
    return write(kind, tmp_path)


READY = ("!window.__belloStale && window.__belloMap && window.__belloMap.graph.geo"
         " && window.__belloMap.graph.geo.nodes.length > 0")


def _goto(browser: Browser, url: str) -> None:
    # Until the new page has replaced the old one, every check would read the old one.
    browser.eval("window.__belloStale = true; 0")
    browser.goto(url)
    browser.wait_for(READY, timeout=20, message="the first steps on the graph")
    browser.wait_for(NEXT_FRAMES)


def _leave(browser: Browser) -> None:
    """The page open before goes, and what it reported with it. A test ends with its page still open on the map server
    it then stops (and one test stops it on purpose): that page asks the dead server again and again, and the refused
    requests it reports belong to no test. Cleared before it is gone, they would come in during the next page's checks."""

    browser.goto("about:blank")
    deadline = time.monotonic() + 10
    while True:
        with contextlib.suppress(RuntimeError):
            if browser.eval("location.href === 'about:blank' && document.readyState === 'complete'"):
                break
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for the page before to go")
        time.sleep(0.03)
    browser.errors.clear()


def _in_rows(url: str) -> str:
    """The link to the view these tests are about: the run in rows, one for each agent. (The page opens as a tree without
    it: tests/test_ui_tree_page.py.)"""

    base, _, frag = url.partition("#")
    return url if "view=" in url else base + ("&" if "?" in base else "?") + "view=rows" + ("#" + frag if frag else "")


@contextlib.contextmanager
def opened(browser: Browser, url: str, *, width: int = 1440, height: int = 900, keep_cookies: bool = False,
           keep_storage: bool = False, holiday: bool | str | None = False) -> Iterator[Browser]:
    url = _in_rows(url)
    # The New Year mood is on in its season: the tests start without it unless they ask for it (True: its full look, or
    # the look named; None: what this viewer keeps, as without a link).
    if "holiday=" not in url and holiday is not None:
        base, _, frag = url.partition("#")
        look = holiday if isinstance(holiday, str) else "full" if holiday else "off"
        url = base + ("&" if "?" in base else "?") + "holiday=" + look + ("#" + frag if frag else "")
    browser.size(width, height)
    if not keep_cookies:
        # The settings cookie is shared by every port on 127.0.0.1: each test starts from the defaults.
        browser.call("Network.clearBrowserCookies")
    if not keep_storage:
        # The captions choice is kept per viewer in localStorage (per address): start from the default too.
        with contextlib.suppress(Exception):
            browser.eval("try { localStorage.removeItem('bello.runMap.captions.v1'); localStorage.removeItem('bello.runMap.mascot.v1'); } catch (e) {} 0")
    _leave(browser)
    _goto(browser, url)
    if not keep_storage:
        browser.eval("try { localStorage.removeItem('bello.runMap.captions.v1'); localStorage.removeItem('bello.runMap.mascot.v1'); } catch (e) {} "
                     "window.__belloMap.settings.set('captions', 'story'); window.__belloMap.settings.set('mascot', true); 0")
    yield browser
    browser.pump()
    assert browser.errors == [], "the page reported errors"


def _reload(page: Browser) -> None:
    # (the page drops the link's ?holiday= from its address once it has opened: it comes back with the New Year mood's look
    # it has, or without the mood, as before; the view in rows stays in its address)
    page.eval("(() => { const look = window.__belloMap.settings.get('holiday'); window.__belloStale = true; "
              "location.replace(location.pathname + '?view=rows&holiday=' + encodeURIComponent(look)); })(); 0")
    page.wait_for(READY, timeout=20, message="the reloaded page")


def _step_sel(step: str) -> str:
    return f"#gSvg g[role=button][data-step={_js(step)}]"


def _node_id(page: Browser, title: str) -> str:
    """The graph step that stands for the row titled ``title`` (the row's own step, its batch, its mark ...)."""

    row = page.wait_for(f"window.__belloMap.findNode({_js(title)})", message=f"the row {title!r}")
    return page.wait_for(f"window.__belloMap.graph.nodeForRow({_js(row)})", message=f"the step of {title!r}")


def _reveal(page: Browser, step: str) -> str:
    page.eval(f"(() => {{ const g = window.__belloMap.graph; g.setFollow(false); g.reveal({_js(step)}); g.render(true); }})(); 0")
    selector = _step_sel(step)
    page.wait_for(f"!!document.querySelector({_js(selector)})", message=f"the step {step!r} drawn")
    page.wait_for(NEXT_FRAMES)
    return selector


def _show(page: Browser, title: str) -> str:
    """Bring the graph step of the row titled ``title`` into view; returns the step's selector."""

    return _reveal(page, _node_id(page, title))


def _hover_step(page: Browser, selector: str) -> None:
    box = page.eval(f"(() => {{ window.__belloMap.geometry(); const r = document.querySelector({_js(selector)} + ' circle, ' + {_js(selector)} + ' rect')"
                    ".getBoundingClientRect(); return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()")
    page.hover(box["x"], box["y"])


def _line_for(page: Browser, title: str) -> str:
    """The terminal line of the row with this title, scrolled into view; returns its selector."""

    node_id = page.wait_for(f"window.__belloMap.findNode({_js(title)})", message=f"the row {title!r}")
    if page.eval("window.__belloMap.term.state") != "expanded":
        page.click("#termSize")
        page.wait_for("document.getElementById('term').dataset.state === 'expanded'", message="the whole terminal")
    page.eval(f"window.__belloMap.term.reveal({_js(node_id)}); 0")
    selector = f"#termInner .tl[data-id={_js(node_id)}]"
    page.wait_for(f"!!document.querySelector({_js(selector)})", message=f"the terminal line {title!r}")
    return selector


def _clock(seconds: float) -> str:
    """The page's elapsed time (fmt.clock): rounded seconds, mm:ss or h:mm:ss."""

    total = max(0, math.floor(seconds + 0.5))  # Math.round, not Python's round half to even
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def _record(page: Browser, sample: str, *, frame: str = "requestAnimationFrame") -> None:
    """Write down ``sample`` (a JavaScript expression; ``time`` in it is the frame's own time) at every frame the
    browser draws, until ``_recorded``. ``frame`` is the function that asks for the next frame."""

    page.eval(f"""(() => {{ const frames = window.__frames = []; window.__recording = true;
        const tick = (time) => {{ if (!window.__recording) return; frames.push({sample}); {frame}(tick); }};
        {frame}(tick); }})(); 0""")


def _recorded(page: Browser) -> list:
    """The frames written down, the last of them drawn after this was asked for: a frame is written before the
    page's own work in it, so it shows what the frame before drew."""

    page.eval(NEXT_FRAMES)
    return page.eval("(() => { window.__recording = false; return window.__frames; })()")


# --------------------------------------------------------------------------------------------- harness

def test_the_harness_fails_on_page_errors_and_unhandled_rejections(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url:
        browser.errors.clear()
        browser.eval("window.__belloStale = true; 0")
        browser.goto(url)
        browser.wait_for("!window.__belloStale && window.__belloMap", message="the page")
        browser.eval("setTimeout(() => { throw new Error('thrown on purpose'); }, 0); "
                     "Promise.reject(new Error('rejected on purpose')); 0")

        def both_reported() -> None:
            browser.pump()
            text = " ".join(browser.errors)
            assert "thrown on purpose" in text and "rejected on purpose" in text, browser.errors

        browser.until(both_reported, message="both errors reported", page_errors_fail=False)
        browser.errors.clear()


# Thirty frames of the page's clock: the time each frame got, what performance.now() said in it, a timer of 100 ms set
# just before the first, and a transition of 300 ms (opacity, linear) that began with them.
CLOCK = """(async () => {
    const box = document.createElement('div'), frames = [], fired = [], fade = [];
    box.style.cssText = 'position: fixed; left: 0; top: 0; width: 10px; height: 10px; opacity: 0; transition: opacity 300ms linear';
    document.body.appendChild(box);
    getComputedStyle(box).opacity;
    const t0 = performance.now();
    setTimeout(() => fired.push(performance.now() - t0), 100);
    box.style.opacity = '1';
    await new Promise((done) => {
      const tick = (time) => {
        frames.push([time, performance.now()]);
        fade.push(+getComputedStyle(box).opacity);
        if (frames.length < 30) requestAnimationFrame(tick); else done();
      };
      requestAnimationFrame(tick);
    });
    box.remove();
    return {frames, fired, fade}; })()"""


def test_the_pages_clock_goes_by_the_frames_drawn_however_slowly_the_machine_draws_them(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(AT_REST, message="the page at rest")
        # whatever the host's own setting, the page asks for no less motion
        assert page.eval("window.matchMedia('(prefers-reduced-motion: no-preference)').matches")
        # the page's main thread twenty times slower
        browser.call("Emulation.setCPUThrottlingRate", rate=20)
        try:
            got = page.eval(CLOCK)
        finally:
            browser.call("Emulation.setCPUThrottlingRate", rate=1)
        times = [time for time, _ in got["frames"]]
        assert all(abs(b - a - 1000 / 60) < 1e-6 for a, b in zip(times, times[1:])), times
        assert all(now == time for time, now in got["frames"]), "a frame's time is the page's time in it"
        # (100 ms are six frames to the dot: which side of it the difference of two such times falls on is a matter of rounding)
        assert len(got["fired"]) == 1 and 100 - 1e-6 <= got["fired"][0] < 100 + 1000 / 60 + 1e-6, got["fired"]
        # the transition: the same way in every frame, from nothing to all of it
        fade = got["fade"]
        steps = [round(b - a, 4) for a, b in zip(fade, fade[1:]) if 0 < b < 1]
        assert fade[0] == 0 and fade[-1] == 1 and len(steps) >= 15, fade
        assert all(abs(step - 1000 / 60 / 300) < 1e-3 for step in steps), fade


# From now on every frame keeps the page's main thread busy for 50 ms of real time (told by Date.now(): the page's own
# time stands meanwhile), as on a machine that draws slowly; until window.__slow is false.
SLOW_FRAMES = """window.__slow = true;
    (function spin() { if (!window.__slow) return; const end = Date.now() + 50; while (Date.now() < end); requestAnimationFrame(spin); })(); 0"""


def test_a_wait_counts_the_pages_own_time_however_slowly_the_machine_draws_frames(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(AT_REST, message="the page at rest")
        page.eval(SLOW_FRAMES)
        try:
            # 0.6 s of the page's time (36 frames) is within a wait of 1 s, though the machine takes about 2 s for it
            began, start = time.monotonic(), page.eval("performance.now()")
            page.wait_for(f"performance.now() >= {start} + 600", timeout=1, message="0.6 s of the page's time")
            assert time.monotonic() - began > 1, "the frames came as slowly as they were made to"
            # and a wait for what does not come still ends: 0.3 s of the page's time later
            began = time.monotonic()
            with pytest.raises(AssertionError, match="timed out waiting for nothing"):
                page.wait_for("false", timeout=0.3, message="nothing")
            assert time.monotonic() - began < 0.3 * SLOWER
        finally:
            page.eval("window.__slow = false; 0")


def test_a_page_left_on_a_map_server_that_is_gone_reports_nothing_into_the_next_page(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST}", message="the run")
    # its server is gone and the page stays: once it knows, it asks the server again every second or two, and here once
    # more just as the next page opens
    _wait_through_errors(browser, f"{STATUS} === 'Connection lost'", timeout=20, message="the page knows its server is gone")
    browser.eval("fetch('/api/facts').catch(() => {}); 0")
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST}", message="the next page, with no errors of the page before")


# --------------------------------------------------------------------------------------------- the graph

ROLE_ORDER = ["runtime", "triage", "completion", "adversary", "checker", "coder", "revision", "subagent"]


@pytest.mark.parametrize("kind", ["activity-story", "legacy-codex"])
def test_the_graph_draws_a_row_per_agent_that_acted_and_the_terminal_lists_every_action(browser: Browser, tmp_path: Path, kind: str) -> None:
    project, sample = _project(kind, tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('statusText').textContent === 'Finished'", message="the finished run")
        assert page.eval(f"!({PANEL_OPEN})"), "nothing selected: no panel"
        geo = page.eval(GEO)
        rows = geo["rows"]
        # Every agent that acted has a row, in a fixed order; the subagents under the coder.
        names = [r["name"] for r in rows]
        assert names[:6] == ["Runtime supervisor", "Cheap triage", "Completion review", "Adversary", "Findings checker", "Coder"], names
        assert [ROLE_ORDER.index(r["role"]) for r in rows] == sorted(ROLE_ORDER.index(r["role"]) for r in rows), names
        subs = [r for r in rows if r["role"] == "subagent"]
        assert len(subs) >= 2 and all(r["depth"] == 1 and r["name"].startswith("Subagent") for r in subs), rows
        heads = page.eval("[...document.querySelectorAll('#gHeads .gHead')].map((h) => [h.dataset.agent,"
                          " h.querySelector('.gHeadText').textContent, h.querySelector('.gHeadState').textContent])")
        assert [h[0] for h in heads] == [r["id"] for r in rows] and all(h[2] for h in heads), heads
        # The rows' lines, the steps and the connectors are drawn.
        facts = page.eval("""(() => ({nodes: document.querySelectorAll('#gSvg .dNode').length, lines: document.querySelectorAll('#gSvg .dLines path').length,
            links: document.querySelectorAll('#gSvg .dLinks path').length, rows: window.__belloMap.model.rows.filter((n) => !['ph', 'gap'].includes(n.h)).length,
            terminal: window.__belloMap.term.lines().filter((n) => !n.note).length}))()""")
        assert facts["nodes"] > 10 and facts["lines"] >= len(rows) and facts["links"] >= 5, facts
        assert facts["terminal"] == facts["rows"], "every row is a line in the terminal"
        # The terminal shows the three latest lines; Show all opens it.
        assert page.eval("document.querySelectorAll('#termInner .tl').length") >= 3
        assert page.eval("document.getElementById('termBody').clientHeight") == 66, "three lines, no sliver of a fourth"
        assert page.eval("document.getElementById('termTotal').textContent") == f"{facts['terminal']} actions"

        # A step opens the details panel on the right; the close button and Escape close it again.
        end = _show(page, page.eval("window.__belloMap.model.endRow().t"))
        end_id = page.eval(f"document.querySelector({_js(end)}).dataset.step")
        width_before = page.eval("document.getElementById('gScroll').clientWidth")
        page.eval(MARK_PANEL)
        page.click(end)
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && !!document.querySelector('#panel .pmeta')", message="the end's details")
        page.wait_for(f"{SELECTED} === {_js(end_id)} && !!document.querySelector('#gSvg .dSel')", message="the end ringed as selected")
        panel = page.eval("(() => { const b = document.getElementById('panel').getBoundingClientRect(); return {w: b.width, right: innerWidth - b.right}; })()")
        assert 380 <= panel["w"] <= 420 and panel["right"] == 0, panel
        page.wait_for(f"document.getElementById('gScroll').clientWidth < {width_before} - 300", message="the graph to make room")
        page.click("#panel .closeBtn")
        page.wait_for(f"!({PANEL_OPEN}) && {SELECTED} === ''", message="the close button to close the panel")
        page.wait_for(f"document.getElementById('gScroll').clientWidth === {width_before}", message="the graph back to full width")
        # A caption opens its step too (picked once nothing moves: words that make room for the mascot glide).
        page.wait_for(AT_REST, message="at rest")
        caption = page.eval("""(() => { const c = [...document.querySelectorAll('#gSvg .dCap')].find((e) => {
            const b = e.getBoundingClientRect(); return b.width > 20 && b.left > 300 && b.right < innerWidth - 60 && b.top > 70 && b.bottom < innerHeight - 200; });
            return c && c.dataset.step; })()""")
        assert caption, "a caption in view"
        page.click(f"#gSvg .dCap[data-step={_js(caption)}] text")
        page.wait_for(f"{PANEL_OPEN} && {SELECTED} === {_js(caption)}", message="a click on a caption opens its step")
        page.key("Escape")
        page.wait_for(f"!({PANEL_OPEN}) && {SELECTED} === ''", message="Escape to close the panel")

        # The keyboard: one step takes Tab, the arrows move to a neighbour, Enter opens it.
        assert page.eval("document.querySelectorAll('#gSvg g[role=button][tabindex=\"0\"]').length") == 1
        page.eval("document.querySelector('#gSvg g[role=button][tabindex=\"0\"]').focus(); 0")
        first = page.eval("document.activeElement.dataset.step")
        earlier = page.eval(f"(() => {{ const g = {GEO}, me = g.nodes.find((n) => n.id === {_js(first)}); return g.nodes.some((n) => n.x < me.x - 0.5); }})()")
        arrow = "ArrowLeft" if earlier else "ArrowRight"
        page.key(arrow)
        page.wait_for(f"!!document.activeElement.dataset.step && document.activeElement.dataset.step !== {_js(first)}",
                      message=f"{arrow} moves to a neighbouring step")
        assert not page.eval(PANEL_OPEN), "moving the focus selects nothing"
        page.key("Enter")
        page.wait_for(PANEL_OPEN, message="Enter opens the focused step")
        page.key("Escape")
        page.wait_for(f"!({PANEL_OPEN})", message="Escape")

        # A name in the left column opens the agent's card.
        page.click("#gHeads .gHead[data-agent='coder']")
        page.wait_for(f"{PANEL_TITLE} === 'Coder' && !!document.querySelector('#panel .grid2')", message="the coder's card")
        page.key("Escape")
        page.wait_for(f"!({PANEL_OPEN})", message="Escape to close the card")


def test_rows_appear_when_their_agent_first_acts(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    # Before the review: no reviewer rows yet (the runtime and triage acted already).
    with serving(project, sample=sample, until=1200) as url, opened(browser, url) as page:
        page.wait_equal("document.getElementById('statusText').textContent", "Paused", message="paused before the review")
        names = page.eval(ROW_NAMES)
        assert names[:3] == ["Runtime supervisor", "Cheap triage", "Coder"] and not {"Completion review", "Adversary", "Findings checker"} & set(names), names
    # Before the runtime steps in: no runtime or triage rows either.
    with serving(project, sample=sample, until=400) as url, opened(browser, url) as page:
        page.wait_equal("document.getElementById('statusText').textContent", "Paused", message="paused early")
        assert page.eval(ROW_NAMES)[0] == "Coder"


def test_hover_shows_a_short_card_title_sentence_agent_and_time(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        split = _show(page, "Spawn 2 subagents")
        step = page.eval(f"document.querySelector({_js(split)}).dataset.step")
        t = page.eval(f"window.__belloMap.story().stepById.get({_js(step)}).t")
        _hover_step(page, split)
        page.wait_for(f"{TIP} !== null", message="the hover card")
        card = page.eval("[...document.querySelectorAll('#gTip > div')].map((d) => [d.className, d.textContent])")
        assert [c[0] for c in card] == ["gTipTitle", "gTipText", "gTipMeta"], card
        assert card[0][1] == "Spawn 2 subagents"
        assert card[1][1].startswith("The coder split the work into two parts") and card[1][1].count(".") == 1, card
        assert card[2][1] == f"Coder · {_clock(t)}", card
        assert not page.eval(PANEL_OPEN), "a hover opens nothing"
        page.hover(5, 5)
        page.wait_for(f"{TIP} === null", message="the card goes when the mouse leaves")
        # In "On hover" mode the card is how a step is read.
        page.eval("window.__belloMap.settings.set('captions', 'hover'); 0")
        page.wait_for(f"{GEO}.hover && document.querySelectorAll('#gSvg .dCap').length === 0", message="no words on the graph")
        test = _show(page, "Run node test/format.test.js")
        _hover_step(page, test)
        page.wait_for(f"({TIP} || '').startsWith('Run node test/format.test.js')", message="the card of an unnamed step")


def test_subagents_sit_under_the_agent_that_started_them_with_a_subagent_tag(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    _describe_story(project, sample=sample)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        heads = "[...document.querySelectorAll('#gHeads .gHead')].map((h) => [h.querySelector('.gHeadText').textContent, (h.querySelector('.gHeadTag') || {}).textContent || '', parseFloat(h.style.paddingLeft), h.classList.contains('sub')])"
        page.wait_for(f"{heads}.some((h) => h[0] === 'Renderer survey')", message="the describer's names")
        shown = {h[0]: h for h in page.eval(heads)}
        # The describer's name, and above it the word itself: "Subagent 1".
        assert shown["Renderer survey"][1] == "Subagent 1" and shown["Width rules"][1] == "Subagent 2", shown
        assert shown["Coder"][1] == "" and not shown["Coder"][3]
        # Indented under the coder; each level of nesting further.
        assert shown["Renderer survey"][2] == shown["Width rules"][2] == shown["Coder"][2] + 10, shown
        # The tag stands above the name, starting where the name starts, at the same place on every subagent row,
        # inside the names' column.
        tags = page.eval("""[...document.querySelectorAll('#gHeads .gHead.sub')].map((h) => {
            const n = h.querySelector('.gHeadText').getBoundingClientRect(), t = h.querySelector('.gHeadTag').getBoundingClientRect();
            return {above: t.bottom <= n.top + 1, dx: Math.round(t.left - n.left), left: Math.round(t.left), right: t.right,
                    column: document.getElementById('gHeads').getBoundingClientRect().right}; })""")
        assert len(tags) == 2 and all(t["above"] and abs(t["dx"]) <= 1 and t["right"] <= t["column"] for t in tags), tags
        assert tags[0]["left"] == tags[1]["left"], tags
        # The hover card and the panel say whose subagent it is.
        start = _show(page, "Width rules starts")
        _hover_step(page, start)
        page.wait_for(f"({TIP} || '').includes('Width rules · subagent of the coder · ')", message="the card says subagent of the coder")
        page.hover(5, 5)
        page.eval(MARK_PANEL)
        page.click(start)
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && document.querySelector('#panel .kindLabel').textContent.startsWith('subagent of the coder')",
                      message="the panel says subagent of the coder")
        agent = page.eval(f"window.__belloMap.story().stepById.get(document.querySelector({_js(start)}).dataset.step).agent")
        page.eval(MARK_PANEL)
        page.click(f"#gHeads .gHead[data-agent={_js(agent)}]")
        page.wait_for(f"{PANEL_REDRAWN} && !!document.querySelector('#panel h2 .ptag') && {PANEL_TITLE}.startsWith('Width rules')", message="the agent card")
        assert page.eval("document.querySelector('#panel h2 .ptag').textContent") == "Subagent 2", "the card's tag says the word"
        assert "Agent · subagent of the coder" in page.eval("document.querySelector('#panel .panelHead').textContent"), "the agent card says whose"
        # Before a subagent has its name, its name is "Subagent 1" already: no tag repeats it.
        page.eval("window.__belloMap.settings.set('narration', false); 0")
        page.wait_for(f"{heads}.filter((h) => h[3]).every((h) => /^Subagent \\d$/.test(h[0]) && h[1] === '')", message="Bello's names, no doubled tag")
        # Nested subagents nest further, and say whose they are (the layout and the names on a made-up run).
        nested = page.wait_for("""Promise.all([import('/static/layout.js'), import('/static/palette.js')]).then(([L, P]) => {
            const a = (id, role, parent, first) => ({id, role, parent, first, acted: true, name: id});
            const agents = [a('coder', 'coder', null, 0), a('s1', 'subagent', 'coder', 1), a('s2', 'subagent', 's1', 2), a('s3', 'subagent', 'coder', 3),
              a('completion', 'completion', null, 5)];
            const rows = L.rowsOf({agents, steps: [], links: [], stepById: new Map()}).map((r) => r.agent.id + ':' + r.depth);
            const model = {agents: new Map(agents.map((x) => [x.id, x])), agentLabel: (x) => ({s1: 'Parser', s2: 'Lexer', s3: 'Printer'})[x.id] || x.id};
            return JSON.stringify({rows, of: ['s1', 's2'].map((id) => P.subagentOf(model, model.agents.get(id))),
              depth: ['s1', 's2'].map((id) => P.depthOf(model, model.agents.get(id)))}); })""", message="the nested layout")
        assert json.loads(nested) == {"rows": ["completion:0", "coder:0", "s1:1", "s2:2", "s3:1"],
                                      "of": ["subagent of the coder", "subagent of Parser"], "depth": [1, 2]}


def test_the_captions_switch_writes_the_story_or_nothing_and_is_kept_per_viewer(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        caps = "document.querySelectorAll('#gSvg .dCap').length"
        pressed = "[...document.querySelectorAll('#gCaps [data-captions]')].map((b) => b.dataset.captions + '=' + b.getAttribute('aria-pressed'))"
        # "Story" by default: the story steps' short words on the graph, without times (the axis has them).
        page.wait_for(f"{caps} > 5", message="captions by default")
        assert page.eval(pressed) == ["story=true", "hover=false"]
        times = page.eval(f"{GEO}.captions.filter((c) => c.time).map((c) => c.time)")
        assert times and all(":" in t for t in times), times
        assert page.eval("document.querySelector('#gCaps .gCapsLabel').textContent") == "Captions"
        # "On hover": no words on the canvas at all.
        page.click("#gCaps [data-captions='hover']")
        page.wait_for(f"{caps} === 0 && {GEO}.hover && {pressed}.join() === 'story=false,hover=true'", message="no words on the graph")
        assert page.eval("[...document.querySelectorAll('#gSvg text')].filter((t) => !t.classList.contains('dRuler')).every((t) => /^(×\\d+|\\d+)$/.test(t.textContent))"), \
            "only the marks' counts and the ruler are text"
        assert page.eval("localStorage.getItem('bello.runMap.captions.v1')") == "hover"
        # Kept for this viewer: after a reload, and in the settings, which offer the same choice.
        _reload(page)
        page.wait_for(f"{caps} === 0 && {pressed}.join() === 'story=false,hover=true'", message="still on hover after a reload")
        page.click("#railSettings")
        page.wait_for("!document.getElementById('settingsPop').hidden", message="the settings")
        assert page.eval("document.querySelector('#settingsPop [data-key=\"captions\"] input[value=\"hover\"]').checked")
        page.click("#settingsPop [data-key='captions'] input[value='story']")
        page.wait_for(f"{caps} > 5 && {pressed}.join() === 'story=true,hover=false'", message="the story again from the settings")
        assert page.eval("localStorage.getItem('bello.runMap.captions.v1')") == "story"
        page.key("Escape")
        # Never in the shared cookie: another viewer of the same address keeps their own.
        cookie = page.eval(SETTINGS_COOKIE)
        assert cookie is None or "captions" not in json.loads(cookie), cookie
        # A stored value that is not one of the two falls back to the story.
        page.eval("localStorage.setItem('bello.runMap.captions.v1', '<b>x</b>'); 0")
        _reload(page)
        page.wait_for(f"{caps} > 5 && window.__belloMap.settings.get('captions') === 'story'", message="an unknown value is the default")


def test_the_rows_fill_the_height_grow_up_to_1_35_and_a_low_window_scrolls(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("legacy-pi", tmp_path)
    rows_and_heads = f"""(() => {{ const g = {GEO}, box = document.getElementById('gScroll');
        return {{k: g.k, ys: g.rows.map((r) => r.y), totalH: g.totalH, area: box.clientHeight, scrolls: box.scrollHeight > box.clientHeight + 1,
          heads: g.rows.map((r) => parseFloat(document.querySelector('#gHeads .gHead[data-agent="' + r.id + '"]').style.top) - r.y)}}; }})()"""
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(ENDED, message="the run")
        big = page.eval(rows_and_heads)
        gaps = [b - a for a, b in zip(big["ys"], big["ys"][1:])]
        # Few agents and a tall area: the rows spread evenly (at most 150 px apart) and everything grows 1.35 times.
        assert big["k"] == pytest.approx(1.35) and all(abs(g - gaps[0]) < 0.01 for g in gaps) and gaps[0] <= 150 + 0.01, big
        assert all(abs(offset) < 0.06 for offset in big["heads"]), "each name stands at its row"
        assert not big["scrolls"]
        # A lower window: laid out again for its height, rows closer, nothing below the normal size.
        page.size(1440, 640)
        page.wait_for(f"{GEO}.rows[{GEO}.rows.length - 1].y < {big['ys'][-1]} - 40", message="a layout for the new height")
        low = page.eval(rows_and_heads)
        assert 1 <= low["k"] < big["k"], low
        assert all(abs(offset) < 0.06 for offset in low["heads"]), low["heads"]
    # A window too low for the rows: the normal size, the smallest gaps, and the area scrolls down.
    with serving(project, sample=sample) as url, opened(browser, url, width=1440, height=430) as page:
        page.wait_for(ENDED, message="the run")
        tight = page.eval(rows_and_heads)
        assert tight["k"] == pytest.approx(1) and tight["scrolls"] and tight["totalH"] > tight["area"], tight
        assert page.eval("document.getElementById('gHeads').classList.contains('tight') || "
                         f"{GEO}.rows.length < 2 || ({GEO}.rows[1].y - {GEO}.rows[0].y) >= 54"), "close rows drop the status lines"


def test_many_agents_take_the_smallest_rows_and_the_area_scrolls_down(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url, height=700) as page:
        page.wait_for(ENDED, message="the run")
        facts = page.eval(f"""(() => {{ const g = {GEO}, box = document.getElementById('gScroll');
            return {{rows: g.rows.length, k: g.k, scrolls: box.scrollHeight > box.clientHeight + 1, gap: g.rows[1].y - g.rows[0].y}}; }})()""")
        assert facts["rows"] == 14 and facts["k"] == pytest.approx(1) and facts["scrolls"], facts
        # Scrolling down moves the names with their rows.
        page.eval("document.getElementById('gScroll').scrollTop = 400; 0")
        page.wait_for(NEXT_FRAMES)
        offsets = page.eval("""(() => { const g = window.__belloMap.geometry(), top = document.getElementById('gRow').getBoundingClientRect().top;
            return g.rows.map((r) => { const h = document.querySelector('#gHeads .gHead[data-agent="' + r.id + '"]').getBoundingClientRect();
              return Math.round((h.top + h.bottom) / 2 - top - r.y); }); })()""")
        assert all(abs(o) <= 1 for o in offsets), offsets


def test_the_stepper_and_what_comes_next_while_the_run_goes(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    steps = "[...document.querySelectorAll('#stepper .step')].map((s) => s.querySelector('.stepLabel').textContent + (s.classList.contains('cur') ? '*' : s.classList.contains('done') ? '+' : ''))"
    with serving(project, sample=sample, until=6 * 60) as url, opened(browser, url) as page:
        page.wait_equal(steps, ["Coding*", "Review", "Adversary", "Follow-up", "Done"], message="coding is the current stage")
        page.wait_equal("document.getElementById('statusText').textContent", "Paused", message="a paused replay")
        # A paused replay draws like the live run: one thin now line with its clock, and a muted "next: …".
        now = page.eval(f"{GEO}.now")
        assert now and now["next"] == "next: Review", now
        drawn = page.eval("""(() => ({line: document.querySelectorAll('#gSvg .dNow').length, clock: (document.querySelector('#gSvg .dNowClock') || {}).textContent,
            next: (document.querySelector('#gSvg .dNext') || {}).textContent}))()""")
        assert drawn == {"line": 1, "clock": "06:00", "next": "next: Review"}, drawn
        # Nothing of what is not there yet: no circles for the stages to come, no stage bands, no moving dots.
        assert page.eval("document.querySelectorAll('#gSvg circle[stroke-dasharray]').length") == 0
        assert page.eval("[...document.querySelectorAll('#gSvg *')].every((e) => !e.getAnimations || e.getAnimations().length === 0)")
    with serving(project, sample=sample, until=27 * 60 + 58) as url, opened(browser, url) as page:
        page.wait_equal("document.getElementById('statusText').textContent", "Paused", message="paused while the checker works")
        assert page.eval(f"{GEO}.now.next") == "next: Follow-up"
    with serving(project, sample=sample, until=30 * 60) as url, opened(browser, url) as page:
        page.wait_equal("document.getElementById('statusText').textContent", "Paused", message="paused in the follow-up")
        assert page.eval(f"{GEO}.now.next") is None and page.eval("document.querySelectorAll('#gSvg .dNext').length") == 0, \
            "only Done is left: nothing next"
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_equal(steps, ["Coding+", "Review+", "Adversary+", "Follow-up+", "Done+"], message="every stage done")
        assert page.eval(f"{GEO}.now") is None and page.eval("document.querySelectorAll('#gSvg .dNow, #gSvg .dNext').length") == 0
    # A review that returned the work says so on the stepper.
    project, sample = _project("legacy-pi", tmp_path / "pi")
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_equal("(document.querySelector('#stepper .stepNote') || {}).textContent", "returned 1×", message="returned 1×")


# --------------------------------------------------------------------------------------------- repetition collapsed

def test_a_compaction_series_is_one_mark_with_its_count_and_the_panel_lists_each(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("legacy-goal", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(ENDED, message="the run")
        marks = page.eval(f"{GEO}.nodes.filter((n) => n.kind === 'compress').map((n) => [n.id, n.count, n.inline && n.inline.text])")
        series = [m for m in marks if m[1] == 5]
        assert len(series) == 1, marks
        mark = series[0][0]
        # The mark is its arrows only: no words on the graph; its hover card still says how many.
        assert page.eval(f"!{GEO}.captions.some((c) => c.id === {_js(mark)})"), "the compression mark has no caption"
        assert page.eval(f"window.__belloMap.story().stepById.get({_js(mark)}).title") == "Context compressed 5 times"
        # The panel: each compression with its tokens before -> after.
        page.eval(MARK_PANEL)
        page.click(_reveal(page, mark))
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && !!document.querySelector('#panel [data-list], #panel .plist')", message="the series' panel")
        items = page.eval("[...document.querySelectorAll('#panel .plist .plistItem .plistText')].map((e) => e.textContent)")
        done = [text for text in items if "→" in text]
        assert len(done) == 5 and all(" → " in text and text.endswith("k") for text in done), items
        assert page.eval("[...document.querySelectorAll('#panel .h3')].map((h) => h.textContent)")[0] == "Each compression: tokens before → after"
        # On hover: the count is all the mark says.
        page.eval("window.__belloMap.closePanel(); window.__belloMap.settings.set('captions', 'hover'); 0")
        page.wait_for(f"{GEO}.nodes.find((n) => n.id === {_js(mark)}).inline.text === '×5'", message="×5 beside the mark")
        assert page.eval(f"[...document.querySelectorAll({_js(_step_sel(mark))} + ' text')].map((t) => t.textContent)") == ["×5"]


def test_a_smart_execution_batch_is_one_step_and_its_commands_are_listed(browser: Browser, tmp_path: Path) -> None:
    run, items = queued_run(tmp_path / "queued")
    finish_queued_run(run, items)
    # The command that waited for a slot finishes too.
    run.at(12).note("item/completed", {"threadId": CODER, "turnId": run.turn, "item": {
        "type": "commandExecution", "command": "python3 tools/check.py part4", "cwd": "/w", "id": items[4],
        "exitCode": 0, "aggregatedOutput": "ok\n", "status": "completed", "durationMs": 3000}}, thread=CODER, turn=run.turn, item=items[4])
    run.at(13)
    with serving(run.project) as url, opened(browser, url) as page:
        page.wait_for(f"{GEO}.nodes.some((n) => n.kind === 'batch')", message="the batch")
        geo = page.eval(GEO)
        batches = [n for n in geo["nodes"] if n["kind"] == "batch"]
        assert len(batches) == 1, batches
        batch = batches[0]["id"]
        # a batch is no story step: no words on the graph; its words are its hover card's and its panel's
        assert not any(c["id"] == batch for c in geo["captions"])
        assert page.eval(f"window.__belloMap.story().stepById.get({_js(batch)}).caption") == "5 commands in parallel · all passed · one waited 3 s"
        # Its commands are not steps of their own: each one's row stands for the batch.
        members = page.eval(f"window.__belloMap.story().stepById.get({_js(batch)}).members.map((m) => m.row)")
        assert len(members) == 5
        assert page.eval(f"{_js(members)}.every((id) => window.__belloMap.graph.nodeForRow(id) === {_js(batch)})")
        assert len([n for n in geo["nodes"] if n["agent"] == "coder"]) == 2, "the task and the batch"
        page.eval(MARK_PANEL)
        page.click(_reveal(page, batch))
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && !!document.querySelector('#panel .spCmds')", message="the batch's panel")
        page.click("#panel .spTab[data-tab='details']")
        listed = page.eval("[...document.querySelectorAll('#panel .spCmd > summary')].map((s) => s.textContent)")
        assert len(listed) == 5 and sum("waited 3 s" in text for text in listed) == 1 and all("worked" in text for text in listed), listed
        assert page.eval("[...document.querySelectorAll('#panel .h3')].map((h) => h.textContent)").count("Commands (5)") == 1
        assert "Side by side" not in page.eval(PANEL_TEXT), "one list of the commands, not two"
        # An opened command line shows its whole command, read from its own record, and opens its own row.
        page.click("#panel .spCmds li:nth-child(2) .spCmd > summary")
        page.wait_for("/^\\$ python3 tools\\/check\\.py part\\d/.test(document.querySelector('#panel .spCmds li:nth-child(2) .spRaw').textContent)",
                      message="the command's whole line")
        page.eval(MARK_PANEL)
        page.click("#panel .spCmds li:nth-child(2) .spCmdOpen")
        page.wait_for(f"{PANEL_REDRAWN} && /^(Re)?run python3 tools\\/check\\.py/i.test({PANEL_TITLE})", message="the command's own details")
    # A recording that ends while one command still runs: that one has no result, and nothing says "all passed".
    unfinished, items = queued_run(tmp_path / "unfinished")
    finish_queued_run(unfinished, items)
    unfinished.at(12)
    with serving(unfinished.project) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('statusText').textContent === 'Recording ends'", message="the end of the recording")
        batch = page.eval(f"{GEO}.nodes.find((n) => n.kind === 'batch').id")
        assert page.eval(f"window.__belloMap.story().stepById.get({_js(batch)}).caption") == \
            "5 commands in parallel · 1 without a result · one waited 3 s"
        page.eval(MARK_PANEL)
        page.click(_reveal(page, batch))
        page.wait_for(f"{PANEL_REDRAWN} && !!document.querySelector('#panel .spCmds')", message="the batch's panel")
        notes = page.eval("[...document.querySelectorAll('#panel .spCmdResult')].map((e) => e.textContent)")
        assert notes == ["worked", "worked", "worked", "worked", "no result"], notes
        assert "all passed" not in page.eval(f"{SUMMARY_TAB}.innerText").lower()


def test_a_distilled_log_stays_off_the_graph_and_activity_marks_open_to_their_actions(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(ENDED, message="the run")
        command = _node_id(page, "Run npm test")
        # The log distiller's saving is kept on the step (for its details), never written on the graph.
        assert page.eval(f"window.__belloMap.story().stepById.get({_js(command)}).distill") == "log 31.2 KB → 4.1 KB"
        tag = page.eval(f"({GEO}.captions.find((c) => c.id === {_js(command)}) || {{}}).tag")
        assert not tag, tag
        words = page.eval("[...document.querySelectorAll('#gSvg text')].map((t) => t.textContent).join(' | ')")
        assert "log " not in words and "KB →" not in words and "B →" not in words, words
        assert page.eval(f"{GEO}.nodes.filter((n) => n.kind === 'distill').length") == 0, "not a step either"
        assert "log distiller" not in (page.eval(f"window.__belloMap.story().stepById.get({_js(command)}).explain") or "").lower()
    project, sample = _project("legacy-codex", tmp_path / "codex")
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(ENDED, message="the run")
        marks = page.eval(f"{GEO}.nodes.filter((n) => n.kind === 'activity').map((n) => [n.id, n.count, n.inline.text])")
        assert marks and all(str(count) == text for _id, count, text in marks), marks
        mark, count, _text = max(marks, key=lambda m: m[1])
        selector = _reveal(page, mark)
        _hover_step(page, selector)
        page.wait_for(f"({TIP} || '').startsWith('{count} actions')", message="the mark's card")
        page.hover(5, 5)
        page.eval(MARK_PANEL)
        page.click(selector)
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && {PANEL_TITLE} === '{count} actions'", message="the mark's actions")
        items = page.eval("[...document.querySelectorAll('#panel .plist .plistItem')].length")
        assert items == count
        assert page.eval("document.querySelector('#panel .h3').textContent") == "What it did here"
        page.eval(MARK_PANEL)
        page.click("#panel .plist .plistItem:first-child .plistText")
        page.wait_for(f"{PANEL_REDRAWN} && {PANEL_TITLE} !== '{count} actions'", message="an action opens its own row")
        # Its terminal line belongs to the mark on the graph.
        row = page.eval("window.__belloMap.state.sel.id")
        assert page.eval(f"window.__belloMap.graph.nodeForRow({_js(row)})") == mark


def test_a_skipped_review_is_a_dashed_amber_node_with_dashed_links(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("legacy-pi", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(ENDED, message="the run")
        skip = page.eval(f"{GEO}.nodes.find((n) => n.kind === 'skip').id")
        ring = page.eval(f"(() => {{ const c = document.querySelector({_js(_step_sel(skip))} + ' circle'); return [c.getAttribute('stroke'), c.getAttribute('stroke-dasharray')]; }})()")
        assert ring[0] == "#FFC266" and ring[1], ring
        links = page.eval(f"{GEO}.connectors.filter((c) => c.from === {_js(skip)} || c.to === {_js(skip)}).map((c) => c.d)")
        assert links, "the skipped review has its links"
        dashed = page.eval(f"""[...document.querySelectorAll('#gSvg .dLinks path')].filter((p) => {_js(links)}.includes(p.getAttribute('d')))
            .map((p) => !!p.getAttribute('stroke-dasharray'))""")
        assert dashed and all(dashed), dashed
        # The end: a ring with a check, green when the run completed.
        end = page.eval(f"{GEO}.nodes.find((n) => n.kind === 'end').id")
        assert page.eval(f"document.querySelector({_js(_step_sel(end))} + ' circle').getAttribute('stroke')") == "#63DB98"


def test_the_end_says_how_the_run_ended(browser: Browser, tmp_path: Path) -> None:
    """Green with a check when it completed; otherwise the colour, the icon and the words Bello's builder gave the end."""
    for status, color, icon in (("escalated", "#FFC266", "error"), ("provider_failure", "#FF8E9C", "error")):
        run = RealRun(tmp_path / status)
        run.at(2).note("turn/started", {"threadId": CODER, "turn": {"id": run.turn, "status": "inProgress"}}, thread=CODER, turn=run.turn)
        run.at(4).command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nFAILED (failures=1)", exit_code=1, took=0.2)
        run.at(8).finish(status, "the coder could not make the tests pass")
        with serving(run.project) as url, opened(browser, url) as page:
            page.wait_for(f"{GEO}.nodes.some((n) => n.kind === 'end')", message=f"the end of the {status} run")
            facts = page.eval(f"""(() => {{ const g = {GEO}, end = g.nodes.find((n) => n.kind === 'end'), m = window.__belloMap.model;
                return {{words: g.captions.find((c) => c.id === end.id).lines.join(' '), title: m.title(m.endRow()), icon: window.__belloMap.story().stepById.get(end.id).icon,
                  stroke: document.querySelector({_js(_step_sel("@"))}.replace('"@"', JSON.stringify(end.id)) + ' circle').getAttribute('stroke')}}; }})()""")
            assert facts["words"] == facts["title"] and "running" not in facts["words"] and facts["words"] != "The run is complete", facts
            assert facts["stroke"] == color and facts["icon"] == icon, facts


def test_a_completed_run_whose_end_title_says_more_keeps_those_words_in_its_caption(browser: Browser, tmp_path: Path) -> None:
    run = RealRun(tmp_path / "budget")
    run.at(2).note("turn/started", {"threadId": CODER, "turn": {"id": run.turn, "status": "inProgress"}}, thread=CODER, turn=run.turn)
    run.at(4).command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK", exit_code=0, took=0.2)
    run.at(8).finish("complete", "completed normally")
    with serving(run.project) as url, opened(browser, url) as page:
        page.wait_for(f"{GEO}.nodes.some((n) => n.kind === 'end')", message="the end of the run")
        facts = page.eval(f"""(() => {{ const g = {GEO}, end = g.nodes.find((n) => n.kind === 'end'), m = window.__belloMap.model;
            return {{words: g.captions.find((c) => c.id === end.id).lines.join(' '), title: m.title(m.endRow())}}; }})()""")
        # Bello's "Done: review budget used up" says why it ended: the caption keeps it, not "The run is complete"
        assert facts["title"].startswith("Done: review budget used up"), facts
        assert facts["words"] == "R" + facts["title"][len("Done: r"):], facts


def test_none_of_the_old_decorations_are_drawn(browser: Browser, tmp_path: Path) -> None:
    """No glow, pulse, stripes, strands with command words, travelling dots, context bands, NNFC rings,
    triage ticks, wake checks, coming-next circles or stage bands."""
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=1160, speed=4) as url, opened(browser, url) as page:
        page.click("#replayPlay")
        page.wait_for("document.getElementById('statusText').textContent === 'Running'", message="playing")
        page.wait_for("new Promise((d) => setTimeout(() => d(true), 600))")
        facts = page.eval("""(() => ({filters: document.querySelectorAll('#gSvg filter, #gSvg [filter], #gSvg linearGradient, #gSvg pattern, #gSvg animate, #gSvg animateMotion').length,
            animated: [...document.querySelectorAll('#gCanvas *')].filter((e) => e.getAnimations && e.getAnimations().length).length,
            old: document.querySelectorAll('.gBandsLayer, .gRuler, .gGhost, .gStrand, .gTaper, .gGlow, .gRing, .gPulse, .gFlow, .gTick, .gStage, .gLayer').length,
            triage: window.__belloMap.geometry().nodes.filter((n) => n.agent === 'triage').length,
            escalations: window.__belloMap.story().steps.filter((s) => s.agent === 'triage' && !s.hidden).length}))()""")
        assert facts["filters"] == 0 and facts["animated"] == 0 and facts["old"] == 0, facts
        assert facts["triage"] == facts["escalations"] == 1, "triage draws only when it wakes the runtime"


# --------------------------------------------------------------------------------------------- reviewers and running checks

def _reviewed_run(project: Path, *, finish: bool = True) -> tuple[RealRun, Callable[[], None]]:
    """A coder that says ready, then a completion review whose reviewer reads, runs commands and writes messages
    in its own thread. Returns the run and what writes the review's answer, verdict (accept) and the run's end;
    with ``finish`` that is written at once."""
    run = RealRun(project)
    run.at(2).note("turn/started", {"threadId": CODER, "turn": {"id": run.turn, "status": "inProgress"}}, thread=CODER, turn=run.turn)
    run.at(4).command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK", took=0.2)
    run.at(8).ready()
    run.at(9)
    run.wakes += 10
    wake = run.seq + run.wakes
    thread = f"c0c0{wake:04d}-0000-4000-8000-000000000002"
    summary = "Coder provided exact readiness marker; running configured final reviews."
    run.activity.review("started", "completion", wake=wake, seq=run.seq, model=REVIEW_MODEL, attempt=1, summary=summary)
    run.activity.bind("completion_review", thread)
    run.thread(thread, model=REVIEW_MODEL, effort="low", role="completion_review")
    run.at(10).message("I'll read the spec, then run the suite.", thread=thread)
    run.at(11).item({"type": "fileRead", "tool": "read", "paths": [f"{WORK}/SPEC.md"], "status": "completed"}, thread=thread)
    run.at(12).command("git status --short", output="", thread=thread, took=0.4)
    run.at(14).command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK", thread=thread, took=2)

    def answer() -> None:
        run.at(20).message("Accepting: the suite passes and the task is done.", thread=thread)
        run.wake("completion_review", thread, {"decision": "accept", "reason": "Tests pass."}, {"current_summary": summary}, wake=wake)
        run.activity.review("finished", "completion", wake=wake, seq=run.seq, model=REVIEW_MODEL, attempt=1, summary=summary,
                            decision="accept", reason="Tests pass.", status="decision", latency_ms=11000)
        run.log({"type": "completion_review_anchor", "decision": "accept", "wake_sequence": wake, "reason": "Tests pass.",
                 "packet_mode": "full", "changed_files": [], "validation_ids": []})
        run.at(22).finish("complete", "accepted by completion_review: done", accepted=True)

    if finish:
        answer()
    return run, answer


TERMINAL = "window.__belloMap.term.lines().filter((n) => !n.note).map((n) => [window.__belloMap.term.titleOf(n), n.a, n.rv || ''])"


def test_the_terminal_lists_the_reviewers_own_reads_commands_and_messages(browser: Browser, tmp_path: Path) -> None:
    run, _answer = _reviewed_run(tmp_path / "reviewed")
    with serving(run.project) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('statusText').textContent === 'Finished'", message="the finished run")
        lines = page.eval(TERMINAL)
        review = page.eval("window.__belloMap.findNode('Completion review: accept')")
        own = [title for title, _agent, rv in lines if rv == review]
        # Under the reviewer's name, between its check's start and its verdict: what it read, ran and said.
        assert own == ["I'll read the spec, then run the suite.", "Read SPEC.md", "Run git status", "Run python3 -m unittest"], lines
        line = _line_for(page, "Run git status")
        assert page.eval(f"document.querySelector({_js(line)} + ' .tlAgent').textContent") == "Completion review"
        assert page.eval(f"document.querySelector({_js(line)} + ' .tlTitle').classList.contains('muted')"), "a reviewer's own action is quieter"
        # Its last message is its answer: the check's own line says it, so it is not a line of its own.
        assert "Accepting: the suite passes and the task is done." not in [title for title, _a, _rv in lines]
        assert any(title.startswith("Completion review: accept") for title, _a, _rv in lines)
        # Search finds them, and a click goes to the review on the graph.
        page.click("#termSearch")
        page.type("git status")
        page.wait_for("document.getElementById('termCount').textContent === '1 line'", message="the reviewer's command found")
        page.key("Enter")
        page.wait_for(f"{PANEL_TITLE} === 'Run git status' && {SELECTED} === window.__belloMap.graph.nodeForRow({_js(review)})",
                      message="its details, and the review selected on the graph")
        # The review keeps them in its own details too.
        page.eval(MARK_PANEL)
        page.click(_reveal(page, page.eval(f"window.__belloMap.graph.nodeForRow({_js(review)})")))
        page.wait_for(f"{PANEL_REDRAWN} && {PANEL_TITLE}.startsWith('Completion review')", message="the review's details")
        assert "git status" in page.eval(PANEL_TEXT)


REMINDER = "Bello's reminder: finish with the readiness marker or continue"


def test_bellos_readiness_reminder_is_a_named_message_to_the_coder(browser: Browser, tmp_path: Path) -> None:
    from supervisor.controller import NO_MARKER_TURN_END_NUDGE

    reason = "coder turn ended without the readiness marker; sent one reminder"
    run = RealRun(tmp_path / "reminded")
    run.at(5).write("textkit/slug.py")
    run.at(8).note("turn/completed", {"threadId": run.coder, "turnId": run.turn, "turn": {"id": run.turn, "status": "completed"}},
                   thread=run.coder, turn=run.turn)
    # completion.py: the delivery, the log row and the event of Bello's one reminder.
    run.at(13).deliver(NO_MARKER_TURN_END_NUDGE)
    run.log({"type": "no_marker_nudge", "sequence": run.seq, "reason": reason, "nudge_count": 1})
    run.event("completion/no_marker_nudge", reason=reason)
    run.at(16).write("textkit/test_slug.py")
    run.at(20).ready()
    run.at(24).completion_review("accept")
    run.at(30).finish("complete", "accepted by completion_review: done", accepted=True)
    with serving(run.project) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('statusText').textContent === 'Finished'", message="the finished run")
        lines = page.eval(TERMINAL)
        # One line under the coder's name, as Bello's other messages to the coder: not an event the map does not know.
        assert [line for line in lines if "remind" in line[0].lower() or "no_marker" in line[0]] == [[REMINDER, "coder", ""]], lines
        assert page.eval("window.__belloMap.model.rows.filter((r) => r.k === 'unknown').length") == 0
        line = _line_for(page, REMINDER)
        assert page.eval(f"[...document.querySelector({_js(line)}).children].map((e) => e.textContent)")[1:4] == ["Coder", "", REMINDER]
        page.eval(MARK_PANEL)
        page.click(line)
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && {PANEL_TITLE} === {_js(REMINDER)}", message="the reminder's details")
        text = page.eval(PANEL_TEXT)
        # In Bello's words, with the message itself; it is not a subagent reporting back.
        assert "Bello reminded the coder once after a turn that ended without the readiness marker" in text, text
        assert NO_MARKER_TURN_END_NUDGE in text and "subagent" not in text, text


def _assert_only_checking(page: Browser) -> None:
    """The completion review runs: the graph, the terminal, the card and the panel say only that it checks."""
    page.wait_for(f"{GEO}.rows.some((r) => r.role === 'completion')", message="the review's row")
    review_row = page.eval("window.__belloMap.model.rows.find((r) => r.k === 'review').id")
    step = page.eval(f"window.__belloMap.graph.nodeForRow({_js(review_row)})")
    graph_words = page.eval(f"[{CAPTIONS}.join(' | '), [...document.querySelectorAll('#gHeads .gHead')].map((h) => h.textContent).join(' | ')]")
    assert "The completion review is checking…" in graph_words[0] and "Completion reviewchecking" in graph_words[1], graph_words
    assert not any(word in " ".join(graph_words).lower() for word in ("accept", "sent back", "passed")), graph_words
    # The step is a hollow ring: no outcome icon, no outcome colour.
    assert page.eval(f"document.querySelectorAll({_js(_step_sel(step))} + ' svg').length") == 0
    line = _line_for(page, page.eval(f"window.__belloMap.model.title(window.__belloMap.model.byId.get({_js(review_row)}))"))
    assert page.eval(f"[...document.querySelectorAll({_js(line)} + ' .tlTitle, ' + {_js(line)} + ' .tlPill')].map((e) => e.textContent)") == \
        ["Completion review: checking…", "running"]
    selector = _reveal(page, step)
    _hover_step(page, selector)
    page.wait_for(f"({TIP} || '').startsWith('The completion review is checking…')", message="the card says it checks")
    assert "accept" not in page.eval(TIP).lower()
    page.hover(5, 5)
    page.eval(MARK_PANEL)
    page.click(selector)
    page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && {PANEL_TITLE} === 'Completion review: checking…'", message="the panel says it checks")
    text = page.eval(PANEL_TEXT)
    assert "running" in text and "accept" not in text.lower() and "Tests pass" not in text, text
    page.key("Escape")


def test_a_running_check_never_shows_its_outcome_early_in_a_replay(browser: Browser, tmp_path: Path) -> None:
    run, _answer = _reviewed_run(tmp_path / "replayed")
    with serving(run.project, until=16) as url, opened(browser, url) as page:
        page.wait_equal("document.getElementById('statusText').textContent", "Paused", message="paused inside the review")
        _assert_only_checking(page)
        # Played on, the verdict arrives with its record.
        page.click("#replayPlay")
        page.wait_for(f"{CAPTIONS}.some((c) => c.startsWith('The completion review accepts'))", timeout=20, message="the verdict, once recorded")
    # The whole recording at once: the review accepted.
    with serving(run.project) as url, opened(browser, url) as page:
        page.wait_for(f"{CAPTIONS}.some((c) => c.startsWith('The completion review accepts'))", message="the verdict")


def test_a_running_check_never_shows_its_outcome_early_in_a_live_run(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "live"
    _run, answer = _reviewed_run(project, finish=False)
    with serving(project, live=True) as url, opened(browser, url) as page:
        page.wait_equal("document.getElementById('statusText').textContent", "Running", message="a live run")
        _assert_only_checking(page)
        answer()
        page.wait_for(f"{CAPTIONS}.some((c) => c.startsWith('The completion review accepts'))", timeout=15, message="the verdict, once recorded")
        page.wait_for("document.getElementById('statusText').textContent === 'Finished'", timeout=15, message="the end")


# --------------------------------------------------------------------------------------------- long runs: Follow and Fit

def _view(page: Browser) -> dict:
    return page.eval(f"""(() => {{ const g = {GEO}, box = document.getElementById('gScroll');
        return {{left: box.scrollLeft, view: box.clientWidth - g.headWidth, svgW: g.svgW, k: g.k, now: g.now && g.now.x,
          end: (g.nodes.find((n) => n.kind === 'end') || {{}}).x, follow: window.__belloMap.graph.follow}}; }})()""")


def test_follow_keeps_now_in_view_on_a_run_wider_than_the_screen_until_a_pan(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    # The finished run: wider than the screen at the normal size, it opens on its end.
    with serving(project, sample=sample) as url, opened(browser, url, width=NARROW) as page:
        page.wait_for(ENDED, message="the run")
        page.wait_for(f"{FOLLOW} && document.getElementById('gScroll').scrollLeft > 100", message="following to the end")
        view = _view(page)
        assert view["svgW"] > view["view"] + 200 and view["k"] == pytest.approx(1), "wider than the screen, nothing smaller than normal"
        _assert_end_in_view(page)
    # Played: now stays in view while it moves (the run gets wider than the screen from about 3 minutes on).
    with serving(project, sample=sample, until=150, speed=3) as url, opened(browser, url, width=NARROW) as page:
        page.wait_for(f"{FOLLOW} && document.getElementById('gFollow').getAttribute('aria-pressed') === 'true'", message="following on open")
        page.click("#replayPlay")
        page.wait_for("document.getElementById('statusText').textContent === 'Running'", message="playing")
        in_view = f"""(() => {{ const g = {GEO}, box = document.getElementById('gScroll'), view = box.clientWidth - g.headWidth;
            return !!g.now && g.now.x >= box.scrollLeft && g.now.x <= box.scrollLeft + view; }})()"""
        page.wait_for(f"{in_view} && document.getElementById('gScroll').scrollLeft > 0", timeout=30, message="now in view, the view moved on")
        box = page.rect("#gScroll")
        page.wheel(box["x"], box["y"], -400)
        page.wait_for(f"!{FOLLOW} && document.getElementById('gFollow').getAttribute('aria-pressed') === 'false'", message="a wheel turns Follow off")
        parked = page.wait_still("document.getElementById('gScroll').scrollLeft", message="the view to stay where it was put")
        page.wait_for("new Promise((d) => setTimeout(() => d(true), 1500))")
        assert abs(page.eval("document.getElementById('gScroll').scrollLeft") - parked) < 2, "it no longer follows"
        page.click("#gFollow")
        page.wait_for(f"{FOLLOW} && {in_view}", timeout=10, message="Follow brings now back")
        # Dragging pans, and turns Follow off too.
        page.drag_to(box["x"] + 200, box["y"] - 100, box["x"] + 500, box["y"] - 100)
        page.wait_for(f"!{FOLLOW}", message="a drag turns Follow off")


def test_follow_stays_on_when_the_pages_own_scroll_arrives_late(browser: Browser, tmp_path: Path) -> None:
    """A slow frame (a big redraw, a busy or recorded browser) delivers the page's own scroll event late: that is
    no person's scroll, so Follow stays on. A scroll to another place from outside turns it off."""
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, until=240) as url, opened(browser, url, width=NARROW) as page:
        page.wait_for(f"{FOLLOW} && document.getElementById('gScroll').scrollLeft > 150", message="following a run wider than the view")
        page.wait_for(NEXT_FRAMES)
        # The page scrolls itself, then the main thread is blocked for 400 ms before the next frame (which the page's
        # clock, going by the frames, is told is late).
        moved = page.eval("""(() => { const g = window.__belloMap.graph, box = document.getElementById('gScroll'), before = box.scrollLeft;
            g.setScroll(before - 120);
            window.__frameClock.late(400);
            const until = Date.now() + 400; while (Date.now() < until) { /* the main thread is blocked */ }
            return box.scrollLeft !== before; })()""")
        assert moved
        for _ in range(4):
            page.wait_for(NEXT_FRAMES)
        page.wait_for("new Promise((d) => setTimeout(() => d(true), 300))")
        page.wait_for(NEXT_FRAMES)
        assert page.eval(FOLLOW), "Follow turned itself off after the page's own scroll"
        assert page.eval("document.getElementById('gFollow').getAttribute('aria-pressed')") == "true"
        # The canvas gets narrower: the browser pulls the scroll back, which is no person's scroll either.
        clamped = page.eval("""(() => { const box = document.getElementById('gScroll'), row = document.getElementById('gRow'), canvas = document.getElementById('gCanvas');
            const before = box.scrollLeft, width = parseFloat(canvas.style.width) - (before + 50);
            canvas.style.width = width + 'px'; row.style.width = (parseFloat(row.style.width) - (before + 50)) + 'px';
            document.getElementById('gSvg').setAttribute('width', Math.max(0, width));
            return box.scrollLeft < before; })()""")
        assert clamped
        page.wait_for(NEXT_FRAMES)
        page.wait_for(NEXT_FRAMES)
        assert page.eval(FOLLOW), "Follow turned itself off when the canvas got narrower"
        # Someone else moves the view to another place: Follow is off.
        page.eval("window.__belloMap.graph.render(true); 0")
        page.wait_for(f"{FOLLOW} && document.getElementById('gScroll').scrollLeft > 100", message="following again at full width")
        page.wait_for(NEXT_FRAMES)
        page.eval("(() => { const box = document.getElementById('gScroll'); box.scrollLeft = Math.max(0, box.scrollLeft - 80); })(); 0")
        page.wait_for(NEXT_FRAMES)
        page.wait_for(f"!{FOLLOW} && document.getElementById('gFollow').getAttribute('aria-pressed') === 'false'",
                      message="a scroll from outside turns Follow off")


def test_fit_lays_the_whole_run_into_the_width_and_0_switches_it(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url, width=NARROW) as page:
        page.wait_for(ENDED, message="the run")
        normal = _view(page)
        assert normal["svgW"] > normal["view"]
        page.click("#gFit")
        page.wait_for(f"{GEO}.fit && document.getElementById('gFit').getAttribute('aria-pressed') === 'true'", message="fit")
        fit = page.eval(f"(() => {{ const g = {GEO}, box = document.getElementById('gScroll'); return {{svgW: g.svgW, view: box.clientWidth - g.headWidth,"
                        " left: box.scrollLeft, captions: g.captions.length, last: Math.max(...g.nodes.map((n) => n.x + n.r))}; })()")
        assert fit["svgW"] <= fit["view"] + 1 and fit["left"] == 0 and fit["captions"] == 0 and fit["last"] <= fit["view"], fit
        # The 0 key switches back to the normal size, and Follow puts the end in view again.
        page.eval("document.getElementById('gScroll').focus(); 0")
        page.key("0")
        page.wait_for(f"!{GEO}.fit && {GEO}.captions.length > 0", message="the normal size again")
        _assert_end_in_view(page)


# --------------------------------------------------------------------------------------------- the layout on every run

def _layout_runs(tmp_path: Path) -> list[tuple[str, Path, bool]]:
    runs = []
    for kind in ("activity-story", "fanout", "legacy-codex", "legacy-goal", "legacy-pi"):
        project, sample = _project(kind, tmp_path / kind)
        runs.append((kind, project, sample))
    for name in ("map-demo", "map-demo2", "map-demo3", "claude-run", "codex-run", "codex-run2", "codex-run3", "graph-demo", "graph-demo2"):
        folder = RUNS_ROOT / "realruns" / name
        if (folder / ".supervisor").is_dir():
            runs.append((name, folder, False))
    for name in ("claude-goal-nnfc", "codex-mixed-2048", "pi-openrouter-review"):
        folder = RUNS_ROOT / "samples" / name
        if (folder / ".supervisor").is_dir():
            runs.append((name, folder, True))
    return runs


def _overlap(a: dict, b: dict) -> bool:
    return a["x0"] < b["x1"] - 0.5 and b["x0"] < a["x1"] - 0.5 and a["y0"] < b["y1"] - 0.5 and b["y0"] < a["y1"] - 0.5


def _node_box(n: dict) -> dict:
    right = n["inline"]["x1"] if n["inline"] and n["inline"]["text"] else n["x"] + n["r"]
    return {"x0": n["x"] - n["r"], "x1": right, "y0": n["y"] - n["r"], "y1": n["y"] + n["r"]}


def _connector_boxes(c: dict) -> list[dict]:
    boxes = []
    if c["vx"] is not None:
        boxes.append({"x0": c["vx"] - 1, "x1": c["vx"] + 1, "y0": c["vy0"], "y1": c["vy1"]})
    if c["hx1"] - c["hx0"] > 0.5:
        boxes.append({"x0": c["hx0"], "x1": c["hx1"], "y0": c["hy"] - 1, "y1": c["hy"] + 1})
    return boxes


def _layout_problems(geo: dict) -> list:
    problems: list = []
    nodes, captions, connectors = geo["nodes"], geo["captions"], geo["connectors"]
    if geo["k"] < 1 - 1e-9:
        problems.append(("smaller than the normal size", geo["k"]))
    # Captions: never over another caption, a step (its count included) or a connector.
    for i, a in enumerate(captions):
        for b in captions[i + 1:]:
            if _overlap(a, b):
                problems.append(("caption over caption", a["id"], b["id"]))
        for n in nodes:
            if n["id"] != a["id"] and _overlap(a, _node_box(n)):
                problems.append(("caption over step", a["id"], n["id"]))
        for c in connectors:
            if any(_overlap(a, box) for box in _connector_boxes(c)):
                problems.append(("caption over connector", a["id"], c["from"], c["to"]))
    # A mark's count never runs into the next step of its row.
    for i, a in enumerate(nodes):
        for b in nodes[i + 1:]:
            if a["row"] == b["row"] and _overlap(_node_box(a), _node_box(b)):
                problems.append(("step over step", a["id"], b["id"]))
    # Time runs left to right: columns in time order, a later step never left of an earlier one.
    cols = geo["cols"]
    if any(b["t0"] < a["t0"] or b["x"] <= a["x"] for a, b in zip(cols, cols[1:])):
        problems.append("columns out of time order")
    ordered = sorted(nodes, key=lambda n: n["t"])
    problems.extend(("a later step left of an earlier one", a["id"], b["id"]) for a, b in zip(ordered, ordered[1:])
                    if b["t"] > a["t"] + 1e-6 and b["x"] < a["x"] - 1e-6)
    # Steps of different agents at the same moment share a column, unless a connector between them or through
    # one's row keeps them apart.
    by_id = {n["id"]: n for n in nodes}
    touching: dict[str, list[dict]] = {}
    for c in connectors:
        for end in (c["from"], c["to"]):
            touching.setdefault(end, []).append(c)

    def kept_apart(a: dict, b: dict) -> bool:
        for one, other in ((a, b), (b, a)):
            for c in touching.get(one["id"], []):
                if {c["from"], c["to"]} == {a["id"], b["id"]} or other["y"] in (c["vy0"], c["vy1"]):
                    return True
                if c["vx"] is not None and abs(c["vx"] - one["x"]) < 0.5 and c["vy0"] - 0.5 < other["y"] < c["vy1"] + 0.5:
                    return True
        return False

    for i, a in enumerate(nodes):
        for b in nodes[i + 1:]:
            if a["row"] != b["row"] and abs(a["t"] - b["t"]) <= 0.005 and abs(a["x"] - b["x"]) > 0.5 and not kept_apart(a, b):
                problems.append(("same moment, different columns", a["id"], b["id"]))
    # The time ruler shows true times: the moment its column starts, as the terminal writes it.
    for mark in geo["ruler"]:
        col = next((c for c in cols if abs(c["x"] - mark["x"]) < 0.01), None)
        first = min((by_id[s]["t"] for s in col["steps"] if s in by_id), default=None) if col else None
        if col is None or first is None or abs(first - mark["t"]) > 1e-6 or mark["text"] != _clock(mark["t"]):
            problems.append(("ruler", mark))
    return problems


def test_the_layout_keeps_captions_clear_columns_shared_and_times_true_on_every_run(browser: Browser, tmp_path: Path) -> None:
    """At 1440×900, with story captions and on hover: no caption over a caption, a step or a connector; steps of
    different agents at the same moment in one column; the ruler at true times; nothing below the normal size."""
    checked = []
    for name, project, sample in _layout_runs(tmp_path):
        with serving(project, sample=sample) as url, opened(browser, url) as page:
            page.wait_for(f"window.__belloMap.model.rows.length > 0 && {ENDED} || window.__belloMap.model.run.status", timeout=30,
                          message=f"{name} loaded")
            page.wait_for(NEXT_FRAMES)
            for mode in ("story", "hover"):
                page.eval(f"window.__belloMap.settings.set('captions', {_js(mode)}); 0")
                page.wait_for(f"{GEO}.hover === {_js(mode == 'hover')}", message=f"{name} {mode}")
                # The settled page is measured: nothing is on its way, and nothing still carries what moved it.
                page.wait_for(SETTLED, message=f"{name} {mode} settled")
                assert page.eval(ON_THE_WAY) == [], (name, mode, "something is still on its way")
                geo = page.eval(GEO)
                if mode == "hover":
                    assert geo["captions"] == [], (name, "no words on the canvas on hover")
                else:
                    assert geo["captions"], (name, "captions in story mode")
                problems = _layout_problems(geo)
                assert problems == [], (name, mode, problems[:8])
                # The drawn ruler is the laid-out one.
                drawn = page.eval("[...document.querySelectorAll('#gSvg text.dRuler')].map((t) => [t.textContent, +t.getAttribute('x')])")
                assert [d[0] for d in drawn] == [m["text"] for m in geo["ruler"]], (name, mode)
            checked.append(name)
    assert {"activity-story", "fanout", "legacy-codex", "legacy-goal", "legacy-pi"} <= set(checked)


# --------------------------------------------------------------------------------------------- settings

SETTINGS_COOKIE = ("(() => { const c = document.cookie.split(';').map((s) => s.trim()).find((s) => s.startsWith('bello_map_settings='));"
                   " return c ? decodeURIComponent(c.slice(19)) : null; })()")
COOKIE_NOTE = ("Kept in this browser in a cookie for 127.0.0.1, so every map you open with bello ui finds them again, "
               "whatever its port. The map server ignores it.")
RULER = "[...document.querySelectorAll('#gSvg text.dRuler')].map((t) => t.textContent)"


def test_settings_offer_the_captions_and_the_page_options_and_persist(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    opens = "!document.getElementById('settingsPop').hidden && document.getElementById('railSettings').getAttribute('aria-expanded') === 'true'"
    names = "[...document.querySelectorAll('#settingsPop .setName')].map((e) => e.textContent)"
    # the New Year mood is offered only from November 15 to January 15 (the mascot's hat season)
    with _dated(browser, 12, 20), serving(project, sample=sample) as url, opened(browser, url) as page:
        page.click("#railSettings")
        page.wait_for(opens, message="the settings in the season")
        assert page.eval(names) == ["Captions", "Show the mascot", "New Year mood", "Model descriptions", "Terminal", "Time"]
    with _dated(browser, 7, 1), serving(project, sample=sample) as url, opened(browser, url) as page:
        page.click("#railSettings")
        page.wait_for(opens, message="the settings next to the gear")
        assert page.eval(names) == ["Captions", "Show the mascot", "Model descriptions", "Terminal", "Time"]
        assert page.eval("document.querySelector('#settingsPop .setTitle').textContent") == "Show on the graph"
        note = page.eval("document.querySelector('#settingsPop .setNote').textContent")
        assert note == COOKIE_NOTE, note
        page.wait_for(f"{RULER}.length > 2 && {RULER}.every((t) => /^\\d\\d:\\d\\d$/.test(t))", message="elapsed times on the ruler")
        page.click("#settingsPop [data-key='time'] input[value='clock']")
        page.wait_for(f"{RULER}.length > 0 && {RULER}.every((t) => /^\\d\\d:\\d\\d:\\d\\d$/.test(t))", message="clock times on the ruler")
        page.wait_for(f"{GEO}.captions.filter((c) => c.time).every((c) => /^\\d\\d:\\d\\d:\\d\\d$/.test(c.time))", message="and under the captions")
        page.key("Escape")
        page.wait_for("document.getElementById('settingsPop').hidden", message="Escape closes the settings")
        _reload(page)
        page.wait_for(f"{RULER}.length > 0 && {RULER}.every((t) => /^\\d\\d:\\d\\d:\\d\\d$/.test(t))", message="kept after a reload")
        stored = json.loads(page.eval(SETTINGS_COOKIE))
        assert stored == {"terminal": True, "narration": True, "time": "clock"}, stored
        assert page.eval("localStorage.getItem('bello.runMap.settings.v1')") is None
        page.click("#railSettings")
        page.click("#settingsPop [data-key='terminal'] input")
        page.wait_for("document.getElementById('term').hidden", message="the terminal hidden")
        # Bad stored values fall back to the defaults; the old graph's switches are simply ignored.
        page.eval("document.cookie = 'bello_map_settings=' + encodeURIComponent(JSON.stringify({labels: false, time: 'huge',"
                  " terminal: false, narration: 'off', evil: '<img>'})) + '; Path=/; SameSite=Strict'; 0")
        _reload(page)
        page.wait_equal("JSON.stringify(window.__belloMap.settings.values)",
                        json.dumps({"terminal": False, "narration": True, "time": "elapsed"}, separators=(",", ":")),
                        message="known values kept, unknown ones back to the default")


def test_settings_are_found_again_by_a_map_on_another_port(browser: Browser, tmp_path: Path) -> None:
    """`bello ui` picks a new port on each start: the cookie is shared by every port on 127.0.0.1."""

    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        first_port = page.eval("location.port")
        page.click("#railSettings")
        page.click("#settingsPop [data-key='time'] input[value='clock']")
        page.click("#settingsPop [data-key='narration'] input")
        page.wait_for(f"{RULER}.length > 0 && {RULER}.every((t) => t.split(':').length === 3)", message="clock times")
    with serving(project, sample=sample) as url, opened(browser, url, keep_cookies=True) as page:
        assert page.eval("location.port") != first_port
        page.wait_for(f"{RULER}.length > 0 && {RULER}.every((t) => t.split(':').length === 3)", message="the other map keeps the setting")
        assert page.eval("window.__belloMap.settings.values.narration") is False
        assert page.eval("window.__belloMap.settings.where") == "cookie"
    # An older page kept them in localStorage: they move to the cookie once.
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.eval("localStorage.setItem('bello.runMap.settings.v1', JSON.stringify({labels: false, time: 'clock'})); 0")
        _reload(page)
        page.wait_for(f"{RULER}.length > 0 && {RULER}.every((t) => t.split(':').length === 3)", message="kept from localStorage")
        assert json.loads(page.eval(SETTINGS_COOKIE))["time"] == "clock"


def test_without_cookies_the_settings_stay_in_local_storage_for_this_address(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    script = browser.call("Page.addScriptToEvaluateOnNewDocument", source=(
        "Object.defineProperty(Document.prototype, 'cookie', {configurable: true, get() { return ''; }, set(value) {}});"))
    try:
        with serving(project, sample=sample) as url, opened(browser, url) as page:
            page.click("#railSettings")
            port = page.eval("location.port")
            page.click("#settingsPop [data-key='narration'] input")
            page.wait_equal("document.querySelector('#settingsPop .setNote').textContent",
                            "Kept in this browser for this address only (cookies are off). bello ui picks a new port on each start: "
                            f"start it with --port {port} to find them again.", message="the localStorage note")
            assert json.loads(page.eval("localStorage.getItem('bello.runMap.settings.v1')"))["narration"] is False
    finally:
        browser.call("Page.removeScriptToEvaluateOnNewDocument", identifier=script["identifier"])


def test_the_page_works_where_the_browser_keeps_no_storage(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    script = browser.call("Page.addScriptToEvaluateOnNewDocument", source=(
        "Object.defineProperty(window, 'localStorage', {configurable: true, get() { throw new DOMException('denied', 'SecurityError'); }});"
        "Object.defineProperty(Document.prototype, 'cookie', {configurable: true, get() { return ''; }, set(value) {}});"))
    try:
        with serving(project, sample=sample) as url, opened(browser, url, keep_storage=True) as page:
            page.wait_for("document.querySelectorAll('#gSvg .dCap').length > 0", message="the story by default")
            page.click("#railSettings")
            page.wait_equal("document.querySelector('#settingsPop .setNote').textContent",
                            "This browser does not keep them: they last until the page is closed.", message="the note without storage")
            page.click("#settingsPop [data-key='captions'] input[value='hover']")
            page.wait_for("document.querySelectorAll('#gSvg .dCap').length === 0", message="the captions choice works for this page")
    finally:
        browser.call("Page.removeScriptToEvaluateOnNewDocument", identifier=script["identifier"])


def test_two_maps_open_at_once_keep_each_others_settings(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        result = page.wait_for("""import('/static/settings.js').then(({ Settings }) => {
            const a = new Settings(), b = new Settings();   // two pages, each with its own copy
            a.set('narration', false);
            b.set('time', 'clock');
            return JSON.stringify(new Settings().values); })""", message="two pages' settings")
        values = json.loads(result)
        assert values["narration"] is False and values["time"] == "clock"


# --------------------------------------------------------------------------------------------- the terminal

def test_a_terminal_line_selects_its_step_and_brings_it_into_view(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url, width=1000, height=760) as page:
        page.wait_equal("document.getElementById('termSize').textContent", "Show all", message="three lines first")
        line = _line_for(page, "Fetch spec.example.org")
        page.wait_equal("document.getElementById('termSize').textContent", "Show less", message="Show all opened it")
        fetch = page.eval("window.__belloMap.findNode('Fetch spec.example.org')")
        parts = page.eval(f"[...document.querySelector({_js(line)}).children].map((e) => e.textContent)")
        assert parts[0] == "02:30" and parts[1] == "Subagent 1" and parts[3] == "Fetch spec.example.org", parts
        tip = page.eval(f"document.querySelector({_js(line)}).title")
        assert tip.startswith("Subagent 1 (Survey how common Markdown renderers") and tip.endswith(": Fetch spec.example.org"), tip
        assert page.eval(f"document.querySelector({_js(line)} + ' .tlIcon svg') !== null")
        page.eval("(() => { const g = window.__belloMap.graph; g.setFollow(false); g.setScroll(g.geo.svgW); g.render(true); })(); 0")
        page.eval(MARK_PANEL)
        page.click(line)
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && {PANEL_TITLE} === 'Fetch spec.example.org'", message="the action's details")
        step = page.eval(f"window.__belloMap.graph.nodeForRow({_js(fetch)})")
        page.wait_for(f"{SELECTED} === {_js(step)} && !!document.querySelector('#gSvg .dSel')", message="its step ringed on the graph")
        page.wait_for(f"""(() => {{ const n = document.querySelector({_js(_step_sel(step))} + ' circle, ' + {_js(_step_sel(step))} + ' rect');
            if (!n) return false; const r = n.getBoundingClientRect(), b = document.getElementById('gScroll').getBoundingClientRect();
            const heads = document.getElementById('gHeads').getBoundingClientRect().width;
            return r.left >= b.left + heads && r.right <= b.right && r.top >= b.top && r.bottom <= b.bottom; }})()""",
                      message="the graph scrolled to the step")
        page.wait_for(f"document.querySelector({_js(line)}).classList.contains('selected')", message="the line selected")
        # The agent's name on a line opens the agent's card; so does the name in the panel.
        page.click(line + " .tlAgent")
        page.wait_for(f"{PANEL_TITLE} === 'Subagent 1' && document.querySelector('#panel .psub').textContent.startsWith('Survey how')",
                      message="subagent 1's card with its task excerpt")
        page.click(line)
        page.wait_for(f"{PANEL_TITLE} === 'Fetch spec.example.org'", message="the action again")
        page.click("#panel .agentLabel.linkish")
        page.wait_for(f"{PANEL_TITLE} === 'Subagent 1'", message="the card from the panel's agent name")
        page.key("Escape")
        page.wait_for(f"!({PANEL_OPEN})", message="Escape")

        # Search: filters the lines, lights matching steps; Enter selects the matches in turn.
        page.eval("document.activeElement && document.activeElement.blur(); 0")
        page.key("/")
        page.wait_for("document.activeElement && document.activeElement.id === 'termSearch'", message="/ to focus the search")
        page.type("npm test")
        page.wait_for("document.getElementById('termCount').textContent === '2 lines'"
                      " && [...document.querySelectorAll('#termInner .tl')].every((e) => e.textContent.includes('npm test'))", message="two lines")
        page.wait_for("document.querySelectorAll('#gSvg g[role=button].dim').length > 0 && document.querySelectorAll('#gSvg g[role=button]:not(.dim)').length >= 2",
                      message="the matching steps stay bright, the rest dims")
        page.key("Enter")
        page.wait_for(f"document.getElementById('termCount').textContent === '1 of 2' && {PANEL_TITLE} === 'Run npm test'", message="the first match")
        page.key("Enter")
        page.wait_for(f"document.getElementById('termCount').textContent === '2 of 2' && {PANEL_TITLE} === 'Rerun npm test'", message="the second")
        page.click("#termSearch")
        page.key("Escape")
        page.wait_for("document.getElementById('termSearch').value === ''", message="Escape to clear the search")
        page.click("#termSize")
        page.wait_for("document.getElementById('term').dataset.state === 'normal' && document.getElementById('termBody').clientHeight === 66",
                      message="Show less: the three latest lines again")


def test_the_terminal_follows_new_lines_until_the_person_scrolls_up(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, until=40, speed=1) as url, opened(browser, url) as page:
        page.click("#termSize")
        body = "document.getElementById('termBody')"
        at_bottom = f"({body}.scrollTop + {body}.clientHeight >= {body}.scrollHeight - 4)"
        page.wait_for(f"{at_bottom} && document.getElementById('latestBtn').hidden", message="the terminal at its newest line")
        lines = page.eval("window.__belloMap.term.lines().length")
        page.click("#replayPlay")
        page.wait_for(f"window.__belloMap.term.lines().length > {lines}", timeout=15, message="new lines")
        page.wait_for(at_bottom, message="the terminal following")
        box = page.rect("#termBody")
        page.wheel(box["x"], box["y"], -300)
        page.wait_for("!document.getElementById('latestBtn').hidden", message="Back to latest after a scroll up")
        parked = page.wait_still(f"{body}.scrollTop", message="the terminal to settle")
        lines = page.eval("window.__belloMap.term.lines().length")
        page.wait_for(f"window.__belloMap.term.lines().length > {lines}", timeout=15, message="more lines")
        page.wait_for(NEXT_FRAMES)
        assert page.eval(f"{body}.scrollTop") == parked
        page.click("#latestBtn")
        page.wait_for(f"{at_bottom} && document.getElementById('latestBtn').hidden", message="Back to latest")


def test_search_results_follow_new_lines(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, until=30, speed=10) as url, opened(browser, url) as page:
        page.click("#termSearch")
        page.type("unittest")
        page.wait_for("/^\\d+ lines?$/.test(document.getElementById('termCount').textContent)", message="a count")
        before = int(page.eval("parseInt(document.getElementById('termCount').textContent, 10)"))
        page.click("#replayPlay")
        page.wait_for(f"parseInt(document.getElementById('termCount').textContent, 10) > {before}", timeout=20, message="the count to grow")


# --------------------------------------------------------------------------------------------- the panel and the legend

def test_markdown_from_run_data_renders_as_text_never_as_html(browser: Browser, tmp_path: Path) -> None:
    """Subagent 7's result in the fanout run holds Markdown, a table and script and img tags."""

    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.eval("window.__fanoutXss = undefined; 0")
        row = page.wait_for("window.__belloMap.findNode('Result from Subagent 7')", message="the result row")
        page.eval(f"window.__belloMap.select('node', {_js(row)}); 0")
        page.wait_for("!!document.querySelector('#panel .foldBody .mdTable')", message="the rendered message")
        facts = page.eval("""(() => { const body = [...document.querySelectorAll('#panel .foldBody')].find((b) => b.querySelector('.mdTable'));
            return {headings: [...body.querySelectorAll('h4, h5, h6')].map((h) => h.textContent),
                    cells: [...body.querySelectorAll('.mdTable td')].length, code: !!body.querySelector('.mdPre code'),
                    bold: !!body.querySelector('strong'), inline: body.querySelectorAll('.mdCode').length,
                    lists: body.querySelectorAll('ul li, ol li').length, text: body.textContent,
                    bad: document.querySelectorAll('#panel script, #panel img, #panel iframe, #panel a, #panel style, #panel [onerror]').length,
                    xss: window.__fanoutXss === undefined}; })()""")
        assert facts["headings"] == ["Result"] and facts["cells"] >= 6 and facts["code"] and facts["bold"], facts
        assert facts["inline"] >= 3 and facts["lists"] >= 5, facts
        assert "<script>window.__fanoutXss = 1</script>" in facts["text"], facts["text"]
        assert '<img src=x onerror="window.__fanoutXss = 2">' in facts["text"]
        assert facts["bad"] == 0 and facts["xss"]
        assert "# " not in facts["text"] and "**" not in facts["text"], "no raw Markdown markers"
        page.eval("[...document.querySelectorAll('#panel .moreBtn')].find((b) => b.textContent === 'Raw text').click(); 0")
        page.wait_for("!!document.querySelector('#panel .foldBody pre.rawText')", message="the raw text")
        raw = page.eval("[...document.querySelectorAll('#panel .foldBody pre.rawText')].map((e) => e.textContent).join('\\n')")
        assert raw.startswith("## Result") and "<script>window.__fanoutXss = 1</script>" in raw
        assert page.eval("document.querySelectorAll('#panel script, #panel img').length === 0 && window.__fanoutXss === undefined")
        # Nothing of the run's text reaches the graph or the names as markup either.
        assert page.eval("document.querySelectorAll('#gCanvas script, #gCanvas img, #gCanvas iframe, #gHeads script, #gHeads img').length") == 0


def test_long_texts_start_folded_behind_show_more(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.click("#taskTitle")
        page.wait_for("!!document.querySelector('#panel .fold')", message="the task's details")
        page.eval("""(() => { const body = document.querySelector('#panel .foldBody');
            const p = body.firstElementChild; for (let i = 0; i < 40; i++) body.appendChild(p.cloneNode(true)); })(); 0""")
        page.eval("window.__belloMap.panel.mount(document.querySelector('#panel > .stack')); 0")
        page.wait_for("(() => { const b = document.querySelector('#panel .moreBtn'); return b && !b.hidden && b.textContent === 'Show more'; })()",
                      message="Show more on a long text")
        folded = page.eval("document.querySelector('#panel .foldBody').clientHeight")
        assert folded <= 300
        page.click("#panel .moreBtn")
        page.wait_for(f"document.querySelector('#panel .foldBody').clientHeight > {folded}"
                      " && document.querySelector('#panel .moreBtn').textContent === 'Show less'", message="the whole text")


def test_on_a_phone_the_names_shrink_to_a_dot_a_short_name_and_a_tag(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    _describe_story(project, sample=sample)
    with serving(project, sample=sample) as url, opened(browser, url, width=390, height=844) as page:
        page.wait_for("document.documentElement.scrollWidth <= innerWidth", message="no sideways scroll of the page itself")
        rail = page.eval("(() => { const b = document.getElementById('rail').getBoundingClientRect(); return {top: b.top, w: b.width}; })()")
        assert rail["top"] >= 844 - 60 and rail["w"] == 390, "the rail is a bottom bar on a phone"
        assert page.eval("document.getElementById('gHeads').getBoundingClientRect().width") == 86
        heads = page.eval("[...document.querySelectorAll('#gHeads .gHead')].map((h) => [h.querySelector('.gHeadText').textContent,"
                          " (h.querySelector('.gHeadTag') || {}).textContent || '', !!h.querySelector('.gHeadState')])")
        assert [h[0] for h in heads[:6]] == ["Runtime", "Triage", "Review", "Adversary", "Checker", "Coder"], heads
        assert [h[1] for h in heads if h[1]] == ["Subagent 2", "Subagent 1"] and not any(h[2] for h in heads), heads
        assert page.eval("[...document.querySelectorAll('#gHeads .gHead')].every((h) => h.getBoundingClientRect().right <= 86.5)")
        assert page.eval("document.getElementById('gScroll').scrollWidth > document.getElementById('gScroll').clientWidth"), "the graph scrolls"
        node = _show(page, "Done: accepted by completion review")
        page.click(node)
        page.wait_for(f"{PANEL_OPEN} && !!document.querySelector('#panel h2') && document.getElementById('panel').contains(document.activeElement)",
                      message="the panel with the focus")
        box = page.eval("(() => { const b = document.getElementById('panel').getBoundingClientRect(); return [b.left, b.top, b.width, b.height]; })()")
        assert box == [0, 0, 390, 844], box
        assert page.eval("document.querySelector('#work > .mapCol').inert && document.getElementById('rail').inert")
        page.key("Escape")
        page.wait_for(f"!({PANEL_OPEN}) && !document.querySelector('#work > .mapCol').inert", message="everything usable again")


def test_the_legend_opens_on_demand_and_closes_three_ways(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        legend = "!document.getElementById('legend').hidden"
        assert not page.eval(legend), "the legend is never shown by default"
        page.click("#railHelp")
        page.wait_for(f"{legend} && document.getElementById('railHelp').getAttribute('aria-expanded') === 'true'", message="the legend")
        text = page.eval("document.getElementById('legend').textContent")
        for words in ("How to read the graph", "is working", "Dashed: waiting", "Subagent 1", "Key steps", "Flag: the coder says the work is ready",
                      "Shield: the completion review", "Crosshair: the adversary", "Funnel: the findings checker", "An empty ring: this check is still running",
                      "Lightning: Bello stepped in", "Dashed amber: a review that did not happen", "Smart Execution", "Small steps", "Filled dot: a test run",
                      "Red dot: some tests fail", "Three dots and a number", "Arrows inward", "Links between rows", "Dashed link", "next:",
                      "The end. Green check", "Grey square", "White ring: the step you opened"):
            assert words in text, words
        for gone in ("Coming next", "Cheap triage: one tick", "glows", "Band around the line", "log distiller", "log 2.3"):
            assert gone not in text, gone
        assert page.eval("document.querySelectorAll('#legend .legendRow').length") >= 35
        # Every sign the graph puts inside a big ring is in the legend, drawn with the graph's own icon.
        missing = page.wait_for("""import('/static/icons.js').then((I) => {
            const shown = new Set([...document.querySelectorAll('#legend .legendIcon svg svg')].map((s) => s.innerHTML));
            return JSON.stringify(['task', 'spawn', 'ready', 'batch', 'review', 'attack', 'funnel', 'bolt', 'restart', 'revision', 'skip', 'nnfc',
              'ok', 'alert', 'error', 'stop'].filter((name) => !shown.has(I.icon(name).innerHTML))); })""", message="the legend's icons")
        assert json.loads(missing) == [], missing
        page.click("#railHelp")
        page.wait_for(f"!{legend}", message="? again to close it")
        page.eval("document.activeElement && document.activeElement.blur(); 0")
        page.key("?")
        page.wait_for(legend, message="the ? key to open it")
        page.key("Escape")
        page.wait_for(f"!{legend}", message="Escape to close it")
        page.click("#railHelp")
        page.wait_for(legend, message="the legend again")
        box = page.rect("#gScroll")
        page.click_at(box["x"] + 300, box["y"])
        page.wait_for(f"!{legend}", message="a click outside to close it")


# The steps carry few words now, so a small run fits a wide window: the tests of Follow, Fit and the view's glides
# open a narrower one, where the run is wider than the view.
NARROW = 900


CAPS_FIT = """(() => { const c = document.getElementById('gCaps').getBoundingClientRect(), h = document.getElementById('gHeads').getBoundingClientRect();
    const names = [...document.querySelectorAll('#gHeads .gHead')].map((e) => e.getBoundingClientRect());
    const ctl = document.getElementById('gControls').getBoundingClientRect();
    return {left: c.left - h.left, right: h.right - c.right, below: Math.min(...names.map((n) => c.top - n.bottom).filter((d) => d > -60)),
            clearOfControls: c.right <= ctl.left || c.top >= ctl.bottom || c.bottom <= ctl.top, word: getComputedStyle(document.querySelector('.gCapsLabel')).display !== 'none',
            buttons: [...document.querySelectorAll('#gCaps [data-captions]')].every((b) => b.getBoundingClientRect().right <= c.right + 0.5),
            title: document.getElementById('gCaps').title,
            names: [...document.querySelectorAll('#gCaps [data-captions]')].map((b) => b.getAttribute('aria-label') || b.textContent)}; })()"""


def test_the_captions_switch_stays_inside_the_names_column(browser: Browser, tmp_path: Path) -> None:
    # Subagent tags above their names (a narrow column), long names (a wide one), at a large and a small window.
    project, sample = _project("activity-story", tmp_path)
    long = tmp_path / "long"
    write_run(long)
    subs = NS.agents(long)
    NS.write(long, NS.record(agents=[{"key": subs["Subagent 1"], "name": "Tableformatteredgecasereviewer"},
                                     {"key": subs["Subagent 2"], "name": "Column width alignment rules"}], steps=[]))
    for run, kwargs in ((project, {"sample": sample}), (long, {})):
        for width, height in ((1440, 900), (1024, 768)):
            with serving(run, **kwargs) as url, opened(browser, url, width=width, height=height) as page:
                page.wait_for(f"{ENDED} && document.querySelectorAll('#gHeads .gHead.sub').length >= 2", message="the run and its subagents")
                page.wait_for(AT_REST, message="at rest")
                # A short window scrolls the rows: scrolled to the bottom, the lowest name stands clear above the switch.
                page.eval("document.getElementById('gScroll').scrollTop = 1e6; 0")
                page.wait_for(NEXT_FRAMES)
                fit = page.eval(CAPS_FIT)
                assert fit["left"] >= 8 and fit["right"] >= 8 and fit["buttons"], (run.name, width, fit)
                assert fit["below"] >= 0 and fit["clearOfControls"], (run.name, width, fit)
                # Without its word the switch still says what it switches: on hover and to a screen reader.
                if not fit["word"]:
                    assert fit["title"] == "Captions on the graph", fit
                    assert fit["names"] == ["Captions on the graph: Story", "Captions on the graph: On hover"], fit
    # Where the column has room, the switch keeps its word (and needs no tooltip).
    with serving(long) as url, opened(browser, url) as page:
        page.wait_for(ENDED, message="the run")
        page.eval("document.getElementById('gHeads').style.setProperty('--heads-w', '0'); window.__belloMap.graph.fitCaps(300); 0")
        fit = page.eval(CAPS_FIT)
        assert fit["word"] and fit["title"] == "" and fit["names"] == ["Story", "On hover"], fit


def test_long_names_and_titles_wrap_inside_the_names_column_and_the_panel(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "long"
    write_run(project)
    keys = NS.keys(project)
    subs = NS.agents(project)
    NS.write(project, NS.record(agents=[{"key": subs["Subagent 1"], "name": "Tableformatteredgecasereviewer"},
                                        {"key": subs["Subagent 2"], "name": "Column width alignment rules"}],
                                steps=[{"key": keys["Subagent 1 starts"]["key"], "title": "Startofthereviewerforedgecasesandotherthings",
                                        "summary": "It starts."}]))
    with serving(project) as url, opened(browser, url) as page:
        page.wait_for("[...document.querySelectorAll('#gHeads .gHeadText')].some((e) => e.textContent.startsWith('Column width'))", message="the names")
        column = page.eval("document.getElementById('gHeads').getBoundingClientRect().width")
        assert 172 <= column <= 236, column
        right = page.eval("document.getElementById('gHeads').getBoundingClientRect().right")
        heads = page.eval("""[...document.querySelectorAll('#gHeads .gHead.sub')].map((h) => { const t = h.querySelector('.gHeadText'), g = h.querySelector('.gHeadTag');
            return {lines: Math.round(t.getBoundingClientRect().height / parseFloat(getComputedStyle(t).lineHeight)), fits: h.scrollWidth <= h.clientWidth + 1,
              tag: g.textContent, tagRight: g.getBoundingClientRect().right}; })""")
        assert all(h["lines"] <= 2 and h["fits"] and h["tagRight"] <= right + 0.5 for h in heads), heads
        assert sorted(h["tag"] for h in heads) == ["Subagent 1", "Subagent 2"]
        page.eval(MARK_PANEL)
        page.click(_show(page, "Spawn 2 subagents"))
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && !!document.querySelector('#panel .cardLabel')", message="the spawn panel")
        page.wait_for(NEXT_FRAMES)
        assert page.eval("(() => { const p = document.getElementById('panel'); return p.scrollWidth <= p.clientWidth + 1; })()"), \
            "nothing widens the panel"
        assert page.eval("[...document.querySelectorAll('#panel .ptag')].every((t) => t.getBoundingClientRect().height < 24)"), \
            "the Sub N tags stay on one line"


# --------------------------------------------------------------------------------------------- run states

def _stopped(project: Path, pid: int) -> None:
    state = project / ".supervisor"
    config = json.loads((state / "config.json").read_text())
    (state / "config.json").write_text(_js({**config, "status": "running"}))
    lines = (state / "activity.jsonl").read_text().splitlines(keepends=True)
    meta = json.loads(lines[0])
    assert meta["kind"] == "run.meta"
    (state / "activity.jsonl").write_text(_js({**meta, "pid": pid}) + "\n" + "".join(lines[1:]))


NOTHING_MOVES = "document.querySelectorAll('#gSvg .dNow, #gSvg .dNext, #gSvg .dNowClock').length === 0"


def test_a_run_whose_controller_is_gone_reads_as_stopped(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "stopped"
    write_run(project)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    _stopped(project, gone.pid)
    with serving(project, live=True) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('statusText').textContent === 'Stopped'", message="the stopped status")

        def drawn_as_stopped() -> None:
            assert page.eval(NOTHING_MOVES), "no now line, nothing next"
            assert "Stopped: the controller of this run is not running" in page.eval("window.__belloMap.term.lines().map((l) => l.note || '').join(' ')")

        page.until(drawn_as_stopped, message="the header, the graph and the terminal drawn as stopped")
        page.click("#gHeads .gHead[data-agent='coder']")
        page.wait_for(f"{PANEL_TITLE} === 'Coder' && document.querySelector('#panel .nowCardText').textContent.startsWith('Stopped')",
                      message="the coder's card says stopped")


def test_a_replay_that_ends_before_the_outcome_reads_as_stopped_at_its_end(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "unfinished"
    write_run(project)
    state = project / ".supervisor"
    config = json.loads((state / "config.json").read_text())
    (state / "config.json").write_text(_js({**config, "status": "running"}))
    with serving(project) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('statusText').textContent === 'Recording ends'", message="the end-of-recording status")

        def drawn_as_ended() -> None:
            assert page.eval(NOTHING_MOVES)
            assert "The recording ends here" in page.eval("window.__belloMap.term.lines().map((l) => l.note || '').join(' ')")

        page.until(drawn_as_ended, message="the graph and the terminal drawn as ended")
        page.wait_for("document.querySelectorAll('#gSvg text.dRuler').length > 0", message="a ruler")
        page.wait_for(f"""(() => {{ const g = {GEO}, box = document.getElementById('gScroll'), view = box.clientWidth - g.headWidth;
            const last = Math.max(...g.nodes.map((n) => n.x)); return last >= box.scrollLeft && last <= box.scrollLeft + view; }})()""",
                      message="the last step in view")


END_IN_VIEW = f"""(() => {{ const g = {GEO}, box = document.getElementById('gScroll'), view = box.clientWidth - g.headWidth;
    const end = g.nodes.find((n) => n.kind === 'end'); if (!end) return false;
    const words = g.captions.find((c) => c.id === end.id), right = words ? words.x1 : end.x + end.r;
    return end.x - end.r >= box.scrollLeft - 0.5 && right <= box.scrollLeft + view + 0.5; }})()"""


def _assert_end_in_view(page: Browser) -> None:
    """The run's end ring and its words are in the view."""
    try:
        page.wait_for(END_IN_VIEW, message="the end in view")
    except AssertionError:
        raise AssertionError(page.eval(f"""(() => {{ const g = {GEO}, box = document.getElementById('gScroll'), end = g.nodes.find((n) => n.kind === 'end');
            return {{left: box.scrollLeft, client: box.clientWidth, sw: box.scrollWidth, head: g.headWidth, svgW: g.svgW, end: end && end.x,
              words: (g.captions.find((c) => end && c.id === end.id) || {{}}).x1, follow: window.__belloMap.graph.follow}}; }})()""")) from None


def test_a_finished_run_opens_with_its_end_and_its_words_in_view(browser: Browser, tmp_path: Path) -> None:
    for kind in ("activity-story", "fanout", "legacy-pi"):
        project, sample = _project(kind, tmp_path / kind)
        with serving(project, sample=sample) as url, opened(browser, url) as page:
            page.wait_for(ENDED, message=f"{kind} ended")
            _assert_end_in_view(page)


def test_the_end_stays_in_view_when_the_window_changes_size(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(ENDED, message="ended")
        _assert_end_in_view(page)
        following = page.eval(FOLLOW)
        page.size(390, 844)
        _assert_end_in_view(page)
        assert page.eval(FOLLOW) == following, "a resize is not a pan"
        page.size(900, 700)
        _assert_end_in_view(page)
        assert page.eval(FOLLOW) == following


def test_a_controller_that_dies_while_the_page_is_open_reads_as_stopped(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "dies"
    write_run(project)
    alive = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        _stopped(project, alive.pid)
        with serving(project, live=True) as url, opened(browser, url) as page:
            page.wait_for("document.getElementById('statusText').textContent === 'Running'", message="a live run")
            page.wait_for("document.querySelectorAll('#gSvg .dNow').length === 1", message="the now line while it runs")
            alive.kill()
            alive.wait()
            page.wait_for("document.getElementById('statusText').textContent === 'Stopped'", timeout=15, message="stopped once the controller is gone")
            page.wait_for(NOTHING_MOVES, message="no now line once it stopped")
            page.wait_for("window.__belloMap.term.lines().some((l) => (l.note || '').startsWith('Stopped:'))", message="the terminal's stop note")
    finally:
        if alive.poll() is None:
            alive.kill()


def test_tokens_saved_show_what_was_recorded(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("legacy-codex", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for("!!window.__belloMap.stats.data && document.querySelector('#savedBtn .nb-num').textContent === '–'"
                      " && document.getElementById('statusText').textContent === 'Finished'", message="a dash on an old run that recorded nothing")
        notes = page.eval("window.__belloMap.term.lines().filter((l) => l.note).map((l) => l.note)")
        assert len(notes) == 1 and notes[0].startswith("Older Bello: partial data"), notes
    # (what the badge, its card and the stats page show of a run that recorded its usage: test_ui_stats_page.py)
    project, sample = _project("activity-story", tmp_path / "story")
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for("document.querySelector('#savedBtn .nb-num').textContent === '80.9K'", timeout=15, message="what the run saved")
        # the map's own count of what the savers removed is still in its snapshot
        parts = page.eval("window.__belloMap.model.savings.parts.map((part) => part.label)")
        assert parts == ["Log distiller", "No Need For Context", "Cheap triage"]


def test_a_replay_restart_drops_the_selection_and_follows_again(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('statusText').textContent === 'Finished'", message="the end")
        page.click(_show(page, "Run npm test"))
        page.wait_for(PANEL_OPEN, message="a step selected")
        page.eval("window.__belloStaleRows = window.__belloMap.model.epoch; 0")
        page.eval("document.querySelector('#replayBar [data-action=\"restart\"]').click(); 0")
        page.wait_for("window.__belloMap.model.epoch !== window.__belloStaleRows", message="a new epoch after the restart")
        page.wait_for(f"!({PANEL_OPEN}) && {SELECTED} === '' && {FOLLOW}", message="no stale selection, following")


def test_the_findings_checker_has_a_row_of_its_own_with_the_report_and_delivery_links(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    # While the checker works (the story's 27:51-28:06), its row works and the coder waits for it.
    with serving(project, sample=sample, until=27 * 60 + 58) as url, opened(browser, url) as page:
        page.wait_for("window.__belloMap.model.now.checker !== undefined", message="the checker checking")
        page.wait_for("document.querySelector(\"#gHeads .gHead[data-agent='checker']\").textContent.includes('checking')",
                      message="the checker's name says it checks")
        page.wait_for("document.querySelector(\"#gHeads .gHead[data-agent='coder']\").textContent.includes('waiting for the reviews')",
                      message="the coder waits")
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(ENDED, message="the run")
        links = page.eval(f"""(() => {{ const g = {GEO}, st = window.__belloMap.story(), agent = (id) => (st.stepById.get(id) || {{}}).agent;
            return g.connectors.map((c) => [c.kind, agent(c.from), agent(c.to), c.color]); }})()""")
        assert ["handoff", "adversary", "checker"] in [link[:3] for link in links], links
        delivery = [link for link in links if link[0] == "deliver"]
        assert [link[1:3] for link in delivery] == [["checker", "coder"]], links
        verdict = page.eval(f"{GEO}.nodes.find((n) => n.agent === 'checker' && n.kind === 'verdict')")
        assert verdict and verdict["r"] > 8, "the checker's verdict is a step of the story"


def test_steps_and_lines_are_one_tab_stop_each_and_keep_the_keyboard(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url, height=700) as page:
        assert page.eval("document.querySelectorAll('#gSvg g[role=button][tabindex=\"0\"]').length") == 1
        assert page.eval("[...document.querySelectorAll('#gSvg g[role=button]')].every((g) => g.getAttribute('aria-label'))"), "every step is named"
        page.click("#termSize")
        assert page.eval("document.querySelectorAll('#termInner .tl[tabindex=\"0\"]').length") == 1
        page.eval("document.querySelector('#termInner .tl[tabindex=\"0\"]').focus(); 0")
        for _ in range(6):
            page.key("PageUp")
        page.wait_for(NEXT_FRAMES)
        page.key("ArrowUp")
        page.wait_for("document.activeElement.classList.contains('tl')", message="the focus still on a terminal line")


def test_on_a_narrow_screen_the_panel_slides_over_the_graph_and_leaves_the_terminal_free(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url, width=1024, height=768) as page:
        page.click(_show(page, "Run npm test"))
        page.wait_for(PANEL_OPEN, message="the panel over the graph")
        boxes = page.eval("""(() => { const p = document.getElementById('panel').getBoundingClientRect(), t = document.getElementById('term').getBoundingClientRect();
            return {panelBottom: p.bottom, termTop: t.top}; })()""")
        assert abs(boxes["panelBottom"] - boxes["termTop"]) <= 1, boxes
        assert page.eval("document.elementFromPoint(...(() => { const r = document.getElementById('termSearch').getBoundingClientRect(); return [r.left + 10, r.top + r.height / 2]; })()) === document.getElementById('termSearch')")


# --------------------------------------------------------------------------------------------- the describer's texts

def _run_id(project: Path) -> str:
    first = (project / ".supervisor" / "activity.jsonl").read_text().splitlines()[0]
    return json.loads(first)["run_id"]


def _describe_story(project: Path, *, sample: bool = False) -> dict[str, dict]:
    keys = NS.keys(project, sample=sample)
    subs = NS.agents(project, sample=sample)
    NS.write(project, NS.record(
        run=_run_id(project), task="Markdown table formatter",
        agents=[{"key": subs["Subagent 1"], "name": "Renderer survey"}, {"key": subs["Subagent 2"], "name": "Width rules"}],
        steps=[{"key": keys["Run npm test"]["key"], "title": "First test run fails two checks",
                "summary": "The coder ran npm test. Two of eight checks failed. "
                           "<img src=x onerror=\"window.__narrXss = 1\"> was printed in the output."},
               {"key": keys["Result from Subagent 1"]["key"], "title": "Renderer survey comes back",
                "summary": "The survey of five renderers arrived. They agree on escaped pipes."},
               # Markup in a title means the model echoed markup: the step is dropped and keeps Bello's title.
               {"key": keys["Spawn 2 subagents"]["key"], "title": "<b>Two</b> helpers", "summary": ""},
               # A small action never shows a model title, even when one was written for it.
               {"key": keys["Fetch spec.example.org"]["key"], "title": "Spec page fetched", "summary": "A page was fetched."}]))
    return keys


STEP_TITLE = "((id) => (window.__belloMap.story().stepById.get(id) || {}).title)"


def test_descriptions_name_the_steps_the_subagents_and_the_task_and_a_setting_hides_them(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    _describe_story(project, sample=sample)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.eval("window.__narrXss = undefined; 0")
        page.wait_equal("document.getElementById('taskTitle').textContent", "Markdown table formatter", message="the short task title")
        assert page.eval("document.getElementById('taskTitle').title") == (
            "The task and this run's settings: Build a Markdown table formatter")
        assert page.eval("document.title") == "Markdown table formatter · Bello run graph"
        # On the graph: the described step's title, a subagent's result under the describer's name, a dropped
        # description; the subagents' names in the left column.
        for row_title, shown in (("First test run fails two checks", "First test run fails two checks"),
                                 ("Renderer survey comes back", "Renderer survey comes back"),
                                 ("Spawn 2 subagents", "Spawn 2 subagents"),
                                 ("Result from Width rules", "Result from Width rules")):
            step = _node_id(page, row_title)
            page.wait_equal(f"{STEP_TITLE}({_js(step)})", shown, message=f"the step's title {shown!r}")
        captions = " | ".join(page.eval(CAPTIONS))
        # (a subagent's result is no story step: it has no caption; the graph's words never say "Subagent 1")
        assert not re.search(r"Subagent \d", captions), captions
        assert page.eval("[...document.querySelectorAll('#gHeads .gHeadText')].map((e) => e.textContent)").count("Renderer survey") == 1
        # Run data is text on the graph: no element came from a description.
        assert page.eval("document.querySelectorAll('#gCanvas b, #gCanvas img, #gHeads b, #gHeads img').length === 0 && window.__narrXss === undefined")
        # The terminal: the key step's line shows the description's title, a small action keeps Bello's.
        line = _line_for(page, "First test run fails two checks")
        assert "First test run fails two checks" in page.eval(f"document.querySelector({_js(line)}).textContent")
        fetch = _line_for(page, "Fetch spec.example.org")
        text = page.eval(f"document.querySelector({_js(fetch)}).textContent")
        assert "Fetch spec.example.org" in text and "Spec page fetched" not in text and "Renderer survey" in text, text
        # The panel: the describer's summary on the Summary tab (after the page's plain words, as it names a
        # command), who wrote it and Bello's title on the Details tab; HTML in it is text.
        page.eval(MARK_PANEL)
        page.click(_show(page, "First test run fails two checks"))
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && {PANEL_TITLE} === 'First test run fails two checks'", message="the panel")
        facts = page.eval("""(() => ({summary: document.querySelector('#panel .spSummary .spMore').textContent,
            shown: document.querySelector('#panel .spSummary').innerText,
            note: document.querySelector('#panel .spDetails .spSource').textContent,
            bad: document.querySelectorAll('#panel img, #panel script, #panel [onerror]').length}))()""")
        assert facts["summary"].startswith("The coder ran npm test.") and '<img src=x onerror="window.__narrXss = 1">' in facts["summary"]
        assert facts["note"] == "Described by claude-haiku-5-5Bello's title: Run npm test" and "Described by" not in facts["shown"]
        assert facts["bad"] == 0 and page.eval("window.__narrXss === undefined")
        page.eval("window.__belloMap.closePanel(); 0")
        # Settings: the line about this run's descriptions, then the setting turns them off everywhere.
        page.click("#railSettings")
        page.wait_equal("document.getElementById('setNarr').textContent",
                        "This run has descriptions from claude-haiku-5-5 (2 steps and 2 subagent names).",
                        message="the descriptions line")
        page.click("#settingsPop [data-key='narration'] input")
        page.key("Escape")
        page.wait_equal("document.getElementById('taskTitle').textContent", "Build a Markdown table formatter", message="Bello's task title")
        step = _node_id(page, "Run npm test")
        page.wait_equal(f"{STEP_TITLE}({_js(step)})", "Run npm test", message="Bello's own title again")
        page.wait_for(f"window.__belloMap.story().steps.some((s) => (s.caption || '').startsWith('Subagent 2 reports back'))", message="Bello's subagent names again")


def test_a_description_that_arrives_live_changes_the_step_and_the_open_panel(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "live"
    write_run(project)
    keys = NS.keys(project)
    with serving(project, live=True) as url, opened(browser, url) as page:
        node = _show(page, "Result from Subagent 1")
        step = page.eval(f"document.querySelector({_js(node)}).dataset.step")
        page.eval(MARK_PANEL)
        page.click(node)
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && {PANEL_TITLE} === 'Result from Subagent 1'", message="the panel")
        page.eval("document.querySelector('#panel .stack').dataset.kept = '1'; 0")
        place = f"(() => {{ const n = {GEO}.nodes.find((x) => x.id === {_js(step)}); return [n.row, n.t]; }})()"
        before = page.eval(place)
        NS.write(project, NS.record(steps=[{"key": keys["Result from Subagent 1"]["key"], "title": "Renderer survey comes back",
                                            "summary": "The survey of five renderers arrived."}],
                                    task="Markdown table formatter"))
        page.wait_equal(f"{STEP_TITLE}({_js(step)})", "Renderer survey comes back", timeout=10, message="the new title on the graph")
        page.wait_for(f"{PANEL_TITLE} === 'Renderer survey comes back'", message="the open panel's title")
        assert page.eval(place) == before, "the step keeps its row and its moment"
        assert page.eval("document.querySelector('#panel .stack').dataset.kept === '1'"), "the panel was patched, not redrawn"
        assert page.eval("document.getElementById('taskTitle').textContent") == "Markdown table formatter"


def test_a_replay_shows_a_description_only_from_the_time_it_was_written(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "timed"
    write_run(project)
    keys = NS.keys(project)
    files = RunFiles.for_project(project)
    replay = ReplayReader(files, speed=0)
    start, end = replay.start_ts, replay.end_ts
    # The npm test step runs from 612 s to 735 s; its description is written at 800 s, the task's long after the run.
    NS.write(project, NS.record(steps=[{"key": keys["Run npm test"]["key"], "title": "First test run fails two checks",
                                        "summary": "Two of eight checks failed."}], ts=start + 800),
             NS.record(task="Markdown table formatter", ts=end + 600))
    task = "document.getElementById('taskTitle').textContent"
    for until, title in ((780, "Run npm test"), (830, "First test run fails two checks")):
        with serving(project, until=until) as url, opened(browser, url) as page:
            page.wait_equal("document.getElementById('statusText').textContent", "Paused", message=f"paused at {until} s")
            step = _node_id(page, "Run npm test")
            page.wait_equal(f"{STEP_TITLE}({_js(step)})", title, message=f"the step's title at {until} s")
            assert page.eval(task) == "Build a Markdown table formatter", "the task's description waits for the end"
    # The whole run at once, and a replay played to its end, show every description.
    with serving(project) as url, opened(browser, url) as page:
        page.wait_equal(task, "Markdown table formatter", message="the late description at speed 0")
    with serving(project, until=2090, speed=100) as url, opened(browser, url) as page:
        page.wait_equal("document.getElementById('statusText').textContent", "Paused", message="paused near the end")
        assert page.eval(task) == "Build a Markdown table formatter"
        page.click("#replayPlay")
        page.wait_equal(task, "Markdown table formatter", timeout=10, message="the late description at the replay's end")


def test_names_that_arrive_while_a_step_is_open_change_its_text_in_place(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "names"
    write_run(project)
    subs = NS.agents(project)
    with serving(project, live=True) as url, opened(browser, url) as page:
        page.eval(MARK_PANEL)
        page.click(_show(page, "Result from Subagent 2"))
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && {PANEL_TITLE} === 'Result from Subagent 2'", message="the panel")
        page.eval("document.querySelector('#panel .stack').dataset.kept = '1'; 0")
        NS.write(project, NS.record(agents=[{"key": subs["Subagent 2"], "name": "Width rules"}]))
        page.wait_for(f"{PANEL_TITLE} === 'Result from Width rules'", message="the new name in the open panel")
        head = "document.querySelector('#gHeads .gHead[data-agent=\"' + " + _js(subs["Subagent 2"]) + " + '\"]')"
        page.wait_for(f"{head}.querySelector('.gHeadText').textContent === 'Width rules' && {head}.querySelector('.gHeadTag').textContent === 'Subagent 2'",
                      message="the new name in the left column, with its tag")
        assert page.eval("document.querySelector('#panel .stack').dataset.kept === '1'"), "patched in place"
        page.eval("window.__belloMap.settings.set('narration', false); 0")
        page.wait_for(f"{PANEL_TITLE} === 'Result from Subagent 2'", message="Bello's name again")


def test_the_filter_finds_descriptions_that_arrive_while_it_is_on(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "filter"
    write_run(project)
    keys = NS.keys(project)
    with serving(project, live=True) as url, opened(browser, url) as page:
        page.click("#termSearch")
        page.type("renderers agree")
        page.wait_for("document.getElementById('termCount').textContent === '0 lines'", message="no match yet")
        NS.write(project, NS.record(steps=[{"key": keys["Result from Subagent 1"]["key"], "title": "Survey comes back",
                                            "summary": "Five renderers agree on escaped pipes."}]))
        page.wait_for("document.getElementById('termCount').textContent === '1 line'", timeout=10, message="the arriving match")


# --------------------------------------------------------------------------------------------- what moves, and what stays
#
# These tests write the page down at every frame while it changes. In between they never ask for ``geometry()``
# (it lets everything arrive at once): they read the layout the page holds (``graph.geo``) and the drawn elements.

STATUS = "document.getElementById('statusText').textContent"
AT_REST = f"({SETTLED} && {ON_THE_WAY}.length === 0)"
ROWS = "window.__belloMap.graph.geo.rows.length"


def _paused(page: Browser) -> None:
    page.wait_equal(STATUS, "Paused", message="the paused replay")
    page.wait_for(AT_REST, message="the paused page at rest")


def _play(page: Browser) -> None:
    """Play or pause the replay by script: a real click would move the keyboard's focus to the button."""

    page.eval("document.getElementById('replayPlay').click(); 0")


def _played_until(page: Browser, reached: str, *, timeout: float = 20, message: str = "") -> list:
    """Play the replay until ``reached``, stop it there, let what moves arrive, and give the frames written down.

    While a replay plays something may always be on its way (the place where a line turns from working to waiting
    creeps as time passes), so the page comes to rest for certain only when the replay stands still."""

    _play(page)
    page.wait_for(reached, timeout=timeout, message=message)
    _play(page)
    page.wait_for(AT_REST, message=f"{message}: all arrived")
    return _recorded(page)


def _rising(values: list[float], slack: float = 1e-6) -> bool:
    return all(b >= a - slack for a, b in zip(values, values[1:]))


def _falling(values: list[float], slack: float = 1e-6) -> bool:
    return all(b <= a + slack for a, b in zip(values, values[1:]))


def _between(values: list[float], low: float = 0.0, high: float = 1.0) -> list[float]:
    """The different values strictly between two ends: the steps of a move that was not a jump."""

    return sorted({round(v, 4) for v in values if low + 1e-3 < v < high - 1e-3})


def _opacity(text: str) -> float:
    return 1.0 if text == "" else float(text)


# One element per step, words, name, connector, ruler time, terminal line and stage, by what it stands for.
ELEMENTS = """(() => { const g = window.__belloMap.graph, out = new Map();
    for (const [id, rec] of g.nodeRecs) out.set('step ' + id, rec.g);
    for (const [id, rec] of g.capRecs) out.set('words ' + id, rec.g);
    for (const [id, rec] of g.headRecs) out.set('name ' + id, rec.el);
    for (const [key, rec] of g.linkRecs) out.set('connector ' + key, rec.path);
    for (const [key, rec] of g.markRecs) out.set('time ' + key, rec.el);
    document.querySelectorAll('#termInner .tl[data-id]').forEach((el) => out.set('line ' + el.dataset.id, el));
    document.querySelectorAll('#stepper .step').forEach((el, i) => out.set('stage ' + i, el));
    for (const id of ['gSvg', 'gHeads', 'termInner', 'stepper']) out.set('#' + id, document.getElementById(id));
    return out; })()"""


def test_what_is_drawn_keeps_its_element_while_the_run_goes_on(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=1462, speed=60) as url, opened(browser, url) as page:
        _paused(page)
        page.click("#termSize")
        page.wait_for(f"document.getElementById('term').dataset.state === 'expanded' && {AT_REST}", message="the whole terminal")
        task = _node_id(page, "Task: build a Markdown table formatter")
        page.eval(f"document.querySelector({_js(_step_sel(task))}).focus(); window.__kept = {ELEMENTS}; 0")
        assert page.eval(f"document.activeElement === window.__kept.get('step ' + {_js(task)})"), "the keyboard is on the task's step"
        _play(page)
        page.wait_for(f"{ROWS} >= 8", timeout=30, message="the run went on: three more agents")
        _play(page)
        _paused(page)
        kept = page.eval(f"""(() => {{ const was = window.__kept, now = {ELEMENTS}, out = {{same: [], other: [], gone: [], added: []}};
            for (const [key, el] of was) (now.has(key) ? (now.get(key) === el ? out.same : out.other) : out.gone).push(key);
            for (const key of now.keys()) if (!was.has(key)) out.added.push(key);
            out.loose = out.same.filter((key) => !was.get(key).isConnected);
            out.focus = document.activeElement === was.get('step ' + {_js(task)});
            return out; }})()""")
        kinds = lambda keys: sorted({key.split(" ")[0] for key in keys})  # noqa: E731
        count = lambda keys, kind: sum(1 for key in keys if key.startswith(kind + " "))  # noqa: E731
        assert kept["other"] == [], "something that was already drawn got a new element"
        assert kept["loose"] == []
        # What is gone was taken away because it is no longer shown: a ruler time, a terminal line out of view.
        assert set(kinds(kept["gone"])) <= {"time", "line"}, kept["gone"]
        for kind, least in (("step", 15), ("words", 2), ("name", 5), ("connector", 6), ("stage", 5), ("line", 1)):
            assert count(kept["same"], kind) >= least, (kind, kept["same"])
        assert all(key in kept["same"] for key in ("#gSvg", "#gHeads", "#termInner", "#stepper"))
        # What came is new: three agents, their steps, words and connectors, and the terminal's new lines.
        for kind, least in (("step", 4), ("words", 3), ("name", 3), ("connector", 3), ("line", 3)):
            assert count(kept["added"], kind) >= least, (kind, kept["added"])
        assert kept["focus"], "the keyboard stayed on the same step"


# Injected before the page's own scripts: what the page shows at each of its first frames. A delay makes the
# run's data come after the page has drawn itself empty.
FIRST_FRAMES = """(() => {
  const real = window.fetch, delay = DELAY;
  if (delay) window.fetch = (url, options) => (String(url).includes('/api/map')
    ? new Promise((done) => setTimeout(done, delay)).then(() => real(url, options)) : real(url, options));
  const frames = window.__first = [];
  let left = 90;
  const tick = () => {
    const map = window.__belloMap;
    frames.push({drawn: !!(map && map.graph.geo && map.graph.geo.nodes.length), running: !!(map && map.graph.running),
      stages: document.querySelectorAll('#stepper .step').length, lines: document.querySelectorAll('#termInner .tl').length,
      way: document.body ? WAY : []});
    if (--left > 0) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
})();"""


@pytest.mark.parametrize("delay", [0, 150])
def test_the_first_drawing_shows_the_state_at_once_also_after_a_slow_answer(browser: Browser, tmp_path: Path, delay: int) -> None:
    live = tmp_path / "live"
    write_run(live)
    project, sample = _project("activity-story", tmp_path / "replayed")
    script = browser.call("Page.addScriptToEvaluateOnNewDocument",
                          source=FIRST_FRAMES.replace("DELAY", str(delay)).replace("WAY", ON_THE_WAY))["identifier"]
    try:
        for name, ctx in (("a finished run", serving(project, sample=sample)),
                          ("a replay opened midway", serving(project, sample=sample, until=1500)),
                          ("a live run", serving(live, live=True))):
            with ctx as url, opened(browser, url) as page:
                page.wait_for("window.__first.length >= 90", message="the first frames")
                frames = page.eval("window.__first")
                drawn = [i for i, frame in enumerate(frames) if frame["drawn"]]
                assert drawn and frames[-1]["lines"] > 0 and frames[-1]["stages"] == 5, (name, frames[-1])
                if delay:
                    assert any(frame["stages"] and not frame["drawn"] for frame in frames), f"{name}: the page stood empty before its data came"
                moving = [(i, frame["way"], frame["running"]) for i, frame in enumerate(frames) if frame["way"] or frame["running"]]
                assert moving == [], f"{name}: the first drawing moved"
    finally:
        browser.call("Page.removeScriptToEvaluateOnNewDocument", identifier=script)


# A step, its words and its connector that were not there before (window.__old), as they come in.
COMING_IN = """(() => { const g = window.__belloMap.graph, old = window.__old, out = {t: performance.now(), steps: {}, words: {}, links: {}};
    for (const [id, rec] of g.nodeRecs) { if (old.steps.has(id)) continue;
      const r = rec.g.firstElementChild.getBoundingClientRect();
      out.steps[id] = {opacity: rec.g.style.opacity, transform: rec.g.getAttribute('transform') || '', size: r.width,
        x: r.left + r.width / 2, y: r.top + r.height / 2}; }
    for (const [id, rec] of g.capRecs) if (!old.words.has(id)) out.words[id] = {opacity: rec.g.style.opacity};
    for (const [key, rec] of g.linkRecs) { if (old.links.has(key)) continue;
      const length = rec.path.getTotalLength(), a = rec.path.getPointAtLength(0), b = rec.path.getPointAtLength(length);
      out.links[key] = {to: rec.c.to, length, start: [a.x, a.y], end: [b.x, b.y], source: [rec.c.xf, rec.c.yf], goal: [rec.c.xt, rec.c.yt]}; }
    return out; })()"""


def test_a_new_step_fades_in_and_grows_its_connector_draws_in_from_its_source_and_its_words_fade_in(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    # Subagent 1's result arrives at 1268 s; nothing else changes around it.
    with serving(project, sample=sample, until=1262, speed=6) as url, opened(browser, url) as page:
        _paused(page)
        page.eval("""(() => { const g = window.__belloMap.graph;
            window.__old = {steps: new Set(g.nodeRecs.keys()), words: new Set(g.capRecs.keys()), links: new Set(g.linkRecs.keys())}; })(); 0""")
        _record(page, COMING_IN)
        frames = _played_until(page, "[...window.__belloMap.graph.nodeRecs.keys()].some((id) => !window.__old.steps.has(id))",
                               message="the result's step")
        step = _node_id(page, "Result from Subagent 1")
        # The step: from nothing to itself, from 0.7 of its size to its size, around its own middle.
        seen = [frame for frame in frames if step in frame["steps"]]
        mine = [frame["steps"][step] for frame in seen]
        assert not frames[0]["steps"] and len(mine) > 8, "the step was not there, then it was, for many frames"
        fade = [_opacity(s["opacity"]) for s in mine]
        assert fade[0] < 0.2 and _rising(fade) and max(fade) <= 1 and len(_between(fade)) >= 5, fade
        assert mine[-1]["opacity"] == "" and mine[-1]["transform"] == "", "arrived, it carries nothing"
        scale = [float(re.search(r"scale\(([\d.]+)\)", s["transform"]).group(1)) for s in mine if s["transform"]]
        assert 0.65 <= scale[0] <= 0.8 and _rising(scale) and max(scale) <= 1 and len(_between(scale, 0.7, 1.0)) >= 5, scale
        full = mine[-1]["size"]
        assert mine[0]["size"] == pytest.approx(scale[0] * full, abs=0.5) and _rising([s["size"] for s in mine], 0.01)
        assert all(abs(s["x"] - mine[-1]["x"]) < 1 and abs(s["y"] - mine[-1]["y"]) < 1 for s in mine), "it grows in place"
        arrived = next(frame["t"] for frame in seen if frame["steps"][step]["opacity"] == "")
        assert 150 <= arrived - seen[0]["t"] <= 1000, arrived - seen[0]["t"]
        # Its words fade in (a step that tells the story has words on the graph; another has none).
        words = [_opacity(frame["words"][step]["opacity"]) for frame in frames if step in frame["words"]]
        if words:
            assert words[0] < 0.3 and _rising(words) and len(_between(words)) >= 4 and words[-1] == 1, words
        # Its connector grows from its source, which stays where it is, to the step.
        key = next(key for key, link in frames[-1]["links"].items() if link["to"] == step)
        link = [(frame["t"], frame["links"][key]) for frame in frames if key in frame["links"]]
        lengths = [l["length"] for _, l in link]
        whole = lengths[-1]
        assert whole > 50 and lengths[0] < 0.15 * whole and _rising(lengths, 0.01) and len(_between(lengths, 0, whole)) >= 5, lengths
        source = link[-1][1]["source"]
        assert all(math.dist(l["start"], source) < 1 for _, l in link if l["length"] > 1), "the connector starts at its source"
        assert math.dist(link[-1][1]["end"], link[-1][1]["goal"]) < 1.5, "and ends at its step"
        grown = next(t for t, l in link if l["length"] >= whole - 0.01)
        assert 150 <= grown - link[0][0] <= 1000, grown - link[0][0]


# Where every row's name stands, and where the graph has drawn that row's steps, line and connectors; how far
# each step's words are from it; the sizes; the now line.
ROWS_AND_GRAPH = """(() => { const g = window.__belloMap.graph, geo = g.geo, out = {t: performance.now(), k: geo.k, rows: [], links: [], words: {}};
    const mid = (el) => { const r = el.getBoundingClientRect(); return (r.top + r.bottom) / 2; };
    const centres = [];
    geo.rows.forEach((row, i) => {
      const head = g.headRecs.get(row.agent.id);
      centres.push(head ? mid(head.el) : null);
      if (!head) return;
      const steps = geo.nodes.filter((n) => n.row === i && g.nodeRecs.has(n.id) && !g.nodeRecs.get(n.id).mark)
        .map((n) => mid(g.nodeRecs.get(n.id).g.lastElementChild));
      const lines = (g.lineRecs.get(row.agent.id) || []).filter((piece) => piece.path.getAttribute('d')).map((piece) => mid(piece.path));
      out.rows.push({id: row.agent.id, at: mid(head.el), opacity: head.el.style.opacity, steps, lines});
    });
    for (const rec of g.linkRecs.values()) {
      const a = centres[rec.c.rf], b = centres[rec.c.rt];
      if ((rec.draw && rec.draw.on) || a == null || b == null || rec.c.rf === rec.c.rt) continue;
      const r = rec.path.getBoundingClientRect();
      out.links.push([rec.key, r.top - Math.min(a, b), r.bottom - Math.max(a, b)]);
    }
    for (const [id, rec] of g.capRecs) { const step = g.nodeRecs.get(id);
      if (step) out.words[id] = rec.g.getBoundingClientRect().top - mid(step.g.lastElementChild); }
    // (the task has no words on the graph: the size of words is read from the first step that has them)
    const task = g.nodeRecs.get('n1'), words = g.capRecs.get('n1') || [...g.capRecs.values()][0];
    out.size = {step: task.g.firstElementChild.getBoundingClientRect().height,
      words: words ? parseFloat(words.g.firstElementChild.getAttribute('font-size')) : null,
      name: parseFloat(getComputedStyle(document.querySelector('#gHeads .gHeadText')).fontSize)};
    out.now = g.nowRec && g.nowRec.line ? g.nowRec.line.getBoundingClientRect().left : null;
    return out; })()"""


def _row(frame: dict, agent: str) -> dict | None:
    return next((row for row in frame["rows"] if row["id"] == agent), None)


def _assert_the_names_and_the_graph_are_in_step(frames: list[dict]) -> None:
    """At every frame a row's steps and line are level with its name, a connector spans its two rows, and a
    step's words stay with it."""

    for i, frame in enumerate(frames):
        for row in frame["rows"]:
            off = [round(y - row["at"], 2) for y in row["steps"] + row["lines"] if abs(y - row["at"]) > 1]
            assert not off, f"frame {i}: the steps or the line of {row['id']} are {off} px from its name"
        loose = [link for link in frame["links"] if abs(link[1]) > 1 or abs(link[2]) > 1]
        assert not loose, f"frame {i}: connectors off their rows: {loose}"
    first, last = frames[0]["words"], frames[-1]["words"]
    steady = [step for step in first if all(step in frame["words"] for frame in frames)]
    assert len(steady) >= 3  # (only the steps that tell the story have words)
    for step in steady:
        low, high = min(first[step], last[step]) - 1, max(first[step], last[step]) + 1
        away = [(i, round(frame["words"][step], 1)) for i, frame in enumerate(frames) if not low <= frame["words"][step] <= high]
        assert not away, f"the words of {step} left their step: {away} (from {first[step]:.1f} to {last[step]:.1f})"


def test_a_new_row_fades_in_while_the_names_and_the_graph_make_room_together(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    # The adversary's row arrives just after 1494 s, above the coder's: with few words on the graph the rows have room
    # to spare until then, and this is the arrival that makes the coder's row move a long way.
    with serving(project, sample=sample, until=1490, speed=8) as url, opened(browser, url) as page:
        _paused(page)
        assert page.eval(ROWS) == 6
        _record(page, ROWS_AND_GRAPH)
        frames = _played_until(page, f"{ROWS} >= 7", message="the seventh row")
        _assert_the_names_and_the_graph_are_in_step(frames)
        first, last = frames[0], frames[-1]
        was = {row["id"]: row["at"] for row in first["rows"]}
        # (the rows also grow a little smaller here: the sizes' own glide is the next test's)
        assert [row["id"] for row in last["rows"] if row["id"] not in was] == ["adversary"]
        # The rows that were there glide to their new places: many small steps, always the same way.
        moved = [agent for agent in was if abs(_row(last, agent)["at"] - was[agent]) > 20]
        assert "coder" in moved, moved
        for agent in moved:
            path = [_row(frame, agent)["at"] for frame in frames]
            assert _rising(path, 0.1) or _falling(path, 0.1), (agent, path)  # places are written to a tenth of a pixel
            assert len(_between(path, min(path[0], path[-1]), max(path[0], path[-1]))) >= 5, (agent, path)
        # The new row's name stands in its place from the start, and fades in once the others have begun to make room
        # (after three tenths of their time, which is a fifth of their way).
        mine = [(frame, _row(frame, "adversary")) for frame in frames if _row(frame, "adversary")]
        assert all(abs(row["at"] - mine[-1][1]["at"]) < 0.5 for _, row in mine), "the new name does not travel"
        fade = [_opacity(row["opacity"]) for _, row in mine]
        assert fade[0] == 0 and _rising(fade) and len(_between(fade)) >= 4 and mine[-1][1]["opacity"] == "", fade
        shows = next(frame for frame, row in mine if _opacity(row["opacity"]) > 0)
        done = abs(_row(shows, "coder")["at"] - was["coder"]) / abs(_row(last, "coder")["at"] - was["coder"])
        assert done >= 0.15, f"the new name showed when the coder's row had gone {done:.0%} of its way"


def test_sizes_change_smoothly_when_a_new_row_makes_the_rows_smaller(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    # The adversary's row arrives just after 1494 s: seven rows no longer fill the height at 1.35 times the normal size.
    with serving(project, sample=sample, until=1490, speed=4) as url, opened(browser, url) as page:
        _paused(page)
        assert page.eval(ROWS) == 6
        _record(page, ROWS_AND_GRAPH)
        frames = _played_until(page, f"{ROWS} >= 7", message="the seventh row")
        # (with words only on the story steps the rows need less height: they go from 1.35 to 1.2 times, the room kept
        # under the ruler for the words the mascot lifts over the top row taken; with the mascot switched off, to 1.25)
        assert frames[0]["k"] == pytest.approx(1.35) and frames[-1]["k"] == pytest.approx(1.2)
        _assert_the_names_and_the_graph_are_in_step(frames)
        # A step, its words and the names get smaller in many small steps.
        for what, least in (("step", 5), ("words", 1), ("name", 2)):  # (words shrink by only 0.2 px here, written to a tenth)
            sizes = [frame["size"][what] for frame in frames]
            assert sizes[0] > sizes[-1] and _falling(sizes, 0.05), (what, sizes)
            assert len(_between(sizes, sizes[-1], sizes[0])) >= least, (what, sizes)
        steps = [frame["size"]["step"] for frame in frames]
        assert max(a - b for a, b in zip(steps, steps[1:])) <= 0.4 * (steps[0] - steps[-1]), steps
        # The now line goes to its new place the same way.
        now = [frame["now"] for frame in frames if frame["now"] is not None]
        assert len({round(x, 1) for x in now}) >= 8, now
        assert max(abs(a - b) for a, b in zip(now, now[1:])) <= 0.4 * (max(now) - min(now)), now


# Where a row's line ends at a step that is not drawn (a subagent's result leaves from there): how far the end of
# the line is from the end of the connector, where that end is, and how far from the step at the connector's other end.
JOINTS = """(() => { const g = window.__belloMap.graph, geo = g.geo, out = {t: performance.now(), joints: {}};
    for (const rec of g.linkRecs.values()) {
      const c = rec.c, from = g.nodeRecs.has(c.from), to = g.nodeRecs.has(c.to);
      if (from === to || (rec.draw && rec.draw.on)) continue;
      const row = geo.rows[from ? c.rt : c.rf], x = from ? c.xt : c.xf, length = rec.path.getTotalLength();
      const end = rec.path.getPointAtLength(from ? length : 0).x, other = rec.path.getPointAtLength(from ? 0 : length).x;
      for (const piece of (row && g.lineRecs.get(row.agent.id)) || []) {
        const d = /^M(-?[\\d.]+) -?[\\d.]+H(-?[\\d.]+)$/.exec(piece.path.getAttribute('d') || '');
        if (!d) continue;
        for (const [laid, shown] of [[piece.seg.x1, +d[1]], [piece.seg.x2, +d[2]]]) {
          if (Math.abs(laid - x) < 0.01) out.joints[rec.key] = {gap: end - shown, at: end, by: end - other, source: !from};
        }
      }
    }
    return out; })()"""


def test_a_line_that_ends_where_a_connector_leaves_stays_joined_to_it_while_the_steps_shift(browser: Browser, tmp_path: Path) -> None:
    # Each subagent's turn ends with its result here, so its line ends at the step, not drawn, that its result leaves from.
    # The adversary's row arrives just after 1494 s and the whole graph grows smaller (1.35 to 1.25 times): every step
    # moves left, the results' joints with them. (In Story mode the steps carry so few words now that new results
    # no longer push the ones before them.)
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=1490, speed=4) as url, opened(browser, url) as page:
        _paused(page)
        _record(page, JOINTS)
        frames = _played_until(page, f"{ROWS} >= 7 && {AT_REST}", message="the seventh row, at rest")
        seen: dict[str, list[dict]] = {}
        for frame in frames:
            for key, joint in frame["joints"].items():
                seen.setdefault(key, []).append(joint)
        # (here the lines that end where a connector leaves or arrives: both kinds must stay joined)
        results = dict(seen)
        assert len(results) >= 2 and len(frames) > 20, (len(frames), {key: len(joints) for key, joints in seen.items()})
        # At every frame the line ends where its connector begins.
        apart = [(key, round(joint["gap"], 1)) for key, joints in seen.items() for joint in joints if abs(joint["gap"]) > 0.5]
        assert not apart, f"lines and their connectors came apart: {apart[:20]}"
        # Meanwhile they went a long way together, in many small steps,
        ways = {key: [joint["at"] for joint in joints] for key, joints in results.items()}
        far = {key: way for key, way in ways.items() if max(way) - min(way) > 30}
        assert far, {key: round(max(way) - min(way), 1) for key, way in ways.items()}
        for key, way in far.items():
            assert len(_between(way, min(way), max(way))) >= 6, (key, way)
            assert max(abs(a - b) for a, b in zip(way, way[1:])) <= 0.4 * (max(way) - min(way)), (key, way)
        # and where the layout put the joint at another distance from the step its result goes to, it glided there.
        ways = {key: [joint["by"] for joint in joints] for key, joints in results.items()}
        closer = {key: way for key, way in ways.items() if max(way) - min(way) > 8}
        # (at this moment both ends of each connector move together: a joint that does change its distance glides)
        for key, way in closer.items():
            assert len(_between(way, min(way), max(way))) >= 5, (key, way)
            assert max(abs(a - b) for a, b in zip(way, way[1:])) <= 0.4 * (max(way) - min(way)), (key, way)


def _assert_crossfade(pairs: list[tuple[float, float]], what: str, *, whole: bool = True) -> None:
    """The old fades out while the new fades in, both through the middle; together they stay whole."""

    old, new = [a for a, _ in pairs], [b for _, b in pairs]
    assert len(pairs) >= 5 and _falling(old) and _rising(new), (what, pairs)
    assert len(_between(old)) >= 4 and len(_between(new)) >= 4, (what, pairs)
    if whole:
        assert all(abs(a + b - 1) < 0.02 for a, b in pairs), (what, pairs)


# One step's words, and what is left of words that were there before.
WORDS = """(() => { const g = window.__belloMap.graph, rec = g.capRecs.get(STEP), step = g.nodeRecs.get(STEP);
    return {t: performance.now(), words: rec ? [rec.g.textContent, rec.g.style.opacity] : null,
      ghosts: [...document.querySelectorAll('#gSvg .dWords .dGhost')].map((e) => [e.textContent, e.style.opacity]),
      kept: !!rec && !!step && rec.g === window.__kept.get('words ' + STEP) && step.g === window.__kept.get('step ' + STEP)}; })()"""


def test_a_description_that_arrives_crossfades_the_words_in_place(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "live"
    write_run(project)
    keys = NS.keys(project)
    with serving(project, live=True) as url, opened(browser, url) as page:
        step = _node_id(page, "Spawn 2 subagents")
        page.wait_for(AT_REST, message="the page at rest")
        assert page.eval(f"window.__belloMap.graph.capRecs.get({_js(step)}).g.textContent").startswith("The coder splits")  # (lines join without a space)
        page.eval(f"window.__kept = {ELEMENTS}; 0")
        _record(page, WORDS.replace("STEP", _js(step)))
        NS.write(project, NS.record(steps=[{"key": keys["Spawn 2 subagents"]["key"], "title": "The coder hands out two parts",
                                            "summary": "The coder gave two helpers a part each."}]))
        page.wait_for(f"{STEP_TITLE}({_js(step)}) === 'The coder hands out two parts' && {AT_REST}", timeout=10, message="the new words, arrived")
        frames = _recorded(page)
        assert all(frame["kept"] for frame in frames), "the step and its words keep their elements"
        pairs = [(float(ghost[1]), _opacity(frame["words"][1])) for frame in frames for ghost in frame["ghosts"] if "splits" in ghost[0]]
        _assert_crossfade(pairs, "the words")
        assert all("The coder hands" in frame["words"][0] for frame in frames if frame["ghosts"]), "the new words stand where the old ones fade"
        assert frames[-1]["ghosts"] == [] and frames[-1]["words"][1] == "" and "The coder hands" in frames[-1]["words"][0]


# The completion review's step as its verdict comes: the step's old look, its old words, its agent's old status
# and the old "next: ..." fade out while the new ones fade in.
VERDICT = """(() => { const g = window.__belloMap.graph, op = (e) => e.style.opacity, step = g.nodeRecs.get(STEP), words = g.capRecs.get(STEP);
    const head = document.querySelector('#gHeads .gHead[data-agent="completion"]');
    return {t: performance.now(),
      look: step ? [...step.g.querySelectorAll('.dGhost')].map(op) : [],
      words: words ? [words.g.textContent, op(words.g)] : null,
      wordGhosts: [...document.querySelectorAll('#gSvg .dWords .dGhost')].map((e) => [e.textContent, op(e)]),
      state: head ? [...head.querySelectorAll('.gHeadState, .gHeadGhost')].map((e) => [e.classList.contains('gHeadGhost'), e.textContent, op(e)]) : [],
      next: [...document.querySelectorAll('#gSvg .dOver text')].filter((e) => e.textContent.startsWith('next'))
        .map((e) => [e.classList.contains('dGhost'), e.textContent, op(e)])}; })()"""


def test_a_verdict_changes_its_step_its_words_the_status_and_what_comes_next_by_crossfading(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    # The completion review checks from 1466 s and accepts at 1494 s; the adversary starts right after.
    with serving(project, sample=sample, until=1480, speed=4) as url, opened(browser, url) as page:
        _paused(page)
        step = page.eval(f"{GEO}.nodes.find((n) => n.agent === 'completion' && n.kind === 'verdict').id")
        assert "checking" in page.eval(f"window.__belloMap.graph.capRecs.get({_js(step)}).g.textContent")
        _record(page, VERDICT.replace("STEP", _js(step)))
        frames = _played_until(page, f"{ROWS} >= 7", message="the verdict and the adversary's row")
        # The step's look: the running ring fades out over the mark of the verdict.
        look = [float(frame["look"][0]) for frame in frames if frame["look"]]
        assert len(look) >= 5 and look[0] > 0.8 and look[-1] < 0.25 and _falling(look) and len(_between(look)) >= 4, look
        # Its words.
        pairs = [(float(ghost[1]), _opacity(frame["words"][1])) for frame in frames for ghost in frame["wordGhosts"] if "checking" in ghost[0]]
        _assert_crossfade(pairs, "the verdict's words")
        assert "accepts" in frames[-1]["words"][0] and frames[-1]["words"][1] == ""
        # The status under the completion review's name.
        status = [(float(old[2]), _opacity(new[2])) for frame in frames
                  for old in frame["state"] if old[0] and old[1] == "checking"
                  for new in frame["state"] if not new[0] and new[1] == "accepted the work"]
        _assert_crossfade(status, "the status")
        # "next: ..." beside the now line.
        coming = [(float(old[2]), _opacity(new[2])) for frame in frames
                  for old in frame["next"] if old[0] and old[1] == "next: Adversary"
                  for new in frame["next"] if not new[0] and new[1] == "next: Follow-up"]
        _assert_crossfade(coming, "what comes next")
        last = frames[-1]
        assert last["look"] == [] and last["wordGhosts"] == [] and [s[:2] for s in last["state"]] == [[False, "accepted the work"]]
        assert [n[:2] for n in last["next"]] == [[False, "next: Follow-up"]]


# The one way things move (motion.js): an offset from where a thing belongs that goes to nothing by elapsed time.

def test_a_move_goes_by_elapsed_time_and_a_new_end_takes_it_on_from_its_place_and_speed(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        got = page.eval("""(() => { const Off = window.__belloMap.graph.scrollOff.constructor, out = {};
            const path = (off, from, to, n) => Array.from({length: n + 1}, (_, i) => off.at(from + (to - from) * i / n));
            // 100 px to go in 300 ms, from rest
            let off = new Off().push(0, 100, 300);
            out.rest = {speed: off.speed(0), half: off.at(150), halfSpeed: off.speed(150), path: path(off, 0, 300, 60), on: off.on};
            // the same on a display with half the frames: where a thing is depends on the time alone
            off = new Off().push(0, 100, 300);
            out.sparse = path(off, 0, 300, 30);
            // mid-way the end moves 60 px further: 110 px to go from where it is, at the speed it has
            off = new Off().push(0, 100, 300);
            off.push(150, 60, 300);
            out.further = {speed: off.speed(150), path: path(off, 150, 450, 60), on: off.on};
            // mid-way the end moves 150 px the other way: 100 px back, from rest
            off = new Off().push(0, 100, 300);
            off.push(150, -150, 300);
            out.back = {speed: off.speed(150), path: path(off, 150, 450, 60), on: off.on};
            // mid-way the end comes 45 px nearer: the 5 px left are gone more slowly, and not past the end
            off = new Off().push(0, 100, 300);
            off.push(150, -45, 300);
            out.nearer = {speed: off.speed(150), path: path(off, 150, 450, 60)};
            // the end comes to where the thing is, or there is no time to move in: it is there
            off = new Off().push(0, 100, 300);
            off.push(150, -50, 300);
            out.there = [off.on, off.at(151)];
            out.atOnce = [new Off().push(0, 100, 0).on, new Off().set(0, 1, 0).on];
            // a fade: all of it until its start, an eighth left at half time
            off = new Off().set(0, 1, 200);
            out.fade = {early: off.at(-50), half: off.at(100), path: path(off, 0, 200, 40)};
            return out; })()""")
        rest, further, back, nearer, fade = (got[name] for name in ("rest", "further", "back", "nearer", "fade"))
        assert rest["path"][0] == 100 and rest["speed"] == 0 and rest["path"][-1] == 0 and not rest["on"]
        assert rest["half"] == pytest.approx(50) and rest["halfSpeed"] == pytest.approx(-0.5)
        assert _falling(rest["path"]) and len(_between(rest["path"], 0, 100)) == 59
        assert got["sparse"] == pytest.approx(rest["path"][::2])
        assert further["path"][0] == pytest.approx(110) and further["speed"] == pytest.approx(rest["halfSpeed"])
        assert _falling(further["path"]) and min(further["path"]) == 0 == further["path"][-1] and not further["on"], "one time after the new end, no queue"
        assert back["path"][0] == pytest.approx(-100) and back["speed"] == 0
        assert _rising(back["path"]) and max(back["path"]) == 0 == back["path"][-1] and not back["on"]
        assert nearer["path"][0] == pytest.approx(5) and nearer["speed"] == pytest.approx(-0.05)
        assert _falling(nearer["path"]) and min(nearer["path"]) == 0 == nearer["path"][-1]
        assert got["there"] == [False, 0] and got["atOnce"] == [False, False]
        assert fade["early"] == 1 and fade["half"] == pytest.approx(0.125) and _falling(fade["path"]) and fade["path"][-1] == 0


def test_one_frame_loop_serves_all_that_moves_and_stops_when_all_has_arrived(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(AT_REST, message="the page at rest")
        got = page.eval("""(async () => { const motion = await import('/static/motion.js');
            const real = window.requestAnimationFrame;
            let asked = 0;
            window.requestAnimationFrame = (fn) => { asked++; return real.call(window, fn); };
            try {
              const calls = {a: 0, b: 0, c: 0}, times = [];
              const never = () => { calls.c++; };
              await new Promise((done) => {
                motion.run((now) => { calls.a++; times.push(now); return calls.a < 3; });           // three frames
                motion.run(() => { if (++calls.b < 6) return true; done(); return false; });       // six frames
                motion.run(never);
                motion.stop(never);                                                                // taken back at once
              });
              const during = asked;
              await new Promise((done) => setTimeout(done, 250));
              return {same: motion.motion === window.__belloMap.motion, calls, during, after: asked - during,
                rising: times.every((t, i) => i === 0 || t > times[i - 1])};
            } finally { window.requestAnimationFrame = real; }
          })()""")
        assert got["same"], "the page's own loop"
        assert got["calls"] == {"a": 3, "b": 6, "c": 0} and got["rising"]
        assert got["during"] == 6, "one frame asked for per frame, however many things move"
        assert got["after"] == 0, "and none once all has arrived"


# A frame's own time, the time the graph was last moved for, whether it moves, and which drawing it shows.
TIMES = """(() => { const g = window.__belloMap.graph; return {time, moved: g.lastT, on: !!g.running, drawing: g.pass}; })()"""


def test_a_frame_that_draws_a_change_moves_what_is_on_its_way_for_its_own_time_as_every_frame_does(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=1462, speed=8) as url, opened(browser, url) as page:
        _paused(page)
        _record(page, TIMES)
        frames = _played_until(page, f"{ROWS} >= 7", message="two more rows")
        # A frame is written down before the page's work in it: it tells what the frame before did.
        moving = [(a, b) for a, b in zip(frames, frames[1:]) if b["on"]]
        drew = [(a, b) for a, b in moving if a["on"] and a["drawing"] != b["drawing"]]
        assert len(moving) >= 100 and len(drew) >= 10, (len(moving), len(drew))
        # The time the story and the layout took is no part of anything's way: things would stand a few
        # milliseconds further than the frames before and after have them.
        late = [round(b["moved"] - a["time"], 2) for a, b in moving if abs(b["moved"] - a["time"]) > 0.01]
        assert not late, late


# Every row's name: where it stands and where it belongs; the view, where Follow takes it and how far it can go; what
# is fading out.
BURST = """(() => { const g = window.__belloMap.graph, box = document.getElementById('gScroll');
    const top = document.getElementById('gHeads').getBoundingClientRect().top;
    const out = {t: performance.now(), now: g.lastNow, rows: {}, left: box.scrollLeft, goal: g.scrollGoal, gliding: g.scrollOff.on,
      end: box.scrollWidth - box.clientWidth, follow: g.follow, fading: g.fading.size, way: WAY.length,
      ghosts: document.querySelectorAll('#gSvg .dGhost, #gSvg .dGone, #gHeads .gHeadWas, #gHeads .gHeadGhost').length};
    for (const row of g.geo.rows) { const head = g.headRecs.get(row.agent.id);
      if (!head) continue;
      const r = head.el.getBoundingClientRect();
      out.rows[row.agent.id] = [(r.top + r.bottom) / 2 - top, row.y]; }
    return out; })()"""

# The drawn page in one form: every element of the graph, the names and the stages with its attributes and text.
CANON = """(() => { const out = [];
    const walk = (el, depth) => {
      const attrs = [...el.attributes].filter((a) => !(a.name === 'style' && !a.value.trim()) && a.name !== 'tabindex')
        .map((a) => a.name + '=' + a.value).sort();
      const text = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.nodeValue).join('');
      out.push('  '.repeat(depth) + el.tagName + ' ' + attrs.join(' ') + (text ? ' "' + text + '"' : ''));
      for (const child of el.children) walk(child, depth + 1);
    };
    for (const id of ['gSvg', 'gHeads', 'stepper']) walk(document.getElementById(id), 0);
    return out; })()"""

PACE = {10: 0.7, 30: 0.55, 100: 0.4}  # what moves takes less time in a fast replay


def _slow(page: Browser, times: float) -> None:
    """Everything that moves takes ``times`` as long as at a replay's normal speed: a change that follows another
    then finds it mid-way for certain."""

    page.eval(f"window.__belloMap.graph.pace = () => {times}; 0")


# With `slow`, a move takes 0.9 s: on the wide run the next subagent's row then always arrives (about 0.5 s later
# at 30x) while the rows are still making room for the one before.
@pytest.mark.parametrize("kind,until,speed,rows,slow", [("fanout", 55, 10, 11, 0), ("fanout", 20, 30, 0, 0), ("fanout", 20, 100, 0, 0),
                                                        ("activity-story", 1262, 100, 0, 0), ("fanout", 20, 30, 0, 3)])
def test_a_burst_of_changes_takes_what_moves_on_from_where_it_is_and_ends_as_the_page_drawn_at_once(
        browser: Browser, tmp_path: Path, kind: str, until: int, speed: int, rows: int, slow: int) -> None:
    project, sample = _project(kind, tmp_path)
    with serving(project, sample=sample, until=until, speed=speed) as url, opened(browser, url, width=NARROW) as page:
        _paused(page)
        if slow:
            _slow(page, slow)
        pace = slow or PACE[speed]
        _record(page, BURST.replace("WAY", ON_THE_WAY))
        if rows:
            frames = _played_until(page, f"{ROWS} >= {rows}", timeout=60, message=f"{rows} rows")
        else:
            _play(page)
            page.wait_for(f"{ENDED} && {STATUS} === 'Finished'", timeout=90, message="the end of the run")
            page.wait_for(AT_REST, message="all arrived")
            frames = _recorded(page)
        status = page.eval(STATUS)
        # Things moved, and what fades out never piled up.
        assert len(frames[-1]["rows"]) > len(frames[0]["rows"]) and sum(1 for frame in frames if frame["way"]) >= 20
        assert max(frame["fading"] for frame in frames) <= 30 and max(frame["ghosts"] for frame in frames) <= 30
        # All had arrived soon after the last change: nothing waited in a queue.
        changed = [b["t"] for a, b in zip(frames, frames[1:]) if a["now"] != b["now"]]
        late = [frame["t"] - changed[-1] for frame in frames if frame["way"] and frame["t"] - changed[-1] > 800 * max(1, pace)]
        assert not late, late
        # A row goes from where it is towards where it belongs, also when that changes mid-way: never back beyond
        # where it was, never past its place, and there one move's time after its place last changed.
        retargets, gliding, since = 0, 0, {}
        for i, (prev, frame) in enumerate(zip(frames, frames[1:]), 1):
            gliding += any(abs(at - goal) > 2 for at, goal in frame["rows"].values())
            for agent, (at, goal) in frame["rows"].items():
                if agent not in prev["rows"]:
                    since[agent] = frame["t"]
                    continue
                was, was_goal = prev["rows"][agent]
                if abs(goal - was_goal) > 0.5:
                    since[agent] = frame["t"]
                    retargets += abs(was - was_goal) > 2
                low, high = min(was, was_goal, goal) - 0.6, max(was, was_goal, goal) + 0.6
                assert low <= at <= high, f"frame {i}: {agent} at {at:.1f}, was at {was:.1f} going to {was_goal:.1f}, now to {goal:.1f}"
                if frame["t"] - since.get(agent, frames[0]["t"]) > 300 * pace + 100:
                    assert abs(at - goal) <= 0.6, f"frame {i}: {agent} still {at - goal:.1f} px from its place"
        assert gliding >= 10, "the rows were seen on their way"
        # Follow stays on through its own scrolls, and the view goes towards where Follow takes it.
        assert all(frame["follow"] for frame in frames)
        for i, (prev, frame) in enumerate(zip(frames, frames[1:]), 1):
            if frame["gliding"]:
                # As for the rows: where Follow took it in the frame before counts too (the view goes on from where it
                # is when the goal changes mid-way); a view that was not gliding was going nowhere but where it was.
                was, was_goal, goal = prev["left"], prev["goal"] if prev["gliding"] else prev["left"], frame["goal"]
                assert min(was, was_goal, goal) - 1 <= frame["left"] <= max(was, was_goal, goal) + 1, (i, prev, frame)
        if slow:
            assert retargets >= 3, "a row's place changed while it was on its way"
            assert sum(1 for a, b in zip(frames, frames[1:]) if a["gliding"] and b["gliding"] and a["goal"] != b["goal"]) >= 3, \
                "the view's goal changed while it was on its way"
        # A glide ends where it was going, or where the graph ends when that got narrower meanwhile (as it does when
        # the run ends: the view is then moved by the browser, and no glide of the page's own takes it there).
        # (A graph that never got wider than its view gives Follow nothing to glide to.)
        ended = [frame for prev, frame in zip(frames, frames[1:]) if prev["gliding"] and not frame["gliding"]]
        if any(frame["end"] > 1 for frame in frames):
            assert ended and all(abs(frame["left"] - min(frame["goal"], frame["end"])) <= 1 for frame in ended), ended
        if kind == "fanout" and not rows:
            assert frames[-1]["left"] > 300 and abs(frames[-1]["left"] - frames[-1]["end"]) <= 1, "the view went with the run"
        # The page that was watched is the page drawn at once. (The mascot is no part of the run: a stroll that a paused
        # replay ends leaves it on the step nearest to a spot picked at random, and the words of a top-row step it sits on
        # rise over it. It sits first where a page drawn at once seats it.)
        page.eval("(() => { const m = window.__belloMap.mascot(), g = window.__belloMap.graph; m.halt(); "
                  "m.settle(m.target(g.geo) || g.geo.nodes[0].id, true); })(); 0")
        page.wait_for(AT_REST, message="the mascot where a page drawn at once seats it")
        played, left = page.eval(CANON), page.eval("document.getElementById('gScroll').scrollLeft")
        _reload(page)
        page.wait_for(f"{STATUS} === {_js(status)} && {AT_REST}", message="the page drawn at once")
        fresh = page.eval(CANON)
        other = [(a, b) for a, b in zip(played, fresh) if a != b]
        assert len(played) == len(fresh) and not other, other[:5]
        assert abs(page.eval("document.getElementById('gScroll').scrollLeft") - left) <= 1


# The words of each step of window.__steps, and what is left of the words it showed before.
BATCH = """(() => { const g = window.__belloMap.graph, out = {t: performance.now(), words: {}, fading: g.fading.size};
    for (const id of window.__steps) { const rec = g.capRecs.get(id);
      out.words[id] = rec ? [rec.g.textContent, rec.g.style.opacity, rec.g === window.__kept.get('words ' + id)] : null; }
    out.ghosts = [...document.querySelectorAll('#gSvg .dWords .dGhost')].map((e) => [e.textContent, e.style.opacity]);
    return out; })()"""

# Eight steps whose words on the graph are the describer's once it has described them.
DESCRIBED = ["Spawn 2 subagents", "Result from Subagent 2", "Triage: repeated failure, wake the runtime", "Runtime steps in (wake #236)",
             "Read the runtime intervention", "Result from Subagent 1", "Run node test/format.test.js", "Declare ready"]


def test_eight_descriptions_at_once_crossfade_together_and_eight_more_mid_way_go_on_from_what_is_shown(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "live"
    write_run(project)
    keys = NS.keys(project)

    def batch(word: str) -> dict:
        return NS.record(steps=[{"key": keys[title]["key"], "title": f"{word}{i} lands", "summary": f"{word} {i}."}
                                for i, title in enumerate(DESCRIBED)])

    with serving(project, live=True) as url, opened(browser, url) as page:
        page.wait_for(AT_REST, message="the page at rest")
        every = [_node_id(page, title) for title in DESCRIBED]
        assert len(set(every)) == 8
        # (only the steps that tell the story have words on the graph: the others are described all the same)
        index = {step: i for i, step in enumerate(every)}
        steps = [step for step in every if page.eval(f"window.__belloMap.graph.capRecs.has({_js(step)})")]
        assert len(steps) >= 3, steps
        shows = lambda word: (f"{json.dumps(steps)}.every((id) => window.__belloMap.graph.capRecs.get(id).g.textContent"  # noqa: E731
                              f".includes({_js(word)} + {json.dumps(index)}[id]))")
        _slow(page, 4)  # a crossfade takes 0.8 s: the second batch finds the first mid-way for certain
        page.eval(f"window.__steps = {json.dumps(steps)}; window.__kept = {ELEMENTS}; 0")
        before = page.eval("window.__steps.map((id) => window.__belloMap.graph.capRecs.get(id).g.textContent)")
        _record(page, BATCH)
        NS.write(project, batch("Alpha"))
        page.wait_for(shows("Alpha"), timeout=10, message="the first eight descriptions")
        NS.write(project, batch("Omega"))
        page.wait_for(f"{shows('Omega')} && {AT_REST}", timeout=10, message="the second eight, arrived")
        frames = _recorded(page)
        assert max(len(frame["ghosts"]) for frame in frames) <= 16 and max(frame["fading"] for frame in frames) <= 24
        took_over = []
        for k, step in enumerate(steps):
            i = index[step]
            before_i = before[k]
            assert all(frame["words"][step][2] for frame in frames), f"{step}: the words keep their element"
            first, second = [], []
            for frame in frames:
                text, shown = frame["words"][step][0], _opacity(frame["words"][step][1])
                old = [float(ghost[1]) for ghost in frame["ghosts"] if ghost[0] == before_i]
                mid = [float(ghost[1]) for ghost in frame["ghosts"] if f"Alpha{i}" in ghost[0]]
                assert len(old) <= 1 and len(mid) <= 1, (step, frame["ghosts"])
                if f"Alpha{i}" in text:
                    first.append((frame["t"], old[0] if old else 0.0, shown))
                elif f"Omega{i}" in text:
                    second.append((frame["t"], old[0] if old else 0.0, mid[0] if mid else 0.0, shown))
                else:
                    assert text == before_i and shown == 1 and not old and not mid, (step, frame)
            # The first batch: the old words fade out as the new ones fade in, and together they stay whole.
            assert first and all(abs(old + new - 1) < 0.02 for _, old, new in first), (step, first)
            # The second batch comes while they do: what the first words showed fades out from there (not from all
            # of itself again), the oldest words go on fading, the newest fade in; together never more than whole.
            assert len([1 for _, old, mid, _ in second if old > 0 and mid > 0]) >= 5, (step, second)
            assert 0.05 < second[0][1] < 0.95, f"{step}: the second batch came mid-way ({second[0]})"
            assert first[-1][2] - 0.02 <= second[0][2] <= first[-1][2] + 0.25, f"{step}: {first[-1]} then {second[0]}"
            assert second[0][3] < 0.1, (step, second[0])
            assert _falling([old for _, old, _ in first] + [old for _, old, _, _ in second]), (step, "the oldest words")
            assert _falling([mid for _, _, mid, _ in second]) and _rising([new for _, _, _, new in second]), (step, second)
            assert all(old + mid + new < 1.02 for _, old, mid, new in second), (step, second)
            assert second[-1][1:] == (0.0, 0.0, 1.0) and len(_between([new for _, _, _, new in second])) >= 8
            took_over.append(second[0][0])
        # All eight together, and all there one crossfade's time after the second batch: nothing queued.
        assert max(took_over) - min(took_over) < 1, took_over
        done = next(frame["t"] for frame in frames if frame["t"] > took_over[0] and not frame["ghosts"])
        assert done - took_over[0] <= 800 + 150, done - took_over[0]
        played = page.eval(CANON)
        _reload(page)
        page.wait_for(f"{shows('Omega')} && {AT_REST}", message="the page drawn at once")
        assert page.eval(CANON) == played, "the page that was watched is the page drawn at once"


# Follow's own scroll: where the view is, where Follow takes it, and whether Follow is on.
VIEW = """(() => { const g = window.__belloMap.graph, box = document.getElementById('gScroll');
    return {t: performance.now(), left: box.scrollLeft, top: box.scrollTop, goal: g.scrollGoal, gliding: g.scrollOff.on, follow: g.follow,
      pressed: document.getElementById('gFollow').getAttribute('aria-pressed') === 'true'}; })()"""
LEFT = "document.getElementById('gScroll').scrollLeft"


def _follow_from(page: Browser, away: float) -> float:
    """The view put ``away`` px to the left of where Follow keeps it (which is given back), with Follow off; then the
    page is written down at every frame and Follow is switched on with its button (by script: no pointer moves)."""

    page.wait_for(f"{FOLLOW} && {LEFT} > {away} && {AT_REST}", message="following a run wider than the view")
    home = page.eval(LEFT)
    page.eval(f"(() => {{ const g = window.__belloMap.graph; g.setFollow(false); g.setScroll({home} - {away}); }})(); 0")
    page.wait_for(NEXT_FRAMES)
    assert not page.eval(FOLLOW) and page.eval(LEFT) == home - away
    _record(page, VIEW)
    page.eval("document.getElementById('gFollow').click(); 0")
    return home


def test_follow_glides_to_now_and_its_own_scroll_never_turns_it_off(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, until=240) as url, opened(browser, url, width=NARROW) as page:
        home = _follow_from(page, 300)
        page.wait_for(f"{FOLLOW} && {AT_REST}", message="Follow has brought now back")
        frames = _recorded(page)
        glide = frames[next(i for i, frame in enumerate(frames) if frame["follow"]):]
        lefts = [frame["left"] for frame in glide]
        assert all(frame["follow"] and frame["pressed"] for frame in glide), "Follow stays on while the page scrolls itself"
        assert lefts[0] < home - 250 and _rising(lefts) and max(lefts) <= home and lefts[-1] == home, lefts
        assert len(_between(lefts, home - 300, home)) >= 5, lefts
        assert max(b - a for a, b in zip(lefts, lefts[1:])) <= 0.4 * 300, lefts
        arrived = next(frame["t"] for frame in glide if frame["left"] == home)
        assert 150 <= arrived - glide[0]["t"] <= 800, arrived - glide[0]["t"]
        assert all(frame["goal"] == home for frame in glide if frame["gliding"]) and not glide[-1]["gliding"]

        # The same four times as slowly, and the main thread is blocked in the middle of it: the page's own scroll
        # events arrive late, and Follow stays on.
        _slow(page, 4)
        home = _follow_from(page, 300)
        page.wait_for(f"window.__belloMap.graph.scrollOff.on && {LEFT} > {home - 280}", message="the glide under way")
        page.eval("(() => { window.__frameClock.late(150); const until = Date.now() + 150; while (Date.now() < until) { /* the main thread is blocked */ } })(); 0")
        page.wait_for(f"{FOLLOW} && {AT_REST}", message="Follow has brought now back again")
        frames = _recorded(page)
        glide = frames[next(i for i, frame in enumerate(frames) if frame["follow"]):]
        lefts = [frame["left"] for frame in glide]
        assert all(frame["follow"] and frame["pressed"] for frame in glide), "Follow stays on when its own scroll arrives late"
        assert max(b["t"] - a["t"] for a, b in zip(glide, glide[1:])) >= 120, "a frame was late"
        assert _rising(lefts) and max(lefts) <= home and lefts[-1] == home and len(_between(lefts, home - 300, home)) >= 20, lefts
        arrived = next(frame["t"] for frame in glide if frame["left"] == home)
        assert 900 <= arrived - glide[0]["t"] <= 1700, "the glide took its own time, not the time of its frames"


@pytest.mark.parametrize("how,height,away", [("wheel", 900, 300), ("wheel", 1300, 150), ("drag", 900, 300)])
def test_a_persons_pan_in_the_middle_of_follows_glide_stops_it_at_once_and_turns_follow_off(
        browser: Browser, tmp_path: Path, how: str, height: int, away: int) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, until=240) as url, opened(browser, url, width=NARROW, height=height) as page:
        _slow(page, 10)  # the glide takes three seconds: the pan comes in the middle of it for certain
        home = _follow_from(page, away)
        page.wait_for(f"window.__belloMap.graph.scrollOff.on && {LEFT} > {home - away + 15}", message="the glide under way")
        box = page.rect("#gScroll")
        sideways = page.eval("(() => { const b = document.getElementById('gScroll'); return b.scrollHeight <= b.clientHeight + 2; })()")
        assert sideways == (height == 1300), "in the higher window the rows fit, and a wheel pans sideways"
        before = page.eval(VIEW)
        assert before["follow"] and before["gliding"] and before["goal"] == home and before["left"] < home - 100
        if how == "wheel":
            # the rows do not fit the height: the wheel scrolls them down; they fit: it pans to the left
            page.wheel(box["x"], box["y"], -100 if sideways else 200)
            least = most = -100 if sideways else 0
        else:
            # a pan starts from where the view is when the pointer is pressed, or (when the page's own scroll has
            # gone on since) when it has gone its first 5 px
            page.drag_to(box["x"] + 200, box["y"] - 100, box["x"] + 320, box["y"] - 100, steps=24)
            least, most = -120, -115
        page.wait_for(f"!{FOLLOW} && document.getElementById('gFollow').getAttribute('aria-pressed') === 'false'",
                      message=f"a {how} turns Follow off")
        parked = page.wait_still(f"[{LEFT}, document.getElementById('gScroll').scrollTop]", message="the view where the person put it")
        page.wait_for("new Promise((d) => setTimeout(() => d(true), 500))")
        after = page.eval(VIEW)
        # (from the first frame with Follow on: the recording starts before the click on Follow, and a frame drawn
        # before the click is written down with Follow still off)
        frames = _recorded(page)
        frames = frames[next(i for i, frame in enumerate(frames) if frame["follow"]):]
        # The glide stopped where it was (it had gone on a little since `before`), and the person's own move counted
        # from there: the view never went on to where Follow was taking it.
        assert before["left"] + least - 1 <= after["left"] <= before["left"] + most + 15, (before, after)
        assert [after["left"], after["top"]] == parked and not after["follow"] and not after["gliding"] and not after["pressed"]
        assert (after["top"] > 50) == (how == "wheel" and not sideways), after
        off = next(i for i, frame in enumerate(frames) if not frame["follow"])
        assert all(not frame["follow"] and not frame["gliding"] and not frame["pressed"] for frame in frames[off:]), "off, and it stays off"
        assert all(frame["follow"] and frame["gliding"] for frame in frames[1:off]), "on and gliding until then"
        assert frames[off]["t"] - before["t"] < 400, "at once"
        assert max(frame["left"] for frame in frames[off:]) <= before["left"] + 15, "the view went no further towards now"
        assert page.eval(AT_REST), "and nothing moves any more"
        # Follow, switched on again, brings now back, and leaves the rows as far down as the person scrolled them.
        page.eval("document.getElementById('gFollow').click(); 0")
        page.wait_for(f"{FOLLOW} && {AT_REST} && {LEFT} === {home}", message="Follow brings now back")
        page.wait_for("new Promise((d) => setTimeout(() => d(true), 300))")
        assert page.eval(FOLLOW) and page.eval("document.getElementById('gScroll').scrollTop") == parked[1]


# Where motion would only get in the way, the page shows its state at once.

# What the page shows, and what is on its way, at every frame.
STATE = """(() => { const m = window.__belloMap, g = m.graph;
    return {t: performance.now(), epoch: m.model.epoch, records: m.model.rows.length, rows: g.geo ? g.geo.rows.length : 0, steps: g.nodeRecs.size,
      way: WAY, running: !!g.running, gliding: g.scrollOff.on || m.term.scrollOff.on, animations: document.getAnimations().length,
      stage: (document.querySelector('#stepper .step.cur .stepLabel') || {}).textContent || '',
      lines: document.querySelectorAll('#termInner .tl').length, newest: ([...document.querySelectorAll('#termInner .tl[data-id]')].pop() || {dataset: {}}).dataset.id || '',
      words: document.querySelectorAll('#gSvg .dCap').length}; })()""".replace("WAY", ON_THE_WAY)
STAGE = "((document.querySelector('#stepper .step.cur .stepLabel') || {}).textContent || '')"
PAUSE = "new Promise((done) => setTimeout(() => done(true), MS))"


def _whole_terminal(page: Browser) -> None:
    page.click("#termSize")
    page.wait_for(f"document.getElementById('term').dataset.state === 'expanded' && {AT_REST}", message="the whole terminal")


def _moving(frames: list) -> list:
    return [(i, frame["way"], frame["running"], frame["gliding"]) for i, frame in enumerate(frames) if frame["way"] or frame["running"] or frame["gliding"]]


@pytest.mark.parametrize("how", ["the system asks for less motion", "motion is switched off"])
def test_nothing_moves_when_the_system_asks_for_less_motion_or_motion_is_switched_off(browser: Browser, tmp_path: Path, how: str) -> None:
    project, sample = _project("activity-story", tmp_path)
    less = how == "the system asks for less motion"
    with serving(project, sample=sample, until=1462, speed=8) as url, opened(browser, url) as page:
        _paused(page)
        _whole_terminal(page)
        try:
            if less:
                browser.call("Emulation.setEmulatedMedia", features=LESS_MOTION)
                page.wait_for("window.matchMedia('(prefers-reduced-motion: reduce)').matches", message="the system's setting")
            else:
                page.eval("window.__belloMap.motion.off = true; 0")
            page.wait_for(NEXT_FRAMES)
            first = page.eval(STATE)
            _record(page, STATE)
            # The run goes on: two more agents with their rows, steps, words and connectors, two more stages, new lines.
            _play(page)
            page.wait_for(f"{ROWS} >= 7", timeout=40, message="two more agents")
            _play(page)
            page.wait_equal(STATUS, "Paused", message="paused again")
            page.wait_for(PAUSE.replace("MS", "300"))
            frames = _recorded(page)
            last = frames[-1]
            assert first["rows"] == 5 and last["rows"] == 7 and last["steps"] > first["steps"] and last["newest"] != first["newest"]
            assert first["stage"] == "Coding" and last["stage"] == "Adversary" and len(frames) > 60
            assert _moving(frames) == [], "something was on its way"
            if less:
                # the browser runs no animation and no transition at all (style.css says so for every element)
                assert {frame["animations"] for frame in frames} == {0}
            # What was shown without motion is the page drawn at once.
            shown = page.eval(CANON)
            # The panel opens and closes and the hover card shows and goes, at once.
            selector = _reveal(page, _node_id(page, "Task: build a Markdown table formatter"))
            page.hover(5, 5)
            page.wait_for(AT_REST, message="at rest before the panel")
            _record(page, f"({{way: {ON_THE_WAY}, running: !!window.__belloMap.graph.running, gliding: false, open: {PANEL_OPEN}, tip: {TIP}, "
                          f"animations: document.getAnimations().length}})")
            page.click(selector)
            page.wait_for(f"{PANEL_OPEN} && {TIP} !== null", message="the panel and the hover card")
            page.wait_for(PAUSE.replace("MS", "200"))
            page.key("Escape")
            page.wait_for(f"!({PANEL_OPEN})", message="the panel closed")
            page.hover(5, 5)
            page.wait_for(f"{TIP} === null", message="the hover card gone")
            page.wait_for(PAUSE.replace("MS", "200"))
            frames = _recorded(page)
            assert any(frame["open"] for frame in frames) and any(frame["tip"] for frame in frames)
            assert _moving(frames) == [], "the panel or the hover card faded"
            if less:
                assert {frame["animations"] for frame in frames} == {0}
        finally:
            browser.call("Emulation.setEmulatedMedia", features=MOTION)
        _reload(page)
        _whole_terminal(page)
        page.wait_for(f"{STATUS} === 'Paused' && {AT_REST}", message="the page drawn at once")
        assert page.eval(CANON) == shown


# A tab that can be hidden: `document.hidden` says so, and while it does no frame is drawn, as in a tab nobody sees.
# `window.__realFrame` still fires, for the test's own record.
HIDEABLE = """(() => { const real = window.requestAnimationFrame.bind(window), pending = new Map();
    let next = 1, asked = false, hidden = false;
    const pump = (t) => { asked = false; if (hidden) return; const fns = [...pending.values()]; pending.clear(); for (const fn of fns) fn(t); };
    const kick = () => { if (!asked && !hidden) { asked = true; real(pump); } };
    window.__realFrame = real;
    window.requestAnimationFrame = (fn) => { pending.set(next, fn); kick(); return next++; };
    window.cancelAnimationFrame = (id) => { pending.delete(id); };
    Object.defineProperty(document, 'hidden', {configurable: true, get: () => hidden});
    Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => (hidden ? 'hidden' : 'visible')});
    window.__hide = (on) => { hidden = on; document.dispatchEvent(new Event('visibilitychange')); if (!on && pending.size) kick(); };
  })(); 0"""


def test_a_hidden_tab_moves_nothing_and_shows_the_run_as_it_is_when_somebody_looks_again(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=1462, speed=8) as url, opened(browser, url) as page:
        _paused(page)
        page.eval(HIDEABLE)
        page.wait_for(NEXT_FRAMES)
        assert page.eval(AT_REST)
        _record(page, STATE, frame="window.__realFrame")
        page.eval("window.__hide(true); 0")
        # The run goes on while nobody looks: the completion review begins, with a row of its own.
        _play(page)
        page.wait_for(f"{STAGE} === 'Review'", timeout=30, message="the review began")
        _play(page)
        page.wait_equal(STATUS, "Paused", message="paused again")
        page.wait_for(PAUSE.replace("MS", "400"))
        unseen = page.eval("window.__frames.length")
        page.eval("window.__hide(false); 0")
        page.wait_for(f"{ROWS} === 6 && {AT_REST}", message="the run as it is")
        page.wait_for(PAUSE.replace("MS", "300"))
        frames = _recorded(page)
        hidden, back = frames[:unseen], frames[unseen:]
        assert len(hidden) > 20 and len(back) > 10
        # Hidden, the page draws nothing and moves nothing; its header says where the run is.
        assert {frame["rows"] for frame in hidden} == {5} and hidden[-1]["stage"] == "Review"
        assert _moving(hidden) == []
        # Seen again, it shows the run as it is, at once.
        # (the one thing that may move: the words of the step the mascot goes to on the new news, making room for it)
        assert [m for m in _moving(back) if m[1] != ["dCap"]] == []
        if any(m[1] == ["dCap"] for m in _moving(back)):
            assert page.eval("window.__belloMap.graph.liftKey"), "words that move make room for the mascot"
        assert [frame["rows"] for frame in back[2:]] == [6] * (len(back) - 2), "the new row was there in the first frames"
        assert back[-1]["steps"] > hidden[0]["steps"] and back[-1]["newest"] != hidden[0]["newest"]
        # And what happens from then on moves again.
        _record(page, STATE)
        frames = _played_until(page, f"{ROWS} >= 7", timeout=30, message="the adversary's row")
        assert sum(1 for frame in frames if frame["way"]) >= 10 and any(frame["running"] for frame in frames)


def test_a_replay_from_its_start_is_shown_at_once(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=1462, speed=8) as url, opened(browser, url) as page:
        _paused(page)
        _slow(page, 4)  # what moves takes over a second: the restart comes in the middle of it
        _record(page, STATE)
        _play(page)
        page.wait_for(f"{ROWS} >= 6 && {ON_THE_WAY}.length > 3 && window.__belloMap.graph.running", timeout=30, message="a new row on its way")
        page.eval("document.querySelector('#replayBar [data-action=\"restart\"]').click(); 0")
        # the replay plays again from 0: until its second record is some frames old
        page.wait_for("""(() => { const frames = window.__frames, old = frames[0].epoch;
            const first = frames.find((f) => f.epoch !== old && f.steps === 1 && f.lines >= 1);
            const next = first ? frames.findIndex((f) => f.epoch !== old && f.records > first.records) : -1;
            return next >= 0 && frames.length > next + 30; })()""", timeout=30, message="the run from its start, and its next record")
        frames = _recorded(page)
        old = frames[0]["epoch"]
        start = next(i for i, frame in enumerate(frames) if frame["epoch"] != old)
        assert any(frame["way"] and frame["running"] for frame in frames[start - 12:start]), "the old run was moving until then"
        shown = next(i for i, frame in enumerate(frames) if i >= start and frame["steps"] == 1 and frame["lines"] >= 1)
        more = next(i for i, frame in enumerate(frames) if i >= start and frame["records"] > frames[shown]["records"])
        # The old run is gone at once, and the run's first step, its name, its stage and its line are there at once.
        assert frames[start + 2]["steps"] <= 1 and frames[start + 2]["rows"] <= 1, frames[start + 2]
        assert more - shown >= 3 and _moving(frames[start:more]) == [], (start, shown, more, _moving(frames[start:more])[:3])
        assert all(frame["stage"] == "Coding" for frame in frames[shown:more]) and {frame["stage"] for frame in frames[start:shown]} <= {"", "Coding"}
        # What comes after that comes as usual: the next line fades in.
        assert any("tl in" in " ".join(frame["way"]) for frame in frames[more:]), "the next line came with its fade"


@pytest.mark.parametrize("stood", [0, 600])
def test_a_jump_in_time_is_shown_at_once_in_the_graph_the_header_and_the_terminal(browser: Browser, tmp_path: Path, stood: int) -> None:
    project, sample = _project("activity-story", tmp_path)
    readers: list[ReplayReader] = []
    with serving(project, sample=sample, until=1462, speed=8, readers=readers) as url, opened(browser, url) as page:
        _paused(page)
        _whole_terminal(page)
        if stood:
            # the clock has stood still for ten minutes: that is no time in which it went anywhere
            page.eval(f"window.__belloMap.graph.lastWall -= {stood * 1000}; 0")
        before = page.eval(STATE)
        _record(page, STATE)
        replay = readers[0]
        replay.until += 238  # the end first: the reader never goes beyond it
        replay.position += 238
        page.wait_for(f"{ROWS} >= 8", message="four minutes later")
        page.wait_for(PAUSE.replace("MS", "500"))
        frames = [before, *_recorded(page)]
        assert _moving(frames) == [], "something was on its way"
        seen = lambda name: [frame[name] for i, frame in enumerate(frames) if i == 0 or frame[name] != frames[i - 1][name]]  # noqa: E731
        assert seen("rows") == [5, 8] and seen("steps") == [15, 20] and seen("stage") == ["Coding", "Follow-up"]
        assert len(seen("newest")) == 2, "the terminal's new lines came together"
        body = "document.getElementById('termBody')"
        assert page.eval(f"{body}.scrollTop + {body}.clientHeight >= {body}.scrollHeight - 1"), "the terminal is at its newest line"
        shown = page.eval(CANON)
        _reload(page)
        _whole_terminal(page)
        page.wait_for(f"{ROWS} === 8 && {STATUS} === 'Paused' && {AT_REST}", message="the page drawn at once")
        assert page.eval(CANON) == shown


def test_a_jump_is_a_way_the_runs_clock_could_not_have_gone_at_its_speed(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(AT_REST, message="the page at rest")
        # the page's rule, asked with a clock of the test's own: `went` seconds after the clock last moved, it
        # shows `by` seconds more, and the replay says it plays at `speed`
        got = page.eval("""(() => { const g = window.__belloMap.graph;
            let now = 1000, speed = 1;
            g.handlers.nowSeconds = () => now;
            g.handlers.speed = () => speed;
            g.leapt();
            const ask = (went, by, at = 1) => { g.lastWall = performance.now() - went * 1000; now += by; speed = at; return g.leapt(); };
            return {
              live: [ask(1, 1), ask(0.3, 0.3), ask(3, 3), ask(1, 4)],
              replay: [ask(0.3, 3, 10), ask(0.3, 9, 30), ask(0.3, 30, 100), ask(0.05, 5, 100), ask(1.2, 120, 100)],
              slower: [ask(0.3, 30, 100), ask(0.2, 20, 1), ask(0.3, 0.3, 1)],
              faster: [ask(0.3, 0.3, 1), ask(0.3, 30, 100)],
              played: [ask(60, 0.3, 1), ask(600, 2.4, 8)],
              same: [ask(5, 0, 8), ask(0.3, 2.4, 8)],
              jumps: [ask(0.3, 238, 8), ask(60, 238, 1), ask(600, 238, 8), ask(0.3, 12, 1), ask(0.3, 400, 100)],
              back: [ask(0.3, -2, 8), ask(0.3, -10, 8), ask(0.3, -1462, 8)],
            }; })()""")
        assert got["live"] == [False] * 4, "a live run's clock goes with the time"
        assert got["replay"] == [False] * 5, "a replay's clock goes in steps of its speed, also after a late frame"
        assert got["slower"] == [False] * 3, "a slower speed comes with the way gone at the faster one"
        assert got["faster"] == [False] * 2
        assert got["played"] == [False] * 2, "a replay that plays on after a pause goes on from where it stood"
        assert got["same"] == [False] * 2
        assert got["jumps"] == [True] * 5, "further than three times its speed allows, and a standstill does not add up"
        assert got["back"] == [False, True, True], "back by more than a moment"


def test_switching_the_captions_moves_nothing(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{STATUS} === 'Finished' && {AT_REST}", message="the finished run")
        words = page.eval("document.querySelectorAll('#gSvg .dCap').length")
        assert words > 5
        _record(page, STATE)
        page.click("#gCaps [data-captions='hover']")
        page.wait_for("document.querySelectorAll('#gSvg .dCap').length === 0", message="no words on the graph")
        page.wait_for(PAUSE.replace("MS", "300"))
        page.click("#gCaps [data-captions='story']")
        page.wait_for(f"document.querySelectorAll('#gSvg .dCap').length === {words}", message="the story again")
        page.wait_for(PAUSE.replace("MS", "300"))
        frames = _recorded(page)
        assert [frame["words"] for i, frame in enumerate(frames) if i == 0 or frame["words"] != frames[i - 1]["words"]] == [words, 0, words]
        assert _moving(frames) == [], "the switch moved something"


# What a page asks of the browser in a while: frames, running animations, timers.
IDLE = """(async () => { const real = window.requestAnimationFrame, m = window.__belloMap;
    let asked = 0;
    window.requestAnimationFrame = (fn) => { asked++; return real.call(window, fn); };
    try { await new Promise((done) => setTimeout(done, 1200)); } finally { window.requestAnimationFrame = real; }
    return {frames: asked, animations: document.getAnimations().length, timers: [!!m.graph.timer, !!m.state.ticker],
      pulse: document.querySelectorAll('.stepPulse, .blink').length, moving: !m.settled()}; })()"""
NOTHING = {"frames": 0, "animations": 0, "timers": [False, False], "pulse": 0, "moving": False}


def test_a_page_where_nothing_changes_asks_for_no_frame_and_runs_no_timer(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{STATUS} === 'Finished' && {AT_REST}", message="the finished run")
        page.wait_for(NEXT_FRAMES)
        assert page.eval(IDLE) == NOTHING, "a finished run"
    with serving(project, sample=sample, until=1462, speed=8) as url, opened(browser, url) as page:
        _paused(page)
        page.wait_for(NEXT_FRAMES)
        assert page.eval(IDLE) == NOTHING, "a paused replay"
        # while it plays the page moves; paused again, it asks for nothing again
        _play(page)
        page.wait_for(f"{ROWS} >= 6 && document.querySelectorAll('.stepPulse').length === 1", timeout=30, message="playing")
        busy = page.eval(IDLE)
        assert busy["frames"] > 0 and busy["animations"] > 0 and busy["pulse"] == 2, busy
        _play(page)
        _paused(page)
        page.wait_for(NEXT_FRAMES)
        assert page.eval(IDLE) == NOTHING, "a replay paused again"
    live = tmp_path / "live"
    write_run(live)
    with serving(live, live=True) as url, opened(browser, url) as page:
        page.wait_for(f"{STATUS} === 'Finished' && {AT_REST}", message="the run that has ended")
        page.wait_for(NEXT_FRAMES)
        assert page.eval(IDLE) == NOTHING, "a live run that has ended"


# The rest of the page: the terminal, the header's stages, the details and the hover card.

# The terminal's lines (which of them is fading in, and how far it has come) and where its view is.
LINES = """(() => { const t = window.__belloMap.term, body = document.getElementById('termBody');
    return {t: performance.now(), top: body.scrollTop, end: body.scrollHeight - body.clientHeight, gliding: t.scrollOff.on, follow: t.follow,
      latest: !document.getElementById('latestBtn').hidden,
      lines: [...document.querySelectorAll('#termInner .tl[data-id]')].map((e) => [e.dataset.id, e.classList.contains('in'), +getComputedStyle(e).opacity])}; })()"""


def test_a_new_terminal_line_fades_in_and_the_view_glides_to_it_until_a_person_scrolls_up(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=1462, speed=8) as url, opened(browser, url) as page:
        _paused(page)
        _whole_terminal(page)
        first = page.eval(LINES)
        assert first["top"] == first["end"] > 0 and not first["gliding"] and len(first["lines"]) > 10
        _record(page, LINES)
        frames = _played_until(page, f"{ROWS} >= 7", timeout=40, message="two more agents")
        old = {line[0] for line in first["lines"]}
        # A line that was there stays as it is; a line that comes fades in from its first frame, once.
        assert [line for frame in frames for line in frame["lines"] if line[0] in old and (line[1] or line[2] < 1)] == []
        came: dict[str, list] = {}
        for frame in frames:
            for name, fading, shown in frame["lines"]:
                if name not in old:
                    came.setdefault(name, []).append((fading, shown))
        assert len(came) >= 3, list(came)
        for name, seen in came.items():
            fade = [shown for fading, shown in seen if fading]
            assert seen[0][0] and seen[0][1] < 0.5 and _rising(fade) and len(_between(fade)) >= 5, (name, seen[:16])
            assert len(seen) > len(fade) and all(not fading and shown == 1 for fading, shown in seen[len(fade):]), (name, seen)
        # The view glides down to each new line (one line is 22 px) and ends at the newest; it never goes back.
        tops = [frame["top"] for frame in frames]
        ends = sorted({frame["end"] for frame in frames})
        assert _rising(tops) and len(ends) >= 4 and ends[0] == first["end"], ends
        for was, end in zip(ends, ends[1:]):
            way = _between([frame["top"] for frame in frames if frame["end"] == end], was, end)
            assert len(way) >= 5, (was, end, way)
        assert sum(1 for frame in frames if frame["gliding"]) >= 30
        assert all(frame["follow"] and not frame["latest"] for frame in frames)
        assert frames[-1]["top"] == frames[-1]["end"] == ends[-1] and not frames[-1]["gliding"]
    # A wheel up in the middle of the view's way (stretched to 2.6 s) ends it there, and the following with it.
    with serving(project, sample=sample, until=1462, speed=8) as url, opened(browser, url) as page:
        _paused(page)
        _whole_terminal(page)
        _slow(page, 10)
        _record(page, LINES)
        _play(page)
        page.wait_for("window.__belloMap.term.scrollOff.on", timeout=30, message="the view on its way")
        page.wait_for(PAUSE.replace("MS", "250"))
        box = page.rect("#termBody")
        page.wheel(box["x"], box["y"], -300)
        page.wait_for("!document.getElementById('latestBtn').hidden", message="Back to latest after the scroll up")
        lines = page.eval("window.__belloMap.term.lines().length")
        page.wait_for(f"window.__belloMap.term.lines().length > {lines}", timeout=15, message="more lines")
        page.wait_for(PAUSE.replace("MS", "300"))
        _play(page)
        page.wait_equal(STATUS, "Paused", message="paused again")
        frames = _recorded(page)
        left = next(i for i, frame in enumerate(frames) if not frame["follow"])
        before, after = frames[:left], frames[left:]
        way = [frame["top"] for frame in before if frame["gliding"]]
        assert len(set(way)) >= 4 and _rising(way) and way[-1] < before[-1]["end"] - 5, "the view was on its way, not there yet"
        assert all(not frame["gliding"] and not frame["follow"] and frame["latest"] for frame in after)
        # (a frame is written down before the page's work in it, so the view's last step on its way, a pixel at most,
        # shows only in the frame after: the first one written with the following off)
        rest = [frame["top"] for frame in after]
        assert rest[0] <= way[-1] + 1 and _falling(rest) and 0 <= rest[-1] + 300 - way[-1] <= 1, (way[-1], rest[:5], rest[-1])
        assert after[-1]["end"] > before[-1]["end"], "more lines came, and the view stayed where the person put it"


# The header's stages: each stage's look, the mark in its dot and how far that has come in, its colours, its pulse;
# and how far the stages are from their place.
STAGES = """(() => { const box = document.getElementById('stepper'), away = (e) => parseFloat((e.style.transform.match(/-?[\\d.]+/) || [0])[0]);
    return {t: performance.now(), moving: box.classList.contains('moving'), away: away(box), sentence: document.getElementById('nowText').textContent,
      same: [...box.children].every((e, i) => e === window.__stages[i]),
      parts: [...box.querySelectorAll('.stepLine, .stepDot, .stepLabel, .stepNote')].filter((e) => e.style.transform).length,
      stages: [...box.children].map((li) => { const dot = li.querySelector('.stepDot'), label = li.querySelector('.stepLabel'), line = li.querySelector('.stepLine');
        const mark = [...dot.children].find((e) => !e.classList.contains('stepPulse')) || null;
        return {name: label.textContent, look: li.className, mark: mark ? [mark.tagName.toLowerCase(), mark.getAttribute('class')] : null,
          shown: mark ? +getComputedStyle(mark).opacity : null, pulse: !!dot.querySelector('.stepPulse'), colour: getComputedStyle(label).color,
          line: line ? getComputedStyle(line).backgroundColor : ''}; })}; })()"""


def test_a_stage_begins_and_ends_in_place_and_the_stages_glide_when_the_sentence_beside_them_changes(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=1462, speed=8) as url, opened(browser, url) as page:
        _paused(page)
        page.eval("window.__stages = [...document.querySelectorAll('#stepper .step')]; 0")
        first = page.eval(STAGES)
        assert [(s["name"], s["look"]) for s in first["stages"]] == [
            ("Coding", "step cur"), ("Review", "step"), ("Adversary", "step"), ("Follow-up", "step"), ("Done", "step")]
        assert not any(s["pulse"] for s in first["stages"]), "a paused replay's stage does not pulse"
        _record(page, STAGES)
        frames = _played_until(page, f"{ROWS} >= 7 && {STAGE} === 'Adversary'", timeout=40, message="the adversary's stage")
        last = frames[-1]
        assert all(frame["same"] for frame in frames), "every stage keeps its element"
        stage = lambda frame, name: next(s for s in frame["stages"] if s["name"] == name)  # noqa: E731
        # Coding ends and the review begins, the review ends and the adversary begins: the check mark and the core
        # of the stage that goes on fade in, and are then the marks of a page drawn at once.
        for name, look, tag, plain in (("Coding", "step done", "svg", None), ("Review", "step cur", "span", "stepCore"),
                                       ("Review", "step done", "svg", None), ("Adversary", "step cur", "span", "stepCore")):
            seen = [stage(frame, name) for frame in frames if stage(frame, name)["look"] == look]
            fade = [s["shown"] for s in seen if s["mark"][1] != plain]
            assert all(s["mark"][0] == tag for s in seen) and seen[0]["mark"][1] == " ".join(filter(None, [plain, "in"])), (name, look, seen[0])
            assert seen[0]["shown"] < 0.5 and _rising(fade) and len(_between(fade)) >= 5, (name, look, fade)
            assert len(seen) > len(fade) and all(s["mark"][1] == plain and s["shown"] == 1 for s in seen[len(fade):]), (name, look)
        # Their colours change through the colours between: the names, and the lines that lead to a stage reached.
        for name, least in (("Coding", 7), ("Review", 12), ("Adversary", 7)):
            assert len({stage(frame, name)["colour"] for frame in frames}) >= least, name
        for name in ("Review", "Adversary"):
            assert len({stage(frame, name)["line"] for frame in frames}) >= 7, name
        assert len({stage(frame, "Done")["colour"] for frame in frames}) == 1 and len({stage(frame, "Done")["line"] for frame in frames}) == 1
        # Only the stage that goes on pulses, and only while the run goes.
        for frame in frames:
            assert [s["name"] for s in frame["stages"] if s["pulse"]] in ([], [s["name"] for s in frame["stages"] if s["look"] == "step cur"]), frame
        assert sum(1 for frame in frames if any(s["pulse"] for s in frame["stages"])) >= 100
        assert not any(s["pulse"] for s in last["stages"]), "paused again"
        # A sentence of another length moves the stages: they glide to their place, and stand there afterwards.
        glides: list[list[float]] = []
        for i, frame in enumerate(frames):
            if not frame["moving"]:
                assert frame["away"] == 0, frame
            elif i and frames[i - 1]["moving"] and frames[i - 1]["sentence"] == frame["sentence"]:
                glides[-1].append(abs(frame["away"]))
            else:
                glides.append([abs(frame["away"])])
        assert len({frame["sentence"] for frame in frames}) >= 4 and len(glides) >= 3, [glide[0] for glide in glides]
        assert all(_falling(glide) for glide in glides), glides
        whole = [glide for glide in glides if glide[0] > 50 and glide[-1] < 1]
        assert whole and all(len(set(glide)) >= 8 for glide in whole), glides
        assert not last["moving"] and last["away"] == 0 and last["parts"] == 0


@pytest.mark.parametrize("how", ["played again from its start", "gone to another moment"])
def test_a_stage_ends_in_place_also_when_the_run_was_shown_at_once_and_the_stages_stayed_as_they_were(
        browser: Browser, tmp_path: Path, how: str) -> None:
    project, sample = _project("fanout", tmp_path)
    readers: list[ReplayReader] = []
    again = how == "played again from its start"
    with serving(project, sample=sample, until=100, speed=40 if again else 8, readers=readers) as url, opened(browser, url) as page:
        _paused(page)
        old = page.eval(STATE)
        assert old["stage"] == "Coding"
        if again:
            page.eval("document.querySelector('#replayBar [data-action=\"restart\"]').click(); 0")
            page.wait_for(f"window.__belloMap.model.epoch !== {_js(old['epoch'])} && {ROWS} >= 1 && {STAGE} === 'Coding'", timeout=30,
                          message="the run from its start")
            page.eval("window.__stages = [...document.querySelectorAll('#stepper .step')]; 0")
            _record(page, STAGES)
        else:
            replay = readers[0]
            replay.until += 100  # the end first: the reader never goes beyond it
            replay.position += 100
            page.wait_for(f"{ROWS} > {old['rows']} && {STAGE} === 'Coding' && {AT_REST}", message="a hundred seconds later")
            page.eval("window.__stages = [...document.querySelectorAll('#stepper .step')]; 0")
            _record(page, STAGES)
            _play(page)
        page.wait_for(f"{STAGE} === 'Review'", timeout=40, message="the review's stage")
        page.wait_for(PAUSE.replace("MS", "500"))
        _play(page)
        page.wait_for(AT_REST, message="the review's stage: all arrived")
        frames = _recorded(page)
        # The stages shown are the ones to go on from: each keeps its element, and Coding ends as it does in a run
        # that was watched from its beginning.
        assert all(frame["same"] for frame in frames), "every stage keeps its element"
        stage = lambda frame, name: next(s for s in frame["stages"] if s["name"] == name)  # noqa: E731
        ended = [stage(frame, "Coding") for frame in frames if stage(frame, "Coding")["look"] == "step done"]
        fade = [s["shown"] for s in ended if s["mark"][1] == "in"]
        assert ended[0]["mark"] == ["svg", "in"] and ended[0]["shown"] < 0.5 and _rising(fade) and len(_between(fade)) >= 5, (ended[0], fade)
        assert ended[-1]["mark"] == ["svg", None] and ended[-1]["shown"] == 1
        assert len({stage(frame, "Coding")["colour"] for frame in frames}) >= 7, "its name changed colour through the colours between"


# Where the stages are drawn (their right end), with the sentence beside them, whether the page still has to move, and
# how many frames it has asked for.
STOOD = """(() => { const box = document.getElementById('stepper');
    return {t: performance.now(), sentence: document.getElementById('nowText').textContent, right: box.getBoundingClientRect().right,
      waits: box.classList.contains('moving'), settled: window.__belloMap.settled(), asked: window.__asked}; })()"""
# The page's requests for a frame are counted; the one that writes the frames down asks past the count.
COUNT_FRAMES = """(() => { const real = window.__real = window.requestAnimationFrame.bind(window);
    window.__asked = 0;
    window.requestAnimationFrame = (fn) => { window.__asked++; return real(fn); }; })(); 0"""
# What the coder's latest step says it does: a command that runs (a long sentence in the header), or nothing more (a short one).
SAY = """((command) => { const m = window.__belloMap.model, coder = [...m.agents.values()].find((a) => a.role === 'coder');
    m.apply([['upd', m.lastNodeOf(coder.id), command ? {st: 'run', k: 'exec', key: '', t: 'Run ' + command} : {st: 'ok'}]]);
    return document.getElementById('nowText').textContent; })"""
STAGES_STAND = "!document.getElementById('stepper').classList.contains('moving')"

def test_a_stages_mark_shows_nothing_of_itself_before_its_fade_begins_whenever_the_frame_comes(browser: Browser, tmp_path: Path) -> None:
    """The check of a stage that ends and the core of one that begins fade in. Under load a frame can come before the
    time the browser gives the fade to begin: that frame must not show the mark at all (it showed it whole, and the
    fade then began from nothing). Each mark that comes in is looked at as at such a frame, 20 ms before its fade
    begins, and as its fade begins."""

    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=1462, speed=8) as url, opened(browser, url) as page:
        _paused(page)
        page.eval("""(() => { const seen = window.__early = [];
            new MutationObserver((records) => { for (const r of records) for (const e of r.addedNodes) {
              if (!(e instanceof Element) || !e.classList.contains('in')) continue;
              const a = e.getAnimations()[0];
              if (!a) { seen.push({mark: e.tagName.toLowerCase(), fade: false}); continue; }
              const at = (t) => { a.currentTime = t; return +getComputedStyle(e).opacity; };
              seen.push({mark: e.tagName.toLowerCase(), before: at(-20), begins: at(0)});
            } }).observe(document.getElementById('stepper'), {childList: true, subtree: true}); })(); 0""")
        _played_until(page, f"{ROWS} >= 7 && {STAGE} === 'Adversary'", timeout=40, message="the adversary's stage")
        seen = page.eval("window.__early")
        # Coding's check, the review's core, the review's check, the adversary's core
        assert [s["mark"] for s in seen][:4] == ["svg", "span", "svg", "span"], seen
        assert all(s["before"] == 0 and s["begins"] == 0 for s in seen), seen


def test_a_terminal_line_the_step_panel_and_a_view_in_it_show_nothing_of_themselves_before_their_fade_begins(
        browser: Browser, tmp_path: Path) -> None:
    """A new line of the terminal, the step panel as it opens and a view of another step in it fade in. Each is looked
    at as at a frame that comes 20 ms before the time the browser gives its fade to begin (as on a busy machine), and as
    its fade begins: it shows nothing of itself, not the whole of itself (a line built again in the middle of its fade
    goes on from there: its fade began earlier, and is looked at from then)."""

    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=1462, speed=8) as url, opened(browser, url) as page:
        _paused(page)
        page.eval("""(() => { const seen = window.__early = [];
            const look = (e, what) => {
              const a = e.getAnimations().find((x) => x.animationName === 'btPop');
              if (!a) { seen.push({what, fade: false}); return; }
              const begins = (parseFloat(getComputedStyle(e).animationDelay) || 0) * 1000;
              const at = (t) => { a.currentTime = t; return +getComputedStyle(e).opacity; };
              seen.push({what, before: at(begins - 20), begins: at(begins)});
              a.currentTime = begins; };
            new MutationObserver((records) => { for (const r of records) for (const e of r.addedNodes) {
              if (e instanceof Element && e.classList.contains('in') && (e.classList.contains('tl') || e.classList.contains('stack')))
                look(e, e.classList.contains('tl') ? 'line' : 'view'); } }).observe(document.body, {childList: true, subtree: true});
            const box = document.getElementById('panel');
            new MutationObserver(() => { if (!box.hidden) look(box, 'panel'); }).observe(box, {attributes: true, attributeFilter: ['hidden']});
          })(); 0""")
        # new lines in the terminal
        _played_until(page, f"{ROWS} >= 6", timeout=30, message="the review's row")
        # the step panel opens; then another step's details come in it
        first, second = (_step_sel(_node_id(page, title)) for title in ("Result from Subagent 1", "Run npm test"))
        spot = _spot(page, first)
        page.click_at(spot["x"], spot["y"])
        page.wait_for(f"{PANEL_OPEN} && {AT_REST} && document.getElementById('panel').getAnimations().length === 0", message="the first step")
        spot = _spot(page, second)
        page.click_at(spot["x"], spot["y"])
        page.wait_for(f"{PANEL_TITLE} === 'Run npm test' && {AT_REST}", message="the second step")
        seen = page.eval("window.__early")
        assert {s["what"] for s in seen} == {"line", "panel", "view"} and all(s.get("fade") is not False for s in seen), seen
        assert all(s["before"] == 0 and s["begins"] == 0 for s in seen), seen


def test_the_stages_make_room_for_a_longer_sentence_at_once_and_close_up_when_a_shorter_one_has_stood_for_a_moment(
        browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    long, short = "Coder runs python3 tools/check.py --all", "Coder is working"
    # The replay goes on so slowly that nothing new comes meanwhile: the sentence changes only when the test says so.
    with serving(project, sample=sample, until=1462, speed=0.05) as url, opened(browser, url) as page:
        _paused(page)
        _slow(page, 3)  # a glide takes 0.9 s, and a shorter sentence must stand for 1.5 s
        _play(page)
        page.wait_for(f"{STATUS} === 'Running' && {STAGES_STAND} && document.getElementById('nowText').textContent === {_js(short)}",
                      message="the replay goes on")

        def say(command: str, sentence: str) -> None:
            assert page.eval(f"{SAY}({_js(command)})") == sentence

        page.eval(COUNT_FRAMES)
        _record(page, STOOD, frame="window.__real")
        page.wait_for(PAUSE.replace("MS", "700"))
        say("python3 tools/check.py --all", long)
        page.wait_for(STAGES_STAND, message="room for the longer sentence")
        page.wait_for(PAUSE.replace("MS", "100"))
        say("", short)   # for a moment only
        page.wait_for(PAUSE.replace("MS", "300"))
        say("python3 tools/check.py --all", long)
        page.wait_for(PAUSE.replace("MS", "300"))
        say("", short)   # for good
        page.wait_for(PAUSE.replace("MS", "300"))
        page.wait_for(STAGES_STAND, message="the stages closed up")
        page.wait_for(PAUSE.replace("MS", "100"))
        say("python3 tools/check.py --all", long)
        page.wait_for(STAGES_STAND, message="room again")
        page.wait_for(PAUSE.replace("MS", "100"))
        say("", short)   # and the replay is paused before it has stood
        page.wait_for(PAUSE.replace("MS", "300"))
        _play(page)
        _paused(page)
        frames = _recorded(page)
        # The frames, in the stretches of one sentence each.
        parts: list[list[dict]] = []
        for frame in frames:
            if not parts or parts[-1][0]["sentence"] != frame["sentence"]:
                parts.append([])
            parts[-1].append(frame)
        assert [part[0]["sentence"] for part in parts] == [short, long, short, long, short, long, short, ""], [part[0]["sentence"] for part in parts]
        at_first, room, moment, again, stood, room_again, cut, paused = parts
        wide, narrow = at_first[-1]["right"], room[-1]["right"]
        assert wide - narrow > 100 and len({frame["right"] for frame in at_first}) == 1
        way = lambda part: [frame["right"] for frame in part]  # noqa: E731
        since = lambda part, ms: [frame for frame in part if frame["t"] - part[0]["t"] >= ms]  # noqa: E731
        # A longer sentence: the stages go left from where they stood, from its first frame on, and arrive.
        for part in (room, room_again):
            assert abs(part[0]["right"] - wide) < 1 and _falling(way(part)) and len(_between(way(part), narrow, wide)) >= 12, way(part)
            assert since(part, 250)[0]["right"] < wide - 3, "the stages did not go at once"
            assert abs(part[-1]["right"] - narrow) < 0.2 and not part[-1]["waits"]
        # A shorter one that is gone after a moment: the stages stand where they stood, and the page knows it has to wait.
        assert max(abs(right - narrow) for right in way(moment) + way(again)) < 0.2, (narrow, way(moment), way(again))
        # (held back, exactly there: not to a tenth of a pixel)
        assert max(abs(right - narrow) for right in way(moment)) < 0.001, (narrow, way(moment))
        assert all(frame["waits"] and not frame["settled"] for frame in moment)
        assert not any(frame["waits"] for frame in again), "nothing is left to wait for"
        # A shorter one that stays: they stand for the moment, then glide to the place of a page drawn at once.
        waited = [frame for frame in stood if abs(frame["right"] - narrow) < 0.2]
        assert waited == stood[:len(waited)] and 1300 <= waited[-1]["t"] - stood[0]["t"] <= 2200, (waited[-1]["t"] - stood[0]["t"], way(stood))
        assert all(frame["waits"] and not frame["settled"] for frame in waited)
        # While they only wait they ask for no frame: the page asks for as many as the replay's steps of time alone do.
        asks = lambda part: (part[-1]["asked"] - part[0]["asked"]) / (part[-1]["t"] - part[0]["t"]) * 1000  # noqa: E731
        assert 0 < asks(at_first) < 50 and asks(waited) < 1.4 * asks(at_first), (asks(at_first), asks(waited))
        glide = way(stood[len(waited):])
        assert _rising(glide) and len(_between(glide, narrow, wide)) >= 12 and abs(glide[-1] - wide) < 0.2, glide
        assert not stood[-1]["waits"]
        # A replay that is paused has no more to say: the stages go at once, from where they stood.
        assert all(abs(frame["right"] - narrow) < 0.2 and frame["waits"] for frame in cut), way(cut)
        assert paused[0]["t"] - cut[0]["t"] < 1200, "the pause came too late to show anything"
        assert abs(paused[0]["right"] - narrow) < 1 and _rising(way(paused)) and len(_between(way(paused), narrow, paused[-1]["right"])) >= 12
        assert since(paused, 300)[0]["right"] > narrow + 3, "the stages waited although nothing more can come"
        there = next(i for i, frame in enumerate(paused) if not frame["waits"])
        assert paused[there]["t"] - paused[0]["t"] < 1200, "the stages waited on their way"
        assert paused[-1]["right"] > wide and not paused[-1]["waits"] and paused[-1]["settled"]
    # A sentence that gets shorter still while the stages close up takes them along: they do not stop for it on the way.
    shorter = "Coder runs ls"
    with serving(project, sample=sample, until=1462, speed=0.05) as url, opened(browser, url) as page:
        _paused(page)
        _slow(page, 3)
        _play(page)
        page.wait_for(f"{STATUS} === 'Running' && {STAGES_STAND}", message="the replay goes on")
        assert page.eval(f"{SAY}({_js('python3 tools/check.py --all')})") == long
        page.wait_for(STAGES_STAND, message="room for the longer sentence")
        _record(page, STOOD)
        page.wait_for(PAUSE.replace("MS", "100"))
        assert page.eval(f"{SAY}('')") == short
        page.wait_for(f"{STOOD}.right > {narrow + 40}", message="the stages close up")
        assert page.eval(f"{SAY}('ls')") == shorter
        page.wait_for(STAGES_STAND, message="the stages closed up")
        page.wait_for(PAUSE.replace("MS", "100"))
        frames = _recorded(page)
        assert [frame["sentence"] for i, frame in enumerate(frames) if i == 0 or frame["sentence"] != frames[i - 1]["sentence"]] == [long, short, shorter]
        on = [frame for frame in frames if frame["sentence"] == shorter]
        there = next(i for i, frame in enumerate(on) if not frame["waits"])
        assert narrow + 30 < on[0]["right"] < wide - 30, "the shorter sentence did not come mid-way"
        assert _rising(way(on)) and on[-1]["right"] > wide + 10 and all(frame["right"] == on[-1]["right"] for frame in on[there:])
        assert on[there]["t"] - on[0]["t"] < 1200, "the stages waited again on their way"
        # (the first of these frames shows the stages where the change found them, at any moment before the frame's own
        # time: the step from it is a part of a frame's, down to none)
        assert all(b["right"] - a["right"] > 0.05 for a, b in zip(on[1:there - 6], on[2:])), "the stages stopped on their way"
        # Another window size while they wait: the stages are at their place at once, and wait for nothing.
        assert page.eval(f"{SAY}({_js('python3 tools/check.py --all')})") == long
        page.wait_for(STAGES_STAND, message="room once more")
        assert page.eval(f"{SAY}('')") == short
        page.wait_for(PAUSE.replace("MS", "200"))
        waiting = page.eval(STOOD)
        page.eval("window.dispatchEvent(new Event('resize')); 0")
        rest = page.eval(STOOD)
        assert waiting["waits"] and abs(waiting["right"] - narrow) < 0.2, waiting
        assert not rest["waits"] and abs(rest["right"] - wide) < 0.2, rest


@pytest.mark.parametrize("what", ["the window got another size", "the tab was hidden and is seen again",
                                  "the run's first steps came when the header had said it all"])
def test_the_stages_glide_from_where_they_stand_also_when_the_window_got_another_size_or_the_tab_was_hidden(
        browser: Browser, tmp_path: Path, what: str) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=1462, speed=0.05) as url, opened(browser, url) as page:
        _paused(page)
        if what == "the window got another size":
            page.size(1300, 900)
            page.wait_for("window.innerWidth === 1300", message="the narrower window")
        elif what == "the tab was hidden and is seen again":
            page.eval(HIDEABLE)
            page.eval("window.__hide(true); 0")
            page.wait_for(PAUSE.replace("MS", "100"))
            page.eval("window.__hide(false); 0")
        else:
            # as after a replay's restart: the run's name and stage came first, and its steps with nothing new for the header
            page.eval("(() => { const m = window.__belloMap; m.state.viewChosen = false; m.model.apply([]); })(); 0")
            assert page.eval("window.__belloMap.state.viewChosen")
        page.wait_for(NEXT_FRAMES)
        page.wait_for(AT_REST, message="the page at rest again")
        # A paused replay says nothing new until it plays: its first sentence then moves the stages from where they stand.
        wide = page.eval(STOOD)["right"]
        _record(page, STOOD)
        _play(page)
        page.wait_for(f"document.getElementById('nowText').textContent !== '' && {STAGES_STAND}", message="the stages beside the sentence")
        page.wait_for(PAUSE.replace("MS", "100"))
        frames = _recorded(page)
        _play(page)
        rights = [frame["right"] for frame in frames]
        narrow = rights[-1]
        # (a place on the way is written to a tenth of a pixel)
        assert abs(rights[0] - wide) < 0.1 and wide - narrow > 50 and _falling(rights), (wide, narrow, rights[:3])
        assert len(_between(rights, narrow, wide)) >= 8, rights
        assert max(a - b for a, b in zip(rights, rights[1:])) <= 0.4 * (wide - narrow), "no frame took most of the way"


# The details and the hover card: whether they are there, and how much of them shows.
DETAILS = """(() => { const panel = document.getElementById('panel'), view = panel.hidden ? null : panel.firstElementChild;
    const ghost = document.querySelector('.panel.ghost'), tip = document.getElementById('gTip');
    return {t: performance.now(), open: !panel.hidden, panel: panel.hidden ? null : +getComputedStyle(panel).opacity,
      view: view ? {title: (view.querySelector('h2') || {}).textContent || '', coming: view.classList.contains('in'), shown: +getComputedStyle(view).opacity,
                    kept: view.dataset.kept === '1'} : null,
      ghost: ghost ? +getComputedStyle(ghost).opacity : null, tip: tip.hidden ? null : (tip.style.opacity === '' ? 1 : +tip.style.opacity)}; })()"""


def _spot(page: Browser, selector: str) -> dict:
    """The middle of a step's mark on the screen, read from what is drawn (``geometry()`` would end every move)."""

    return page.eval(f"(() => {{ const r = document.querySelector({_js(selector)} + ' circle, ' + {_js(selector)} + ' rect').getBoundingClientRect();"
                     " return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()")


def _took(frames: list, begun: Callable[[dict], bool], done: Callable[[dict], bool]) -> float:
    """Milliseconds from the first frame that is ``begun`` to the first after it that is ``done``."""

    start = next(i for i, frame in enumerate(frames) if begun(frame))
    return next(frame["t"] for frame in frames[start:] if done(frame)) - frames[start]["t"]


def test_the_details_and_the_hover_card_fade_in_and_out_and_details_that_change_do_not_flash(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    # The completion review checks from 1466 s and accepts at 1494 s.
    with serving(project, sample=sample, until=1480, speed=4) as url, opened(browser, url) as page:
        _paused(page)
        check = _step_sel(page.eval(f"{GEO}.nodes.find((n) => n.agent === 'completion' && n.kind === 'verdict').id"))
        page.hover(5, 5)
        page.wait_for(AT_REST, message="the page at rest")
        # The hover card comes in when the pointer is on a step, and goes when the pointer has left it.
        _record(page, DETAILS)
        spot = _spot(page, check)
        page.hover(spot["x"], spot["y"])
        page.wait_for(f"{TIP} !== null && {AT_REST}", message="the hover card")
        page.hover(5, 5)
        page.wait_for(f"{TIP} === null && {AT_REST}", message="the hover card gone")
        frames = _recorded(page)
        card = [frame["tip"] for frame in frames if frame["tip"] is not None]
        came, went = card[:card.index(1) + 1], card[card.index(1):]
        assert came[0] < 0.5 and _rising(came) and len(_between(came)) >= 3, card
        assert _falling(went) and len(_between(went)) >= 3 and went[-1] < 0.5, card
        whole = [i for i, frame in enumerate(frames) if frame["tip"] == 1]
        assert _took(frames, lambda f: f["tip"] is not None, lambda f: f["tip"] == 1) <= 250
        assert _took(frames[whole[-1]:], lambda f: True, lambda f: f["tip"] is None) <= 250
        # A click opens the details with a fade; their first view comes with them, not by a fade of its own.
        _record(page, DETAILS)
        page.click_at(spot["x"], spot["y"])
        page.wait_for(f"{PANEL_OPEN} && {PANEL_TITLE}.includes('checking')", message="the running check's details")
        page.wait_for(PAUSE.replace("MS", "300"))
        frames = _recorded(page)
        fade = [frame["panel"] for frame in frames if frame["open"]]
        assert fade[0] < 0.5 and _rising(fade) and len(_between(fade)) >= 3 and fade[-1] == 1, fade
        assert _took(frames, lambda f: f["open"], lambda f: f["panel"] == 1) <= 250
        views = [frame["view"] for frame in frames if frame["view"]]
        assert views and all(not view["coming"] and view["shown"] == 1 for view in views), "the first view faded by itself"
        assert page.eval(AT_REST)
        # The check's verdict comes while its details are open: they are drawn again, and nothing in them flashes.
        page.eval("document.querySelector('#panel .stack').dataset.kept = '1'; 0")
        _record(page, DETAILS)
        frames = _played_until(page, f"{ROWS} >= 7 && !{PANEL_TITLE}.includes('checking')", message="the verdict in the open details")
        assert frames[0]["view"]["kept"] and not frames[-1]["view"]["kept"], "the details were drawn again"
        assert "checking" in frames[0]["view"]["title"] and "accept" in frames[-1]["view"]["title"], frames[-1]["view"]
        assert all(frame["open"] and frame["panel"] == 1 and not frame["view"]["coming"] and frame["view"]["shown"] == 1 for frame in frames)
        # Another step's details come in with a short fade of their own; the panel stays as it is, and so does
        # what it showed until the other step's details are there.
        title = "Result from Subagent 1"
        other = _step_sel(_node_id(page, title))
        _record(page, DETAILS)
        spot = _spot(page, other)
        page.click_at(spot["x"], spot["y"])
        page.wait_for(f"{PANEL_TITLE} === {_js(title)}", message="the other step's details")
        page.wait_for(PAUSE.replace("MS", "300"))
        frames = _recorded(page)
        assert all(frame["open"] and frame["panel"] == 1 for frame in frames)
        views = [frame["view"] for frame in frames]
        assert all(view["shown"] == 1 and not view["coming"] for view in views if view["title"] != title), "the old view stays whole"
        new = [view for view in views if view["title"] == title]
        fade = [view["shown"] for view in new if view["coming"]]
        assert new[0]["coming"] and fade[0] < 0.5 and _rising(fade) and len(_between(fade)) >= 3, new[:12]
        assert len(new) > len(fade) and all(not view["coming"] and view["shown"] == 1 for view in new[len(fade):])
        assert _took(frames, lambda f: f["view"]["title"] == title, lambda f: not f["view"]["coming"]) <= 280
        # Escape: the details are closed at once, and what they showed fades away.
        page.hover(5, 5)
        page.wait_for(f"{TIP} === null && {AT_REST}", message="the hover card gone again")
        _record(page, DETAILS)
        page.key("Escape")
        page.wait_for(f"!({PANEL_OPEN})", message="the details closed")
        page.wait_for(PAUSE.replace("MS", "500"))
        frames = _recorded(page)
        closed = next(i for i, frame in enumerate(frames) if not frame["open"])
        assert all(frame["ghost"] is None for frame in frames[:closed]) and frames[closed]["ghost"] is not None
        gone = [frame["ghost"] for frame in frames[closed:] if frame["ghost"] is not None]
        assert _falling(gone) and len(_between(gone)) >= 3 and gone[-1] < 0.5, gone
        assert _took(frames, lambda f: f["ghost"] is not None, lambda f: f["ghost"] is None) <= 250
        assert frames[-1]["ghost"] is None and page.eval("document.querySelectorAll('.panel.ghost').length") == 0
        assert page.eval(AT_REST)


# How a box of details lays out what it shows: the room its scrollbar takes, how far it is scrolled, and where its
# view and the first of its texts stand.
LAID_OUT = """((selector) => { const box = document.querySelector(selector), place = (e) => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; };
    return {bar: box.offsetWidth - box.clientWidth, scrolls: box.scrollHeight > box.clientHeight, top: box.scrollTop, view: place(box.firstElementChild),
      texts: [...box.querySelectorAll('h2, h3, p, pre, li')].slice(0, 40).map(place)}; })"""


def test_the_details_that_fade_away_stand_as_they_stood_also_where_a_scrollbar_takes_room(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url, height=640) as page:
        page.wait_for(f"{STATUS} === 'Finished' && {AT_REST}", message="the finished run")
        # scrollbars that take room, as on a system that always shows them (the tests' browser lays its own over the text)
        page.eval("(() => { const sheet = document.styleSheets[0]; sheet.insertRule('::-webkit-scrollbar { width: 15px; height: 15px; }', sheet.cssRules.length); })(); 0")
        step = _node_id(page, "Run npm test")
        page.eval(f"window.__belloMap.select('node', {_js(step)}, {{}}); 0")
        page.wait_for(f"{PANEL_OPEN} && {PANEL_TITLE} === 'Run npm test' && {AT_REST}", message="the details of a command")
        page.click("#panel .spTab[data-tab='details']")
        page.wait_for("!document.querySelector('#panel .spDetails').hidden", message="the Details tab")
        page.eval("document.getElementById('panel').scrollTop = 120; 0")
        shown = page.eval(f"{LAID_OUT}('#panel')")
        assert shown["scrolls"] and shown["bar"] >= 15 and shown["top"] == 120 and len(shown["texts"]) > 5, shown
        # closed as a person closes them: the copy that fades away is looked at before a frame is drawn
        copy = page.eval(f"(() => {{ window.__belloMap.closePanel(); return {LAID_OUT}('.panel.ghost'); }})()")
        assert copy == shown
        page.wait_for(f"!({PANEL_OPEN}) && {AT_REST}", message="the details gone")


# --------------------------------------------------------------------------------------------- the step panel

SUMMARY_TAB = "document.querySelector('#panel .spSummary')"
DETAILS_TAB = "document.querySelector('#panel .spDetails')"
SHOWN_TEXT = "((sel) => { const e = document.querySelector(sel); return e && !e.closest('[hidden]') ? e.innerText : ''; })"


def _open_step(page: Browser, title: str, shown: str) -> None:
    page.eval("window.__belloMap.closePanel(); 0")
    page.eval(MARK_PANEL)
    page.click(_show(page, title))
    page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && {PANEL_TITLE} === {_js(shown)} && !!{SUMMARY_TAB}", message=f"the panel of {title!r}")


def test_the_step_panel_shows_the_plain_summary_first_and_everything_technical_on_its_details_tab(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    keys = NS.keys(project, sample=sample)
    key_steps = [info for title, info in keys.items() if info["isKey"] and info["kind"] != "task"]
    plain_titles = {info["key"]: f"Plain step number {index}" for index, info in enumerate(key_steps, start=1)}
    test_key = keys["Run npm test"]["key"]
    steps = [{"key": key, "title": title, "summary": "One sentence."} for key, title in plain_titles.items() if key != test_key]
    steps.append({"key": test_key, "title": "First test run fails two checks", "summary": "The coder ran npm test.",
                  "plain": {"summary": "The coder ran the project's tests.", "outcome": "Two of eight checks failed.",
                            "why": "The failures show what is left to fix.",
                            "facts": ["2 checks failed", "1 file read", "3 files read", "Output shortened"], "commands": ["Ran the tests"]}})
    NS.write(project, *[NS.record(run=_run_id(project), steps=steps[at:at + 20]) for at in range(0, len(steps), 20)])
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        _open_step(page, "Run npm test", "First test run fails two checks")
        # Summary first and selected: plain words, outcome, why, the key facts.
        assert page.eval("[...document.querySelectorAll('#panel .spTab')].map((t) => t.textContent + ':' + t.getAttribute('aria-selected'))") == \
            ["Summary:true", "Details:false"]
        assert page.eval(f"{SHOWN_TEXT}('#panel .spLead')") == "The coder ran the project's tests. Two of eight checks failed."
        assert page.eval(f"{SHOWN_TEXT}('#panel .spWhy')") == "The failures show what is left to fix."
        # A test run's key facts come from Bello's own record of it, not from the model's facts.
        assert page.eval("[...document.querySelectorAll('#panel .spChip')].map((c) => c.textContent)") == ["7 of 9 passed"]
        summary = page.eval(f"{SUMMARY_TAB}.innerText")
        assert "npm" not in summary and "Described by" not in summary and "$" not in summary, summary
        assert page.eval(f"{DETAILS_TAB}.hidden") and "Connected" not in page.eval(PANEL_TEXT)
        # Details: the command's plain label; its raw line only when the line is opened.
        page.click("#panel .spTab[data-tab='details']")
        page.wait_for(f"!{DETAILS_TAB}.hidden && {SUMMARY_TAB}.hidden", message="the Details tab")
        assert page.eval("[...document.querySelectorAll('#panel .spCmdLabel')].map((e) => e.textContent)") == ["Ran the tests"]
        assert page.eval("document.querySelector('#panel .spRaw').checkVisibility()") is False, "the raw command waits for a click"
        assert "npm test" not in page.eval(f"{DETAILS_TAB}.innerText").split("RECORDED TEXT")[0].split("Recorded text")[0].replace("$ ", "")
        page.click("#panel .spCmd > summary")
        page.wait_for("document.querySelector('#panel .spRaw').checkVisibility()", message="the opened command")
        assert page.eval("document.querySelector('#panel .spRaw').textContent").startswith("$ npm test")
        # The log distiller's saving in plain words, who described the step and Bello's own title.
        details = page.eval(f"{DETAILS_TAB}.innerText")
        assert re.search(r"Bello shortened the command's output before the agent read it: [\d.,]+ [KkMG]?B to [\d.,]+ [KkMG]?B\.", details), details
        assert "Described by claude-haiku-5-5" in details and "Bello's title: Run npm test" in details
        # Previous / Next along the story show the plain titles, below both tabs.
        nav = page.eval("[...document.querySelectorAll('#panel .spNav .spNavTitle')].map((e) => e.textContent)")
        assert nav and all(re.fullmatch(r"Plain step number \d+|First test run fails two checks", t) for t in nav), nav
        page.click("#panel .spTab[data-tab='summary']")
        page.wait_for(f"!{SUMMARY_TAB}.hidden", message="the Summary tab again")
        assert page.eval("document.querySelectorAll('#panel .spNav .spNavBtn').length") == len(nav)
        page.eval(MARK_PANEL)
        page.click("#panel .spNavBtn.next")
        page.wait_for(f"{PANEL_REDRAWN} && {PANEL_TITLE} === {_js(nav[-1])}", message="the next step")


def test_previous_and_next_titles_take_two_lines_and_never_break_a_word(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    keys = NS.keys(project, sample=sample)
    steps = [info["key"] for info in keys.values() if info["isKey"] and info["kind"] != "task"][:20]
    titles = ["Coder reruns the checks", "Coder reruns every check after the fix", "Coder reruns every single check after the careful fix"]
    NS.write(project, NS.record(run=_run_id(project), steps=[{"key": key, "title": titles[i % 3], "summary": "One."} for i, key in enumerate(steps)]))
    measure = """[...document.querySelectorAll('#panel .spNavTitle')].map((e) => {
        const r = document.createRange(); r.selectNodeContents(e); const style = getComputedStyle(e);
        return {lines: new Set([...r.getClientRects()].map((x) => Math.round(x.top))).size, shown: Math.round(e.clientHeight / parseFloat(style.lineHeight)),
                cut: e.scrollHeight > e.clientHeight + 1, wrap: style.overflowWrap + ' ' + style.wordBreak, text: e.textContent}; })"""
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        seen = []
        for title in ("Run npm test", "Result from Subagent 1", "Spawn 2 subagents"):
            page.eval("window.__belloMap.closePanel(); 0")
            page.eval(MARK_PANEL)
            page.click(_show(page, title))
            page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && !!document.querySelector('#panel .spNavTitle')", message=f"the panel of {title!r}")
            seen += page.eval(measure)
        seen = [item for item in seen if item["text"] in titles]
        assert seen, "the neighbours show the describer's titles"
        for item in seen:
            # Whole words only; at most two lines shown; cut (with an ellipsis) only when the title needs more.
            assert item["wrap"] == "normal normal" and item["shown"] <= 2, item
            assert item["cut"] == (item["lines"] > 2), item
        assert any(item["lines"] == 2 for item in seen), "a title on two lines"


def test_a_run_with_only_v1_descriptions_still_gets_a_summary_tab_with_the_title_and_the_old_summary(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    keys = NS.keys(project, sample=sample)
    NS.write(project, NS.record(run=_run_id(project), steps=[
        {"key": keys["Run npm test"]["key"], "title": "First test run fails two checks",
         "summary": "The coder ran npm test in tests/table.test.js. Two of eight checks failed."},
        {"key": keys["Result from Subagent 1"]["key"], "title": "Renderer survey comes back",
         "summary": "The survey of five renderers arrived. They agree on escaped pipes."}]))
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        # A plain v1 summary is the summary.
        _open_step(page, "Result from Subagent 1", "Renderer survey comes back")
        assert page.eval(f"{SHOWN_TEXT}('#panel .spLead')").startswith("The survey of five renderers arrived. They agree on escaped pipes.")
        # A technical one follows the page's own plain words.
        _open_step(page, "Run npm test", "First test run fails two checks")
        lead = page.eval(f"{SHOWN_TEXT}('#panel .spLead')")
        assert lead.startswith("The coder ran the project's automatic tests") and "npm" not in lead, lead
        assert page.eval(f"{SHOWN_TEXT}('#panel .spMore')") == "The coder ran npm test in tests/table.test.js. Two of eight checks failed."
        assert page.eval("document.querySelectorAll('#panel .spTab').length") == 2
        page.click("#panel .spTab[data-tab='details']")
        page.wait_for(f"!{DETAILS_TAB}.hidden", message="the Details tab")
        assert page.eval("[...document.querySelectorAll('#panel .spCmdLabel')].map((e) => e.textContent)") == ["Ran the tests"]
# ------------------------------------------------------------------------------------------------ the mascot

# The mascot: where it is, what it does, and whether it is on its way.
MASCOT = """(() => { const m = window.__belloMap.mascot(), e = document.getElementById('mascot');
    return {t: performance.now(), mode: m.mode, pose: m.pose, home: m.home, goal: m.goal, running: m.running, x: m.x, y: m.y, face: m.face,
      tf: e ? e.style.transform : null, shown: !!e && getComputedStyle(e).display !== 'none' && !!m.mover && m.mover.getBoundingClientRect().width > 4,
      rows: window.__belloMap.graph.geo.rows.length}; })()"""


def test_the_mascot_sits_on_bellos_step_and_a_setting_hides_it_for_this_viewer(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{STATUS} === 'Finished' && {AT_REST}", message="the finished run")
        got = page.eval(MASCOT)
        assert got["shown"] and got["mode"] == "sit", got
        end = page.eval("window.__belloMap.graph.geo.nodes.find((n) => n.step.kind === 'end').id")
        assert got["home"] == end, "at the end of a finished run it sits on the end"
        # it never stands in a pointer's way
        assert page.eval("getComputedStyle(document.getElementById('mascot')).pointerEvents") == "none"
        page.click("#railSettings")
        page.wait_for("!document.getElementById('settingsPop').hidden", message="the settings")
        assert page.eval("document.querySelector('#settingsPop [data-key=\"mascot\"] input').checked")
        page.click("#settingsPop [data-key='mascot'] input")
        page.wait_for(f"!{MASCOT}.shown", message="the mascot hidden")
        assert page.eval("localStorage.getItem('bello.runMap.mascot.v1')") == "off"
        assert "mascot" not in json.loads(page.eval(SETTINGS_COOKIE) or "{}"), "kept per viewer, never in the shared cookie"
        page.key("Escape")
        _reload(page)
        page.wait_for(AT_REST, message="the page again")
        assert not page.eval(MASCOT)["shown"], "still hidden after a reload"
        # hidden, it asks for nothing while the run goes on: shown again, it is back on its step
        page.eval("window.__belloMap.settings.set('mascot', true); 0")
        page.wait_for(f"{MASCOT}.shown && {MASCOT}.mode === 'sit'", message="the mascot back")


def test_with_less_motion_the_mascot_never_walks_it_is_where_it_goes_at_once(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=1462, speed=8) as url, opened(browser, url) as page:
        _paused(page)
        try:
            browser.call("Emulation.setEmulatedMedia", features=LESS_MOTION)
            page.wait_for("window.matchMedia('(prefers-reduced-motion: reduce)').matches", message="the system's setting")
            page.eval("""(() => { const m = window.__belloMap.mascot(); window.__mascotTicks = 0; const real = m.tickFn;
                m.tickFn = (now) => { window.__mascotTicks++; return real(now); }; })(); 0""")
            _record(page, MASCOT)
            _play(page)
            page.wait_for(f"{ROWS} >= 7", timeout=40, message="two more agents")
            _play(page)
            page.wait_equal(STATUS, "Paused", message="paused again")
            frames = _recorded(page)
            homes = {frame["home"] for frame in frames}
            assert len(homes) >= 2, "it went on to Bello's newer steps"
            assert {frame["mode"] for frame in frames} == {"sit"} and not any(frame["running"] for frame in frames), "it never walked"
            assert page.eval("window.__mascotTicks") == 0, "it asked for no frame"
        finally:
            browser.call("Emulation.setEmulatedMedia", features=MOTION)


def test_a_napping_mascot_asks_for_no_frames(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{STATUS} === 'Finished' && {AT_REST}", message="the finished run")
        page.eval("(() => { const m = window.__belloMap.mascot(); m.times.ended = 600; m.settle(m.home, false); })(); 0")
        page.wait_for(f"{MASCOT}.pose === 'nap'", timeout=10, message="the nap")
        got = page.eval(IDLE.replace("1200", "2500"))
        assert got == NOTHING, got
    # In a run that goes on it roams along the lines on screen and never naps; a paused replay puts it to sleep.
    with serving(project, sample=sample, until=1462, speed=0.02) as url, opened(browser, url) as page:
        _paused(page)
        _play(page)
        page.wait_for(f"window.__belloMap.model.run.replay.playing", message="playing slowly")
        page.eval("""(() => { const m = window.__belloMap.mascot(); window.__mascotTicks = 0; const real = m.tickFn;
            m.tickFn = (now) => { window.__mascotTicks++; return real(now); }; m.settle(m.home, false); })(); 0""")
        _record(page, MASCOT)
        page.wait_for(PAUSE.replace("MS", "9000"), timeout=20)
        frames = _recorded(page)
        walking = [frame for frame in frames if frame["mode"] == "walk"]
        assert walking, "it roamed"
        assert max(f["x"] for f in walking) - min(f["x"] for f in walking) > 20, "a real walk"
        assert all(f["pose"] != "nap" for f in frames), "no nap while the run goes on"
        view = page.eval("window.__belloMap.mascot().view()")
        assert all(view["x0"] - 40 <= f["x"] <= view["x1"] + 40 for f in walking), "on screen"
        # Bello's own step is where it goes: a review, the adversary, the checker, a step-in, a restart, the end
        kind = page.eval("(() => { const m = window.__belloMap.mascot(), id = m.target(window.__belloMap.graph.geo); "
                         "const n = window.__belloMap.graph.geo.nodes.find((x) => x.id === id); return n ? n.step.kind : ''; })()")
        assert kind in {"verdict", "intervene", "restart", "end"}, kind
        _play(page)
        _paused(page)
        page.wait_for(f"{MASCOT}.pose === 'nap'", timeout=15, message="asleep in the paused replay")
        ticks = page.eval("window.__mascotTicks")
        page.wait_for(PAUSE.replace("MS", "2500"))
        assert page.eval("window.__mascotTicks") == ticks, "asleep, it asks for no frame"
        assert page.eval(MASCOT)["pose"] == "nap" and not page.eval(MASCOT)["running"]


def test_the_mascot_never_turns_round_in_a_hurry_or_jumps_while_the_graph_grows(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=1462, speed=8) as url, opened(browser, url) as page:
        _paused(page)
        _record(page, MASCOT)
        _play(page)
        page.wait_for(f"{ROWS} >= 7", timeout=40, message="two more agents")
        page.wait_for(f"window.__belloMap.mascot().mode === 'sit'", timeout=20, message="the mascot arrived")
        frames = _recorded(page)
        assert any(f["mode"] in ("walk", "hop") for f in frames), "it went somewhere"
        assert len({f["rows"] for f in frames}) > 1, "while rows came"
        # it turns round at most once in 2 s, and only after a stop (a pause frame or a standstill)
        turns = [f["t"] for i, f in enumerate(frames) if i and f["face"] != frames[i - 1]["face"] and f["mode"] == "walk" and frames[i - 1]["mode"] == "walk"]
        assert turns == [], f"turned round while walking at {turns}"
        changes = [f["t"] for i, f in enumerate(frames) if i and f["face"] != frames[i - 1]["face"] and f["mode"] not in ("sit", "hop")]
        assert all(b - a >= 1900 for a, b in zip(changes, changes[1:])), changes
        # no jump: from one frame to the next it moves a short way (the graph's own glide included), unless it fades
        for a, b in zip(frames, frames[1:]):
            if {a["mode"], b["mode"]} & {"fade", "sit"}:
                continue  # a fade is the one way to leave a place at once; sitting, it goes with its step
            assert math.hypot(b["x"] - a["x"], b["y"] - a["y"]) < 40, (a, b)


def test_a_supervisor_or_triage_step_never_reads_as_a_review_that_sends_the_work_back(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    keys = NS.keys(project, sample=sample)
    alert, triage = "Runtime steps in (wake #236)", "Triage: repeated failure, wake the runtime"
    NS.write(project, NS.record(run=_run_id(project), steps=[
        {"key": keys[alert]["key"], "title": "Supervisor steps in: read the failures first", "summary": "The supervisor stepped in.",
         "plain": {"summary": "The supervisor saw two tests still failing and told the coder to read each failure first.",
                   "facts": ["2 tests still fail"]}},
        {"key": keys[triage]["key"], "title": "Triage wakes the supervisor", "summary": "Triage woke the supervisor.",
         "plain": {"summary": "Triage saw the same failure twice and woke the supervisor.",
                   "why": "Triage woke the supervisor because the same failure came twice."}}]))
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(ENDED, message="the run")
        chips = "[...document.querySelectorAll('#panel .spChip')].map((c) => c.textContent)"
        # Bello's record holds a decision for both, but neither is a review: no "Sent back", no reviewer's reason.
        _open_step(page, alert, "Supervisor steps in: read the failures first")
        assert page.eval(chips) == ["2 tests still fail"]
        assert page.eval(f"{SHOWN_TEXT}('#panel .spWhy')") == "" and "reviewer" not in page.eval(f"{SUMMARY_TAB}.innerText")
        # the describer's summary alone: no second result sentence of the page's own
        assert page.eval(f"{SHOWN_TEXT}('#panel .spLead')") == "The supervisor saw two tests still failing and told the coder to read each failure first."
        # Without facts of the model's own, the one fact is what Bello's record decided.
        _open_step(page, triage, "Triage wakes the supervisor")
        assert page.eval(chips) == ["Supervisor woken"]
        # (its "why" only says the summary again: left out)
        assert page.eval(f"{SHOWN_TEXT}('#panel .spWhy')") == "" and "Sent back" not in page.eval(f"{SUMMARY_TAB}.innerText")


def test_a_small_action_says_what_it_did_from_bellos_record(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST}", message="the run")

        def summary(title: str) -> str:
            # the action's own row (as when it is opened from its group of actions or the terminal), not its group
            row = page.wait_for(f"window.__belloMap.findNode({_js(title)})", message=f"the row {title!r}")
            page.eval(f"window.__belloMap.closePanel(); window.__belloMap.select('node', {_js(row)}, {{}}); 0")
            page.wait_for(f"{PANEL_OPEN} && {PANEL_TITLE} === {_js(title)} && !!{SUMMARY_TAB}", message=title)
            return page.eval(f"{SHOWN_TEXT}('#panel .spLead')")

        # a read by a shell command says what the command did and what came out; a read by the agent's own tool says
        # how long the file is (or that the record does not say)
        read = summary("Read TASK.md")
        assert "TASK.md" in read and ("characters" in read or "does not say how long" in read or "its output" in read), read
        wrote = summary("Write src/format.js")
        assert "wrote src/format.js" in wrote and "keeps no count of the lines" in wrote, wrote
        listed = summary("List files")
        assert listed.startswith("The coder listed") and listed != "The coder listed files. It worked.", listed
        assert "The listing showed" in listed or "not recorded" in listed or "output" in listed, listed
        ran = summary("Run node scripts/edge-matrix.js")
        assert "ran scripts/edge-matrix.js" in ran and ("It worked" in ran or "It failed" in ran), ran
        words = json.loads(page.wait_for("""import('/static/steppanel.js').then((P) => JSON.stringify({
            compound: P.shellWords('ls minisql; cat minisql/errors.py; grep -n -i -A30 "Internal layout" SPEC.md | head -80'),
            heredoc: P.shellWords("wc -c a.py; cat > /tmp/chk.py <<'EOF'\\nimport x; print(1)\\nEOF\\npython3 /tmp/chk.py; rm /tmp/chk.py"),
            loop: P.shellWords('for f in a.py b.py; do cat $f; done'),
            tests: P.shellWords('python3 -m unittest discover -s tests 2>&1 | tail -40'),
          }))""", message="the command words"))
        assert words["compound"] == ["listed minisql", "printed minisql/errors.py", 'searched SPEC.md for "Internal layout"'], words
        # a here-document's script is not read as commands; what runs after it is
        assert words["heredoc"] == ["counted the characters of a.py", "wrote /tmp/chk.py", "ran /tmp/chk.py", "removed /tmp/chk.py"], words
        assert words["loop"] == ["went through a.py and b.py one by one", "printed each file"], words
        assert words["tests"] == ["ran the tests"], words


def test_the_summary_leaves_out_an_outcome_it_already_says_and_the_page_checks_its_own_facts(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(ENDED, message="the run")
        got = json.loads(page.wait_for("""import('/static/steppanel.js').then((P) => JSON.stringify({
            near: P.repeats('The coder started five code checks together. All five finished without errors.', 'All five checks finished without errors.'),
            exact: P.repeats('It reran the tests. All 413 tests passed.', 'All 413 tests passed.'),
            other: P.repeats('The coder started five code checks together.', 'All five checks finished without errors.'),
            across: P.repeats('Five checks ran. They finished. No errors came up.', 'All five checks finished without errors.'),
            joined: P.summaryText('The coder started five code checks. All five finished without errors.', 'All five checks finished without errors.'),
            number: P.summaryText('The coder ran the full set of tests. Every test passed.', 'All 413 tests passed.'),
            both: P.summaryText("The coder ran the project's tests.", 'Two of eight checks failed.'),
            facts: P.checkFacts(['5 checks at once', '4 checks ran together', '413 tests passed', 'Output shortened', 'output was shortened'], 'All 413 tests pass'),
            skipped: P.skippedText('25,837 tokens, compression skipped (not reducing)'),
          }))""", message="the panel's checks"))
        # Nearly the same words in one sentence of the summary: a repeat; the same words spread over sentences: not.
        assert got["near"] and got["exact"] and not got["other"] and not got["across"], got
        assert got["joined"] == "The coder started five code checks. All five finished without errors.", got
        # The outcome with the number takes the place of the vaguer sentence that says the same.
        assert got["number"] == "The coder ran the full set of tests. All 413 tests passed.", got
        assert got["both"] == "The coder ran the project's tests. Two of eight checks failed.", got
        # The page's own fact check, as narration.py's: another count of checks, the title's count again, nearly the same words.
        assert got["facts"] == ["5 checks at once", "Output shortened"], got
        # A compression Bello skipped says how large the memory was, never a bare number cut at its comma.
        assert got["skipped"] == "Once Bello left it as it was: the memory held 25,837 tokens, and compressing it would not have made it smaller.", got


def test_a_batch_shows_the_key_facts_of_bellos_own_record_not_the_models(browser: Browser, tmp_path: Path) -> None:
    run, items = queued_run(tmp_path / "queued")
    finish_queued_run(run, items)
    run.at(12).note("item/completed", {"threadId": CODER, "turnId": run.turn, "item": {
        "type": "commandExecution", "command": "python3 tools/check.py part4", "cwd": "/w", "id": items[4],
        "exitCode": 0, "aggregatedOutput": "ok\n", "status": "completed", "durationMs": 3000}}, thread=CODER, turn=run.turn, item=items[4])
    run.at(13)
    keys = NS.keys(run.project)
    batch = next(info for info in keys.values() if info["kind"] == "batch")
    NS.write(run.project, NS.record(run=_run_id(run.project), steps=[{"key": batch["key"], "title": "Five checks ran side by side", "summary": "Checks.",
        "plain": {"summary": "The coder started five code checks. Four ran at once and one waited for a free slot. All five finished without errors.",
                  "outcome": "All five checks finished without errors.", "why": "The code passed its checks.",
                  "facts": ["5 at once", "no errors"], "commands": []}}]))
    with serving(run.project) as url, opened(browser, url) as page:
        page.wait_for(f"{GEO}.nodes.some((n) => n.kind === 'batch')", message="the batch")
        batch_id = page.eval(f"{GEO}.nodes.find((n) => n.kind === 'batch').id")
        page.eval(MARK_PANEL)
        page.click(_reveal(page, batch_id))
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && !!{SUMMARY_TAB}", message="the batch's panel")
        # The outcome says again what the summary's last sentence says: it is left out.
        assert page.eval(f"{SHOWN_TEXT}('#panel .spLead')").count("finished without errors") == 1
        chips = page.eval("[...document.querySelectorAll('#panel .spChip')].map((c) => c.textContent)")
        page.click("#panel .spTab[data-tab='details']")
        page.wait_for(f"!{DETAILS_TAB}.hidden", message="the Details tab")
        details = page.eval(f"{DETAILS_TAB}.innerText")
        # This (older) Bello wrote no batch record: the commands' own times say one waited for a slot.
        waits = len(re.findall(r"waited [\d.]+ s for a free slot", details))
        assert waits == 1, details
        # The facts are Bello's: four at once, one waited, all passed; never the model's "5 at once".
        assert "5 at once" not in chips and "no errors" not in chips, chips
        assert chips == ["4 at once", "1 waited for a free slot", "all passed"], chips
        # Where Bello did write its record, the facts come from it.
        recorded = json.loads(page.wait_for("""import('/static/steppanel.js').then((P) => JSON.stringify(P.batchFacts(
            {blocks: [{type: 'kv', label: "Bello's batch record", items: [['Most at once', 3], ['Waited for a slot', 2]]}]},
            [{ok: true, plain: 'Ran the style check'}, {ok: true, plain: 'Ran the type check'}, {ok: true, plain: 'Ran the docs check'},
             {ok: true, plain: 'Ran the size check'}, {ok: true, plain: 'Ran the imports check'}])))""", message="facts from a batch record"))
        assert recorded == ["3 at once", "2 waited for a free slot", "all passed"], recorded


def test_when_words_come_where_the_mascot_sits_it_hops_to_its_new_seat(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && window.__belloMap.graph.mascot && window.__belloMap.graph.mascot.mode === 'sit'", message="the mascot on its seat")
        page.wait_for(AT_REST, message="at rest")
        # Its seat as it was moves 30 px away; the next layout finds the free seat again: it hops there, it does not jump.
        frames = json.loads(page.wait_for("""new Promise((done) => {
            const g = window.__belloMap.graph, m = g.mascot, out = [];
            m.seatAt = Object.assign({}, m.seatAt, {dx: m.seatAt.dx + 30});
            m.x += 30; m.place();
            m.geo = Object.assign({}, g.geo);
            m.sync(performance.now());
            const t0 = performance.now();
            const tick = () => { out.push([m.x, m.y, m.mode]); if (performance.now() - t0 < 700) requestAnimationFrame(tick); else done(JSON.stringify(out)); };
            requestAnimationFrame(tick); })""", message="the hop"))
        assert any(mode == "hop" for _x, _y, mode in frames), "it hopped"
        assert frames[-1][2] == "sit", frames[-1]
        steps = [math.dist(a[:2], b[:2]) for a, b in zip(frames, frames[1:])]
        assert max(steps) <= 8, max(steps)
        assert abs(frames[0][0] - frames[-1][0]) >= 20, "it went over to the other seat"


# ------------------------------------------------------------------------------- round 2 (2026-11-24): fewer words

CAPTION_INFO = """(() => { const g = window.__belloMap.graph, st = g.story;
    return g.geo.captions.map((c) => { const s = st.stepById.get(c.id) || {}; return {id: c.id, kind: s.kind, lines: c.lines, time: c.time, tag: c.tag}; }); })()"""


def test_only_the_steps_that_tell_the_story_are_captioned_with_their_title_in_at_most_two_lines(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST}", message="the run")
        caps = page.eval(CAPTION_INFO)
        kinds = {"split", "ready", "verdict", "intervene", "restart", "end"}
        assert caps and all(c["kind"] in kinds for c in caps), caps
        # the step's title (the describer's, else Bello's), with its time; at most two lines where there is room
        steps = page.eval("Object.fromEntries(window.__belloMap.graph.story.steps.map((s) => [s.id, s.caption || '']))")
        assert all(" ".join(c["lines"]) == steps[c["id"]] and c["time"] and len(c["lines"]) <= 2 for c in caps), caps
        # ordinary steps (commands, test runs, batches, compressions, reads) and the task say themselves elsewhere
        plain = page.eval("window.__belloMap.graph.story.steps.filter((s) => !s.hidden && ['task', 'command', 'test', 'batch', 'compress', 'activity'].includes(s.kind)).map((s) => s.id)")
        assert plain and not set(plain) & {c["id"] for c in caps}
        assert len(caps) <= 12, len(caps)
        # captions of the same kind stand on the same side: all of Bello's stepping in, say, above its row
        sides = page.eval("window.__belloMap.graph.geo.captions.map((c) => [window.__belloMap.graph.story.stepById.get(c.id).kind, window.__belloMap.graph.story.stepById.get(c.id).row, c.side])")
        by = {}
        for kind, row, side in sides:
            by.setdefault((kind, page.eval(f"window.__belloMap.graph.geo.nodes.find((n) => n.step.row === {_js(row)}).row") if row else None), set()).add(side)
        assert all(len(v) == 1 for v in by.values()), by


def test_a_caption_is_the_describers_title_and_a_quiet_checker_has_none(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    keys = NS.keys(project, sample=sample)
    key_of = {info["kind"]: info["key"] for info in keys.values() if info["isKey"]}
    steps = [{"key": key_of["spawn"], "title": "The coder hands table work to two helpers", "summary": "Split."},
             {"key": key_of["ready"], "title": "Ready for the review", "summary": "Ready."}]
    NS.write(project, NS.record(run=_run_id(project), steps=steps))
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST}", message="the run")
        by_kind = {}
        for c in page.eval(CAPTION_INFO):
            by_kind.setdefault(c["kind"], []).append(" ".join(c["lines"]))
        assert by_kind["split"] == ["The coder hands table work to two helpers"], by_kind
        assert "Ready for the review" in by_kind["ready"], by_kind
        assert "task" not in by_kind, by_kind
        # an adversary that found nothing says so; the findings checker that kept nothing after it has no words
        quiet = page.eval("""(() => { const st = window.__belloMap.graph.story;
            const a = st.steps.find((s) => s.kind === 'verdict' && s.role === 'adversary' && /^no findings/.test(s.verdict || ''));
            const c = a && st.steps.find((s) => s.kind === 'verdict' && s.role === 'checker' && s.t >= a.t && /^no findings kept/.test(s.verdict || ''));
            return a && c ? [a.captioned, c.captioned] : null; })()""")
        assert quiet in (None, [True, False]), quiet


def test_the_mascot_sits_on_its_step_and_the_words_above_make_room(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST}", message="the run")
        step = page.eval("""(() => { const g = window.__belloMap.graph; const c = g.geo.captions.find((x) => x.side === 'above' && g.geo.nodes.some((n) => n.id === x.id));
            return c ? c.id : null; })()""")
        assert step, "a step with words above it"
        before = page.eval(f"window.__belloMap.graph.geo.captions.find((c) => c.id === {_js(step)}).y1")
        page.eval(f"(() => {{ const m = window.__belloMap.mascot(); m.halt(); m.settle({_js(step)}, false); }})(); 0")
        page.wait_for(f"{AT_REST} && window.__belloMap.graph.geo.captions.find((c) => c.id === {_js(step)}).y1 < {before} - 2", message="the words lifted")
        got = page.eval(f"""(() => {{ const g = window.__belloMap.graph, m = window.__belloMap.mascot();
            const n = g.geo.nodes.find((x) => x.id === {_js(step)}), c = g.geo.captions.find((x) => x.id === {_js(step)});
            const box = [...m.mover.querySelectorAll('path')].reduce((r, p) => {{ const q = p.getBoundingClientRect(); if (!q.width) return r;
              return [Math.min(r[0], q.left), Math.min(r[1], q.top), Math.max(r[2], q.right), Math.max(r[3], q.bottom)]; }}, [1e9, 1e9, -1e9, -1e9]);
            const svg = g.svg.getBoundingClientRect(), words = [...document.querySelectorAll('#gSvg .dCap[data-step="' + n.id + '"] text')].map((t) => t.getBoundingClientRect());
            return {{feet: box[3] - svg.top, top: box[1] - svg.top, cx: (box[0] + box[2]) / 2 - svg.left, nx: n.x, ny: n.y, nr: n.r,
                     wordsBottom: Math.max(...words.map((w) => w.bottom)) - svg.top, mode: m.mode, home: m.home}}; }})()""")
        # on top of the circle, not beside it
        assert got["mode"] == "sit" and got["home"] == step and abs(got["cx"] - got["nx"]) <= 3, got
        assert got["ny"] - got["nr"] - 4 <= got["feet"] <= got["ny"] + 2, got
        # and the words stand clear above its head
        assert got["wordsBottom"] <= got["top"] + 1, got
        # it leaves: the words go back down
        page.eval(f"(() => {{ const m = window.__belloMap.mascot(); m.lift(''); }})(); 0")
        page.wait_for(f"{AT_REST} && Math.abs(window.__belloMap.graph.geo.captions.find((c) => c.id === {_js(step)}).y1 - {before}) < 0.5", message="the words back")


def test_the_mascot_walks_only_where_a_line_is_drawn(browser: Browser, tmp_path: Path) -> None:
    for kind in ("activity-story", "legacy-goal"):
        project, sample = _project(kind, tmp_path / kind)
        with serving(project, sample=sample) as url, opened(browser, url) as page:
            page.wait_for(f"{ENDED} && {AT_REST} && window.__belloMap.mascot() && window.__belloMap.mascot().net", message="the run")
            # every level piece of its way, sampled every 5 px, lies on a line the page draws (its own rows' lines and
            # the connectors, dashes filled in and 4 px to each side: a connector's rounded corner cuts up to about
            # 2.5 px inside the straight way; a gap between two drawn pieces is far from any line)
            bad = page.eval("""(() => { const m = window.__belloMap.mascot(), net = m.net, NS = 'http://www.w3.org/2000/svg';
                const probe = document.createElementNS(NS, 'svg'); probe.style.cssText = 'position:absolute;left:0;top:0;visibility:hidden';
                document.body.appendChild(probe);
                const drawn = [...document.querySelectorAll('#gSvg .dLines path, #gSvg .dLinks path')].map((p) => {
                  const c = document.createElementNS(NS, 'path'); c.setAttribute('d', p.getAttribute('d') || ''); c.setAttribute('fill', 'none');
                  c.setAttribute('stroke', '#000'); c.setAttribute('stroke-width', '8'); c.setAttribute('transform', p.getAttribute('transform') || '');
                  probe.appendChild(c); return c; });
                const out = [];
                for (const e of net.edges.values()) {
                  if (e.kind !== 'h') continue;
                  const A = net.pts.get(e.a), B = net.pts.get(e.b);
                  for (let x = Math.min(A.x, B.x) + 1; x < Math.max(A.x, B.x) - 1; x += 5) {
                    const pt = new DOMPoint(x, A.y);
                    if (!drawn.some((c) => c.isPointInStroke(pt))) { out.push([e.id, Math.round(x), Math.round(A.y)]); break; }
                  }
                }
                probe.remove(); return out; })()""")
            assert bad == [], (kind, bad[:5])


def test_the_legend_says_who_the_mascot_is(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(ENDED, message="the run")
        page.click("#railHelp")
        page.wait_for("!document.getElementById('legend').hidden", message="the legend")
        row = page.eval("""(() => { const r = [...document.querySelectorAll('#legend .legendRow')].find((x) => /Bello, the supervisor/.test(x.textContent));
            return r ? {text: r.textContent, sprite: !!r.querySelector('svg.mascotSprite path')} : null; })()""")
        assert row and row["sprite"], row
        assert "roams the graph while the run goes on" in row["text"] and "naps when the run ends or the replay pauses" in row["text"], row


def test_the_new_years_hat_is_worn_from_november_15_to_january_15_in_every_frame(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(ENDED, message="the run")
        got = json.loads(page.wait_for("""import('/static/mascot.js').then((M) => {
            const at = (m, d) => M.hatSeason(new Date(2026, m - 1, d, 12));
            const red = (svg) => [...svg.querySelectorAll('path')].some((p) => p.getAttribute('fill') === '#E5483F');
            const white = (svg) => [...svg.querySelectorAll('path')].some((p) => p.getAttribute('fill') === '#F6F8F9');
            return JSON.stringify({season: M.HAT_SEASON, days: [at(11, 14), at(11, 15), at(12, 31), at(1, 1), at(1, 15), at(1, 16), at(7, 1)],
              withHat: M.POSES.filter((p) => red(M.spriteSvg(p, 2, 1, true)) && white(M.spriteSvg(p, 2, 1, true))).length,
              withoutHat: M.POSES.filter((p) => red(M.spriteSvg(p, 2, 1, false))).length, poses: M.POSES.length}); })""", message="the hat"))
        assert got["season"] == {"from": [11, 15], "to": [1, 15]}, got
        assert got["days"] == [False, True, True, True, True, False, False], got
        assert got["withHat"] == got["poses"] >= 13 and got["withoutHat"] == 0, got


def test_an_escalation_reads_in_order_coder_quick_check_supervisor_coder(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST}", message="the run")
        got = page.eval("""(() => { const g = window.__belloMap.graph, st = g.story, geo = g.geo;
            const kind = (id) => (st.stepById.get(id) || {}).kind, agent = (id) => (st.stepById.get(id) || {}).agent;
            return geo.connectors.filter((c) => ['trigger', 'escalate', 'intervene'].includes(c.kind)).map((c) => ({kind: c.kind, from: kind(c.from), fromAgent: agent(c.from),
              to: kind(c.to), arrow: c.arrow, d: c.d, up: c.yt < c.yf})); })()""")
        trig = [c for c in got if c["kind"] == "trigger"]
        # the coder's step that set off the quick check is linked up to it
        assert trig and all(c["to"] == "escalate" and c["fromAgent"] == "coder" and c["up"] for c in trig), got
        # every connector of the escalation carries a small arrowhead pointing the way it goes
        for c in got:
            assert c["arrow"], c
            tip = re.findall(r"M(-?[\d.]+) (-?[\d.]+)L(-?[\d.]+) (-?[\d.]+)L(-?[\d.]+) (-?[\d.]+)$", c["d"])
            assert tip, c
            y_wing, y_tip = float(tip[0][1]), float(tip[0][3])
            assert (y_tip < y_wing) == c["up"], c
        assert {c["kind"] for c in got} >= {"trigger", "escalate", "intervene"}, got
        # the arrowhead is a small piece of the same thin line
        assert page.eval("[...document.querySelectorAll('#gSvg .dLinks path')].every((p) => parseFloat(p.getAttribute('stroke-width') || '1.6') <= 2)")


def test_the_mascot_roams_only_on_screen_along_its_row_and_now_and_then_to_another(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && window.__belloMap.mascot() && window.__belloMap.mascot().net", message="the run")
        got = page.eval("""(() => { const m = window.__belloMap.mascot(), net = m.net, g = window.__belloMap.graph, now = performance.now();
            const coder = g.geo.nodes.filter((n) => (g.story.stepById.get(n.id) || {}).agent === 'coder' && net.nodePt.get(n.id));
            m.halt(); m.settle(coder[Math.floor(coder.length / 2)].id, true);
            const v = m.view(), home = net.pts.get(net.nodePt.get(m.home)).agent, spots = [];
            for (let i = 0; i < 40; i++) {
              const s = m.roamSpot();
              if (!s) continue;
              const e = net.edges.get(s.e), A = m.pt(e.a, now), B = m.pt(e.b, now);
              spots.push({x: A.x + (B.x - A.x) * s.f, y: A.y + (B.y - A.y) * s.f, row: net.pts.get(e.a).agent, kind: e.kind});
            }
            const end = m.target(g.geo);
            return {spots, v, home, end: (g.geo.nodes.find((n) => n.id === end) || {step: {}}).step.kind, times: m.times}; })()""")
        spots, v = got["spots"], got["v"]
        assert len(spots) >= 30, got
        assert all(v["x0"] <= s["x"] <= v["x1"] and v["y0"] <= s["y"] <= v["y1"] for s in spots), "only on screen"
        assert all(s["kind"] == "h" for s in spots), "it stops on a row's line, not halfway up a connector"
        assert any(s["row"] == got["home"] for s in spots) and any(s["row"] != got["home"] for s in spots), "its own row, and now and then another"
        # a finished run: the end is Bello's step; it naps only when the run ended (or a replay paused)
        assert got["end"] == "end" and "nap" not in got["times"], got


def test_the_new_year_mood_is_on_in_its_season_quiet_and_never_over_words(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    decorations = ("document.querySelectorAll('.holidayLights, .holidaySnow, .holidayLayer, .holidayCap, .holidayForest, .holidayTrees, "
                   ".holidayBall, .holidayStar, #app.festive').length")
    with _dated(browser, 12, 20), serving(project, sample=sample, until=1462, speed=0.02) as url, opened(browser, url, holiday=True) as page:
        _paused(page)
        # on by default in its season: warm pixel bulbs along the header, snow behind the graph
        got = page.eval("""(() => { const h = window.__belloMap.mascot().holiday, top = document.getElementById('top');
            const bulbs = [...document.querySelectorAll('.holidayBulb')], words = [...top.querySelectorAll('h1, .taskBtn, .stages, .runState')]
              .map((e) => e.getBoundingClientRect()).filter((r) => r.height);
            return {on: h.on, bulbs: bulbs.length, paces: new Set(h.bulbs.map((b) => Math.round(b.period))).size,
              bottom: Math.max(...bulbs.map((b) => b.getBoundingClientRect().bottom)), words: Math.min(...words.map((r) => r.top)),
              snow: !!document.querySelector('#graphArea > canvas.holidaySnow'), flakes: h.flakes.length, setting: window.__belloMap.settings.get('holiday')}; })()""")
        assert got["on"] and got["setting"] == "full" and got["bulbs"] >= 20 and got["paces"] >= 10, got
        assert got["bottom"] <= got["words"] + 1, "the bulbs hang above the header's words"
        assert got["snow"] and got["flakes"] >= 40, got
        # the snow lies under the graph (the scroller paints over it), never over the agents' names or the steps' words
        assert page.eval("(() => { const a = document.getElementById('graphArea'); return a.firstElementChild.classList.contains('holidaySnow'); })()")
        # whenever the page is seen the bulbs twinkle and the snow falls: a paused replay too, and one that plays
        drawn = "window.__belloMap.mascot().holiday.drawn"
        before = page.eval(drawn)
        page.wait_for(f"{drawn} > {before} + 5", timeout=10, message="the lights and the snow at work in a paused replay")
        _play(page)
        before = page.eval(drawn)
        page.wait_for(f"window.__belloMap.model.run.replay.playing && {drawn} > {before} + 5", timeout=10, message="the lights and the snow at work")
        # a hidden page: nothing runs
        page.eval("Object.defineProperty(document, 'hidden', {configurable: true, get: () => true}); document.dispatchEvent(new Event('visibilitychange')); 0")
        hidden = page.eval(drawn)
        page.wait_for(PAUSE.replace("MS", "1200"))
        assert page.eval(drawn) == hidden, "nothing runs while the page is hidden"
        page.eval("delete document.hidden; document.dispatchEvent(new Event('visibilitychange')); 0")
        # a link's ?holiday=off takes all of it away
        page.eval("window.__belloMap.settings.set('holiday', 'off'); 0")
        page.wait_for(f"{decorations} === 0", message="all of it gone")
    # a finished run: nothing stands by its end (M, 2026-12-02: no tree and no present there); the snow falls and the
    # lights twinkle there too, and no flake ever shows inside any words of the map
    with _dated(browser, 12, 20), serving(project, sample=sample) as url, opened(browser, url, holiday=True) as page:
        page.wait_for(f"{ENDED} && {AT_REST}", message="the run")
        page.wait_for("window.__belloMap.mascot().holiday.drawn > 12", timeout=10, message="snow falling on the finished run")
        # (looked at right after the snow's next frame: what that frame drew)
        inside = json.loads(page.wait_for("""new Promise((done) => { const h = window.__belloMap.mascot().holiday, f0 = h.snowFrames;
            const look = () => { const c = h.canvas, ctx = c.getContext('2d'), area = c.parentNode.getBoundingClientRect(); let lit = 0, boxes = 0;
              for (const e of document.querySelectorAll('#gSvg text')) {
                const r = e.getBoundingClientRect(); if (!r.width || !r.height) continue;
                const x = Math.max(0, Math.floor(r.left - area.left)), y = Math.max(0, Math.floor(r.top - area.top));
                const w = Math.min(c.width - x, Math.ceil(r.width)), hgt = Math.min(c.height - y, Math.ceil(r.height));
                if (w <= 0 || hgt <= 0) continue;
                boxes += 1;
                const px = ctx.getImageData(x, y, w, hgt).data;
                for (let i = 3; i < px.length; i += 4) if (px[i]) lit += 1;
              }
              return JSON.stringify({lit, boxes}); };
            const wait = () => (h.snowFrames > f0 + 2 ? done(look()) : requestAnimationFrame(wait)); wait(); })""", message="the snow around the words"))
        assert inside["boxes"] > 10 and inside["lit"] == 0, inside
        got = page.eval("""(() => { const h = window.__belloMap.mascot().holiday, layer = document.querySelector('.holidayLayer');
            const end = window.__belloMap.graph.geo.nodes.find((n) => n.step.kind === 'end'), box = document.getElementById('gSvg').getBoundingClientRect();
            const near = [...document.querySelectorAll('#gScroll rect, #gScroll g')].filter((e) => e.closest('.holidayLayer, .holidayForest, .holidayCap, .holidayTreeStar'))
              .map((e) => e.getBoundingClientRect()).filter((r) => r.width && Math.abs(r.left + r.width / 2 - box.left - end.x) < 80 && Math.abs(r.top + r.height / 2 - box.top - end.y) < 80);
            return {layer: layer ? [...layer.children].map((e) => e.tagName) : null, near: near.length, moving: h.moving,
              caps: document.querySelectorAll('#gSvg g[data-step] > .holidayCap').length}; })()""")
        # the mood's layer on the graph holds only what the now line's star is filled with, nothing of the mood stands within
        # 80 px of the end, and no step wears a snow cap
        assert got == {"layer": ["defs"], "near": 0, "moving": True, "caps": 0}, got
    # less motion keeps everything still
    with _dated(browser, 12, 20), serving(project, sample=sample, until=1462, speed=0.02) as url, \
            opened(browser, url, holiday=True) as page:
        browser.call("Emulation.setEmulatedMedia", features=LESS_MOTION)
        try:
            _paused(page)
            _play(page)
            page.wait_for("window.__belloMap.model.run.replay.playing", message="playing")
            before = page.eval("window.__belloMap.mascot().holiday.drawn")
            page.wait_for(PAUSE.replace("MS", "1200"))
            assert page.eval("window.__belloMap.mascot().holiday.drawn") == before, "less motion: still"
        finally:
            browser.call("Emulation.setEmulatedMedia", features=MOTION)
    # and outside November 15 to January 15 none of it, whatever the link asks
    with _dated(browser, 7, 1), serving(project, sample=sample, until=1462, speed=0.02) as url, opened(browser, url, holiday=True) as page:
        _paused(page)
        assert page.eval(decorations) == 0 and page.eval("window.__belloMap.mascot().holiday.on") is False


def test_less_motion_asked_for_while_a_snow_frame_is_on_its_way_moves_the_snow_no_more(browser: Browser, tmp_path: Path) -> None:
    """A frame of the snow asked for before less motion was asked for draws nothing when it comes (on a machine that
    draws frames slowly it can come long after)."""

    project, sample = _project("activity-story", tmp_path)
    with _dated(browser, 12, 20), serving(project, sample=sample, until=1462, speed=0.02) as url, opened(browser, url, holiday=True) as page:
        _paused(page)
        # the snow falls in a paused replay; the moment a frame of it is asked for and not yet drawn, the page is to be
        # still (the tests' switch, in the same task: no frame comes in between), and then less motion is asked for
        drawn = page.wait_for("""(() => { const h = window.__belloMap.mascot().holiday;
            if (h.snowTimer !== -1) return null; window.__belloMap.motion.off = true; return h.drawn; })()""", message="a snow frame on its way")
        browser.call("Emulation.setEmulatedMedia", features=LESS_MOTION)
        try:
            page.eval("window.__belloMap.motion.off = false; 0")
            page.wait_for(NEXT_FRAMES)
            page.wait_for(PAUSE.replace("MS", "600"))
            assert page.eval("window.__belloMap.mascot().holiday.drawn") == drawn, "less motion: still, also the frame asked for before"
        finally:
            browser.call("Emulation.setEmulatedMedia", features=MOTION)


# The New Year garland is the string of warm pixel lights the map had before the larger dress (M, 2026-12-02: the way
# ours was): along the top edge of the header and only there, a bulb every 24 px on a wire that sags 3.5 px between hooks
# about 72 px apart; each bulb 4 by 5 pixels of 1.25 px (a socket, the glass, a glint) in five warm colours in turn, with
# a soft glow of its own; each moves between three brightnesses at its own pace of 2.4 to 6 s, at once, with no fade. It
# takes no room: the header is as tall as without the mood.
LIGHTS = """(() => { const h = window.__belloMap.mascot().holiday, top = document.getElementById('top'), lights = document.querySelector('.holidayLights');
    const t = top.getBoundingClientRect(), l = lights.getBoundingClientRect(), bulbs = [...lights.querySelectorAll('.holidayBulb')];
    const at = (b) => Number((/translate\\(([-\\d.]+) /.exec(b.getAttribute('transform')) || [])[1]), cells = bulbs.map((b) => [...b.querySelectorAll('rect')]);
    const words = [...top.querySelectorAll('h1, .taskBtn, .stages, .runState')].map((e) => e.getBoundingClientRect()).filter((r) => r.height);
    const d = lights.querySelector('.holidayWire').getAttribute('d'), set = (list) => [...new Set(list)];
    return {inTop: lights.parentNode === top, box: [l.left - t.left, l.top - t.top, l.width - top.clientWidth, l.height].map(Math.round), header: t.height,
      width: top.clientWidth, bulbs: bulbs.length, xs: bulbs.map(at), cells: set(cells.map((c) => c.length)), unit: set(cells.flat().map((c) => c.getAttribute('width'))),
      glass: cells.slice(0, 5).map((c) => c[2].getAttribute('fill')), socket: set(cells.map((c) => c[0].getAttribute('fill'))),
      glint: set(cells.map((c) => c[5].getAttribute('fill'))), spans: (d.match(/Q/g) || []).length, sag: set([...d.matchAll(/Q[\\d.]+ ([\\d.]+)/g)].map((m) => m[1])),
      glows: lights.querySelectorAll('.holidayGlow').length, glowR: set([...lights.querySelectorAll('.holidayGlow')].map((g) => g.getAttribute('r'))),
      stops: set([...lights.querySelectorAll('radialGradient stop')].map((s) => s.getAttribute('stop-opacity'))),
      levels: set(h.bulbs.map((b) => b.bulb.getAttribute('opacity'))), glowLevels: set(h.bulbs.map((b) => b.glow.getAttribute('opacity'))),
      periods: [Math.min(...h.bulbs.map((b) => b.period)), Math.max(...h.bulbs.map((b) => b.period))], fade: getComputedStyle(bulbs[0]).transitionDuration,
      bottom: Math.max(...bulbs.map((b) => b.getBoundingClientRect().bottom)) - t.top, words: Math.min(...words.map((r) => r.top)) - t.top}; })()"""
# every bulb's brightness, looked at every 150 ms for 3 s: the brightnesses seen and how many times one changed
TWINKLES = """new Promise((done) => { const bulbs = window.__belloMap.mascot().holiday.bulbs, seen = new Set(); let was = null, changes = 0, n = 0;
    const look = () => { const now = bulbs.map((b) => b.bulb.getAttribute('opacity'));
      now.forEach((v, i) => { seen.add(v); if (was && was[i] !== v) changes += 1; }); was = now;
      if (++n < 20) setTimeout(look, 150); else done({seen: [...seen].sort(), changes}); };
    look(); })"""


@pytest.mark.parametrize("size", [(1440, 900), (1260, 739)])
def test_the_new_year_garland_is_the_string_of_warm_pixel_lights_along_the_header_the_map_had_before(
        browser: Browser, tmp_path: Path, size: tuple) -> None:
    project, sample = _project("activity-story", tmp_path)
    width, height = size
    with _dated(browser, 12, 20), serving(project, sample=sample, until=1462, speed=0.02) as url, \
            opened(browser, url, width=width, height=height, holiday=True) as page:
        _paused(page)
        got = page.eval(LIGHTS)
        # along the top edge of the header and only there, a strip 16 px tall that takes no room of its own
        assert got["inTop"] and got["box"] == [0, 0, 0, 16] and got["header"] == 58 + MOOD_HEADER, got
        # a bulb every 24 px from 12 px in, as many as the header's width holds
        assert got["bulbs"] == got["width"] // 24 and all(abs(x - (24 * i + 9.5)) < 0.01 for i, x in enumerate(got["xs"])), got
        # each bulb: 14 pixels of 1.25 px, a dark socket, the glass in the five warm colours in turn, a glint
        assert got["cells"] == [14] and got["unit"] == ["1.25"] and got["glass"] == ["#FF5F4F", "#FFAE3D", "#FFD36A", "#FFF1CC", "#FF8A3D"], got
        assert got["socket"] == ["#2B3038"] and got["glint"] == ["#FFFBEF"], got
        # the wire sags 3.5 px between hooks about 72 px apart; a soft glow of 6 px around each bulb
        assert got["spans"] == max(2, round(got["width"] / 72)) and got["sag"] == ["8.5"], got
        assert got["glows"] == got["bulbs"] and got["glowR"] == ["6"] and got["stops"] == ["0.55", "0"], got
        # three brightnesses for a bulb (its glow a little brighter), each bulb at its own pace of 2.4 to 6 s, with no fade
        assert set(got["levels"]) <= {"0.45", "0.72", "1.00"} and set(got["glowLevels"]) <= {"0.59", "0.79", "1.00"}, got
        assert 2400 <= got["periods"][0] and got["periods"][1] <= 6000 and got["fade"] == "0s", got
        twinkles = page.eval(TWINKLES)
        assert twinkles["changes"] >= 1 and set(twinkles["seen"]) <= {"0.45", "0.72", "1.00"}, twinkles
        # the bulbs hang inside the strip, above the header's words
        assert got["bottom"] <= 16 and got["bottom"] <= got["words"] + 1, got


# The New Year mood puts nothing on the graph's steps (M, 2026-12-02: no snow on the steps): no snow cap on a big ring, a
# mark (a "..." group, a compression) or a small ring, in no frame, whatever the steps do.
# Each drawn step: how it is drawn (a big ring, a mark, a small ring), how many things of the mood are in its group,
# what its group holds, where it is and how it fades; the snow caps anywhere at all; and whether the mood is on.
STEPS_DRESSED = """(() => { const m = window.__belloMap, g = m.graph, geo = g.geo, k = geo ? geo.k : 0;
    const out = {t: performance.now(), epoch: m.model.epoch, k, rows: geo ? geo.rows.length : 0, steps: {}, caps: document.querySelectorAll('.holidayCap').length,
      mood: !!document.querySelector('#app.festive') && m.mascot().holiday.on};
    for (const [id, rec] of g.nodeRecs) {
      const n = rec.n, kind = n.step.kind, c = new DOMPoint(n.x, n.y).matrixTransform(rec.g.getScreenCTM());
      out.steps[id] = {kind, size: kind === 'activity' || kind === 'compress' ? 'mark' : n.r > 10.5 * k - 0.01 ? 'big' : 'small',
        dressed: rec.g.querySelectorAll('[class*="holiday"]').length, op: rec.g.style.opacity, x: c.x, y: c.y,
        marks: [...rec.g.children].filter((e) => !e.classList.contains('dGhost')).map((e) => e.tagName + '.' + (e.getAttribute('class') || '')).join(' ')};
    }
    return out; })()"""
WORDS_AT = "[...document.querySelectorAll('#gSvg .dCap text')].map((t) => [t.textContent, t.getAttribute('x'), t.getAttribute('y')])"
CAPS = "document.querySelectorAll('.holidayCap').length"
# The header is this much taller in the New Year mood: none (M, 2026-12-14: no icicles under it); the string of lights
# along its top edge takes no room.
MOOD_HEADER = 0
TOP_HEIGHT = "document.getElementById('top').getBoundingClientRect().height"


def _bare_steps(frame: dict, where: str) -> None:
    """With the mood on, no step wears a snow cap or anything else of the mood's, and no snow cap is anywhere."""

    assert frame["mood"], f"{where}: the New Year mood is not on"
    for step, s in frame["steps"].items():
        assert s["dressed"] == 0, f"{where}: the {s['size']} {s['kind']} step {step} wears {s['dressed']} things of the mood"
    assert frame["caps"] == 0, f"{where}: {frame['caps']} snow caps"


def test_the_new_year_mood_puts_no_snow_cap_on_any_step_big_small_or_a_group(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with _dated(browser, 12, 20), serving(project, sample=sample) as url, opened(browser, url, holiday=True) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && !!document.querySelector('#app.festive')", message="the finished run in the mood")
        got = page.eval(STEPS_DRESSED)
        # the big steps (the task, a split, a ready, a check, the end ...), the "..." groups and the small rings: none wears
        # a snow cap or anything else of the mood's
        sizes = [s["size"] for s in got["steps"].values()]
        assert sizes.count("big") >= 5 and sizes.count("mark") >= 2 and sizes.count("small") >= 10, sizes
        _bare_steps(got, "the finished run")
        # each step holds just what it holds without the mood; the switch changes nothing on the steps, and with the mood
        # on again the words stand where they stood with it (the graph is laid out for the room it has each time)
        placed = page.eval(WORDS_AT)
        page.eval("window.__belloMap.settings.set('holiday', 'off'); 0")
        page.wait_for(f"{TOP_HEIGHT} === 58 && !document.querySelector('#app.festive')", message="the mood off")
        page.wait_for(AT_REST, message="at rest without the mood")
        plain = page.eval(STEPS_DRESSED)
        assert {i: s["marks"] for i, s in plain["steps"].items()} == {i: s["marks"] for i, s in got["steps"].items()}
        page.eval("window.__belloMap.settings.set('holiday', 'full'); 0")
        page.wait_for(f"{TOP_HEIGHT} === {58 + MOOD_HEADER}", message="the mood on again")
        page.wait_equal(WORDS_AT, placed, message="the words where they stood with the mood")
        page.wait_for(AT_REST, message="the mood on again, at rest")
        _bare_steps(page.eval(STEPS_DRESSED), "the mood on again")
    # the closest rows (fourteen agents at the smallest gap, the area scrolls down), with the story's words and on hover
    wide, wide_sample = _project("fanout", tmp_path / "fanout")
    with _dated(browser, 12, 20), serving(wide, sample=wide_sample) as url, opened(browser, url, height=700, holiday=True) as page:
        page.wait_for(f"{ENDED} && {AT_REST}", message="the finished run")
        for mode in ("story", "hover"):
            page.eval(f"window.__belloMap.settings.set('captions', {_js(mode)}); 0")
            page.wait_for(f"{GEO}.hover === {_js(mode == 'hover')} && {AT_REST}", message=f"captions {mode}")
            _bare_steps(page.eval(STEPS_DRESSED), mode)
    # out of its season the mood is not there at all, whatever the link asks
    with _dated(browser, 7, 1), serving(project, sample=sample) as url, opened(browser, url, holiday=True) as page:
        page.wait_for(f"{ENDED} && {AT_REST}", message="the finished run")
        assert page.eval("document.querySelectorAll('.holidayCap, .holidayLights, .holidaySnow, .holidayLayer').length") == 0


def test_no_new_year_snow_cap_comes_onto_a_step_in_any_frame_whatever_the_step_does(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    readers: list[ReplayReader] = []
    # The adversary's row arrives just after 1494 s: the rows make room for it, every step glides and grows smaller (1.35 to
    # 1.2 times: test_sizes_change_smoothly_when_a_new_row_makes_the_rows_smaller), and new steps fade in and grow into
    # their places.
    # (the window is as much taller as the mood's header is: the graph has the room it has without the mood)
    with _dated(browser, 12, 20), serving(project, sample=sample, until=1490, speed=4, readers=readers) as url, \
            opened(browser, url, height=900 + MOOD_HEADER, holiday=True) as page:
        _paused(page)
        _record(page, STEPS_DRESSED)
        frames = _played_until(page, f"{ROWS} >= 7", message="the seventh row")
        for i, frame in enumerate(frames):
            _bare_steps(frame, f"the new row, frame {i}")
        first, last = frames[0], frames[-1]
        assert first["k"] == pytest.approx(1.35) and last["k"] == pytest.approx(1.2), (first["k"], last["k"])
        moved = [step for step, s in first["steps"].items() if s["size"] != "small" and step in last["steps"] and abs(last["steps"][step]["y"] - s["y"]) > 20]
        assert len(moved) >= 3, "big steps went a long way"
        came = {step for frame in frames for step, s in frame["steps"].items() if s["size"] != "small" and s["op"] and float(s["op"]) < 0.9}
        assert came, "a big step came in, fading in"
        # Fit, and back; another window size: shown at once, nothing on the steps
        _record(page, STEPS_DRESSED)
        page.click("#gFit")
        page.wait_for(f"window.__belloMap.graph.fit && {AT_REST}", message="the whole run in the width")
        page.click("#gFit")
        page.wait_for(f"!window.__belloMap.graph.fit && {AT_REST}", message="the normal size again")
        page.size(1100, 720)
        page.wait_for(f"document.getElementById('gScroll').clientWidth < 1100 && {AT_REST}", message="the smaller window")
        frames = _recorded(page)
        for i, frame in enumerate(frames):
            _bare_steps(frame, f"fit and size, frame {i}")
        ways = {step: [(frame["steps"][step]["x"], frame["steps"][step]["y"]) for frame in frames if step in frame["steps"]]
                for step in last["steps"]}
        assert max(math.dist(way[0], at) for way in ways.values() for at in way) > 20, "steps went elsewhere"
        # a replay that starts again, then a jump in time: what was there is gone at once, and nothing comes onto the steps
        epoch, steps = page.eval("window.__belloMap.model.epoch"), page.eval("window.__belloMap.graph.nodeRecs.size")
        _record(page, STEPS_DRESSED)
        page.eval("document.querySelector('#replayBar [data-action=\"restart\"]').click(); 0")
        page.wait_for(f"window.__frames.some((f) => f.epoch !== {_js(epoch)} && Object.keys(f.steps).length >= 1)", timeout=30,
                      message="the run from its start")
        _play(page)
        _paused(page)
        rows = page.eval(ROWS)
        readers[0].position += 900  # (a replay that started again has no end of its own to keep it from there)
        page.wait_for(f"{ROWS} > {rows} && {AT_REST}", timeout=30, message="fifteen minutes later")
        frames = _recorded(page)
        for i, frame in enumerate(frames):
            _bare_steps(frame, f"restart and jump, frame {i}")
        # (among them the frames where the run's start, and the moment after the jump, are first drawn)
        again = next(i for i, frame in enumerate(frames) if frame["epoch"] != epoch and len(frame["steps"]) < steps)
        assert any(i > again and frame["rows"] > rows for i, frame in enumerate(frames)), "the moment after the jump drawn"


# The rest of the New Year dress (festive.js, festive.css, mascot.js Holiday): no icicles and no room for them under
# the header (the string of lights along its top takes none), the snow over the terminal and on the two floating panels, a few small
# trees with a small snowman and some presents on the terminal's snow instead of a forest (M, 2026-12-01: far too many
# trees; 2026-12-02: a few, smaller still, with a snowman and presents), and the star on top of the now line.
DRESS = """(() => { const m = window.__belloMap, h = m.mascot().holiday, box = (e) => e.getBoundingClientRect();
    const area = document.getElementById('graphArea'), name = (e) => e.tagName + (e.id ? '#' + e.id : '') + '.' + (e.getAttribute('class') || '').split(' ')[0];
    const forest = area.querySelector(':scope > .holidayForest'), panels = ['gCaps', 'gControls'].map((id) => box(document.getElementById(id)));
    const capped = (e) => { const s = getComputedStyle(e, '::before'); return s.content !== 'none' && s.backgroundImage.startsWith('url("data:image/svg+xml'); };
    const star = document.querySelector('#gSvg .holidayStar'), line = document.querySelector('#gSvg .dNow'), time = document.querySelector('#gSvg .dNowClock');
    const s = star ? box(star.querySelector('path')) : null, l = line ? box(line) : null, t = time ? box(time) : null;
    return {festive: document.getElementById('app').classList.contains('festive'), top: box(document.getElementById('top')).height,
      cells: document.querySelectorAll('.holidayBulb rect').length, bulbs: document.querySelectorAll('.holidayBulb').length,
      snow: {falls: !!area.querySelector(':scope > canvas.holidaySnow') && h.flakes.length, caps: ['.term', '#gCaps', '#gControls'].map((q) => capped(document.querySelector(q))),
        rail: ['.railMark', '.railBtn[aria-current="page"]'].map((q) => { const e = document.querySelector(q), s = getComputedStyle(e, '::before');
          return [s.content, s.backgroundImage, getComputedStyle(e).position]; })},
      area: [...area.children].map(name), panels: ['gCaps', 'gControls'].map((id) => [...document.getElementById(id).children].map(name)),
      forest: forest ? {order: [forest.previousElementSibling.className, !!(forest.compareDocumentPosition(document.getElementById('gScroll')) & 4)],
        things: [...forest.querySelectorAll('svg > g')].map((g) => { const b = g.getBBox(), cells = [...g.querySelectorAll('rect')];
          const x0 = Math.min(...cells.map((c) => +c.getAttribute('x'))), x1 = Math.max(...cells.map((c) => +c.getAttribute('x') + +c.getAttribute('width')));
          return {kind: g.dataset.kind, x: b.x + b.width / 2, x0, x1, w: x1 - x0,
            h: Math.max(...cells.map((c) => +c.getAttribute('y') + +c.getAttribute('height'))) - Math.min(...cells.map((c) => +c.getAttribute('y')))}; }),
        onPanels: [...forest.querySelectorAll('rect')].filter((c) => { const b = box(c), x = (b.left + b.right) / 2; return panels.some((p) => x > p.left + 4 && x < p.right - 4); }).length,
        stroked: [...forest.querySelectorAll('rect')].filter((c) => getComputedStyle(c).stroke !== 'none').length} : null,
      panelTrees: document.querySelectorAll('.holidayTrees').length,
      star: s ? {under: s.top >= t.bottom - 3, over: l.top >= s.bottom - 0.5 && l.top <= s.bottom + 6, on: Math.abs((s.left + s.right) / 2 - (l.left + l.right) / 2) < 1,
        own: (star.getAttribute('transform') || '') + (star.getAttribute('style') || ''), takes: getComputedStyle(star).pointerEvents} : null}; })()"""


def _none_on_another(things: list, where: str) -> None:
    """No two of the things on the terminal's snow overlap by more than a pixel (a present may touch its tree)."""

    for i, a in enumerate(things):
        for b in things[i + 1:]:
            assert not (a["x0"] < b["x1"] - 1 and b["x0"] < a["x1"] - 1), f"{where}: the {a['kind']} at {a['x']:.0f} stands on the {b['kind']} at {b['x']:.0f}"


# The New Year mood's looks (M, 2026-12-15): each viewer picks one in the settings, and it applies at once. Full: today's
# dress; Quieter: 70% of the snow, about half its size, slower and fainter, the terminal's snow half as tall and fewer
# things on it; Dots: a sparse snow of small dots, nothing on the terminal's snow; No snow: no falling snow. The garland
# and the star in every one, and no icicles. Kept for this viewer; the dots unless they picked another, and no snow for
# one who had turned the mood off.
LOOK_NOW = """(() => { const h = window.__belloMap.mascot().holiday, cap = (q) => getComputedStyle(document.querySelector(q), '::before').content !== 'none';
    const a = document.getElementById('graphArea');
    return {setting: window.__belloMap.settings.get('holiday'), kept: localStorage.getItem('bello.runMap.holiday.v2'), same: window.__belloSame === 1,
      bulbs: document.querySelectorAll('.holidayBulb').length, snow: !!document.querySelector('canvas.holidaySnow'),
      kinds: [...new Set(h.flakes.map((f) => f.kind))].sort(), flakes: h.flakes.length, size: Math.max(0, ...h.flakes.map((f) => f.size)),
      things: document.querySelectorAll('.holidayForest svg > g').length, caps: ['.term', '#gCaps', '#gControls'].map(cap),
      termCap: getComputedStyle(document.querySelector('.term'), '::before').height, star: !!h.star, area: a.clientWidth * a.clientHeight,
      panelCaps: ['#gCaps', '#gControls'].map((q) => { const b = getComputedStyle(document.querySelector(q), '::before'); return [b.top, b.height]; }),
      icicles: getComputedStyle(document.getElementById('top'), '::after').content,
      switch: (() => { const s = getComputedStyle(document.getElementById('gCaps')); return [s.overflowX, s.overflowY, s.clipPath]; })()}; })()"""
PLANTED = "(() => { const h = window.__belloMap.mascot().holiday; return !h.forestTimer && h.forestKey === h.forestSig(); })()"


def test_each_viewer_picks_the_new_year_look_in_the_settings_and_it_applies_at_once(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    look_input = "#settingsPop [data-key='holiday'] input"
    with _dated(browser, 12, 20), serving(project, sample=sample, until=1462, speed=0.02) as url, opened(browser, url, holiday=None) as page:
        # what this viewer keeps: no snow where they had turned the mood off, the dots where they never chose
        for kept, look in (("off", "none"), (None, "dots"), ("quiet", "quiet")):
            store = "localStorage.removeItem(K)" if kept is None else f"localStorage.setItem(K, {_js(kept)})"
            page.eval(f"(() => {{ const K = 'bello.runMap.holiday.v2'; {store}; window.__belloStale = true; location.replace(location.pathname + '?view=rows'); }})(); 0")
            page.wait_for(READY, timeout=20, message=f"the page with {kept} kept")
            assert page.eval("window.__belloMap.settings.get('holiday')") == look, kept
        _paused(page)
        page.click("#railSettings")
        page.wait_for("!document.getElementById('settingsPop').hidden", message="the settings")
        assert page.eval(f"[...document.querySelectorAll(\"{look_input} + span\")].map((e) => e.textContent)") == ["Full", "Quieter", "Dots", "No snow"]
        assert page.eval(f"document.querySelector(\"{look_input}:checked\").value") == "quiet"
        page.eval("window.__belloSame = 1; 0")
        for look in ("full", "quiet", "dots", "none"):
            page.click(f"{look_input}[value='{look}']")
            page.wait_for(f"window.__belloMap.settings.get('holiday') === {_js(look)} && window.__belloMap.mascot().holiday.on", message=f"the look {look}")
            if look in ("full", "quiet"):
                page.wait_for(PLANTED, message="the trees planted")
            got = page.eval(LOOK_NOW)
            # at once, on the same page, and kept for this viewer
            assert got["same"] and got["kept"] == look and got["icicles"] == "none" and got["star"] and got["bulbs"] >= 20, got
            # the captions switch still cuts what does not fit its width, but where it wears snow, by a clip that leaves the
            # room above it to the snow: its own overflow stays visible, so no engine cuts the snow's top flat (M, 2026-12-15)
            if look in ("full", "quiet"):
                assert got["switch"] == ["visible", "visible", "inset(-8px 0px 0px round 0px 0px 11px 11px)"], got
            else:
                assert got["switch"] == ["hidden", "hidden", "none"], got
            if look == "full":
                assert got["snow"] and got["kinds"] == ["dot", "flake", "light"] and got["things"] == 8, got
                assert got["caps"] == [True, True, True] and got["termCap"] == "12px" and got["panelCaps"] == [["-7px", "12px"]] * 2, got
            elif look == "quiet":
                assert got["snow"] and got["kinds"] == ["dot", "flake", "light"] and got["size"] <= 9.5, got
                assert got["flakes"] == round(got["area"] / 16000 * 0.7), got
                assert 3 <= got["things"] <= 5 and got["caps"] == [True, True, True] and got["termCap"] == "6px", got
                # the snow on the two floating panels half as tall too (M, 2026-12-15), within the room above the switch
                assert got["panelCaps"] == [["-4px", "6px"]] * 2, got
            elif look == "dots":
                assert got["snow"] and got["kinds"] == ["dot"] and got["size"] <= 2.5, got
                assert got["flakes"] == round(got["area"] / 16000 * 0.9), got
                assert got["things"] == 0 and got["caps"] == [False, False, False], got
            else:
                assert not got["snow"] and got["flakes"] == 0 and got["things"] == 0 and got["caps"] == [False, False, False], got


def test_the_new_year_dress_has_a_few_small_trees_a_snowman_and_presents_on_the_snow_and_a_star_on_the_now_line(
        browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    extras = "document.querySelectorAll('.holidaySnow, .holidayForest, .holidayStar, #app.festive').length"
    with _dated(browser, 12, 20), serving(project, sample=sample, until=1462, speed=0.02) as url, opened(browser, url, holiday=True) as page:
        _paused(page)
        # (the trees are planted again a moment after the widths around them stopped changing: the replay's controls, the names)
        page.wait_for("(() => { const h = window.__belloMap.mascot().holiday; return !h.forestTimer && h.forestKey === h.forestSig(); })()",
                      message="the trees planted for the widths as they are")
        got = page.eval(DRESS)
        # the header as tall as without the mood; the string of warm pixel bulbs along its top edge
        assert got["festive"] and got["top"] == 58 + MOOD_HEADER and got["bulbs"] >= 20 and got["cells"] == 14 * got["bulbs"], got
        assert page.eval("getComputedStyle(document.getElementById('top'), '::after').content") == "none", "no icicles under the header"
        # the snow falls behind the graph and lies on the terminal's top edge and on the two floating panels, not on the
        # rail's "B" tile or its map button (M, 2026-12-02), which are as they are without the mood
        assert got["snow"]["falls"] >= 40 and got["snow"]["caps"] == [True, True, True], got["snow"]
        # on the terminal's snow, under the graph and over the falling snow: four small trees, one small snowman and three
        # presents, each beside a tree; the trees well under the 42 px of the smallest in the few-trees picture M chose
        # (at most 24 by 34 px), the snowman 14 by 15, a present 9 by 8; nothing where the floating panels are and none
        # on them; pixels without an outline
        forest = got["forest"]
        assert forest and forest["order"] == ["holidaySnow", True] and got["panelTrees"] == 0, forest
        things = forest["things"]
        kinds = {kind: [s for s in things if s["kind"] == kind] for kind in ("tree", "snowman", "gift")}
        assert len(things) == 8 and [len(kinds[k]) for k in ("tree", "snowman", "gift")] == [4, 1, 3], things
        assert all(s["w"] <= 24 and s["h"] <= 34 for s in kinds["tree"]) and max(s["h"] for s in kinds["tree"]) > min(s["h"] for s in kinds["tree"]), things
        assert all(s["w"] <= 14 and s["h"] <= 15.5 for s in kinds["snowman"]) and all(s["w"] <= 9.5 and s["h"] <= 8 for s in kinds["gift"]), things
        assert all(min(abs(g["x"] - tr["x"]) for tr in kinds["tree"]) <= 20 for g in kinds["gift"]), "each present beside a tree"
        xs = sorted(s["x"] for s in things if s["kind"] != "gift")
        assert min(b - a for a, b in zip(xs, xs[1:])) >= 40, ("spread over the strip", xs)
        assert forest["onPanels"] == 0 and forest["stroked"] == 0, forest
        _none_on_another(things, "1440 px")
        # the gold star stands on top of the now line, under the line's time; the line starts under it
        star = got["star"]
        assert star == {"under": True, "over": True, "on": True, "own": "", "takes": "none"}, star
        # a narrow window has less free snow: fewer things stand there, never one on another
        page.size(900, 700)
        page.wait_for("(() => { const h = window.__belloMap.mascot().holiday; return innerWidth === 900 && !h.forestTimer && h.forestKey === h.forestSig(); })()",
                      message="the trees planted again for the narrow window")
        narrow = page.eval(DRESS)["forest"]
        assert narrow and 3 <= len(narrow["things"]) < len(things) and narrow["onPanels"] == 0, narrow
        _none_on_another(narrow["things"], "900 px")
        page.size(1440, 900)
        # without the mood (a link's ?holiday=off) all of it is gone, and the header is as it is without the mood
        page.eval("window.__belloMap.settings.set('holiday', 'off'); 0")
        page.wait_for(f"{extras} === 0 && {TOP_HEIGHT} === 58", message="the dress off")
        page.wait_for(AT_REST, message="at rest without the mood")
        plain = page.eval(DRESS)
        assert got["area"] == ["CANVAS.holidaySnow", "DIV.holidayForest"] + plain["area"] and got["panels"] == plain["panels"], (got, plain)
        assert plain["snow"]["caps"] == [False, False, False], plain["snow"]
        assert got["snow"]["rail"] == plain["snow"]["rail"] and all(r[0] == "none" and r[1] == "none" for r in got["snow"]["rail"]), (got["snow"], plain["snow"])
    # out of its season none of it, whatever the link asks
    with _dated(browser, 7, 1), serving(project, sample=sample, until=1462, speed=0.02) as url, opened(browser, url, holiday=True) as page:
        _paused(page)
        assert page.eval(extras) == 0 and page.eval(TOP_HEIGHT) == 58


# A test step in the New Year mood (M, 2026-12-01: that the glass ball under a passed test opens its step was not
# obvious): no ball hangs under it, nor anything else; it keeps its own dot, green where the tests passed and red where
# some failed, and it and its panel say what the tests showed word for word as without the mood.
TEST_STEPS = """(() => [...window.__belloMap.graph.nodeRecs.values()].filter((r) => r.n.step.kind === 'test').map((r) => {
    const dot = r.g.firstElementChild, s = getComputedStyle(dot), d = dot.getBoundingClientRect();
    return {id: r.n.id, ok: r.n.step.color === 'ok', dot: [dot.tagName, s.fill, s.fillOpacity, s.opacity, s.visibility, Math.round(d.width)],
      marks: [...r.g.children].map((e) => e.tagName + '.' + (e.getAttribute('class') || '')),
      label: r.g.getAttribute('aria-label') || '', title: (r.g.querySelector('title') || {}).textContent || '',
      // (the hit area, drawn last, is a little larger than the dot; nothing else of the step reaches below the dot)
      below: [...r.g.querySelectorAll('*')].filter((e) => { const b = e.getBoundingClientRect(); return e !== r.g.lastElementChild && b.height && b.bottom > d.bottom + 1; }).length}; }))()"""


def test_a_test_step_looks_and_reads_in_the_new_year_mood_as_without_it(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)

    def panels(page: Browser, steps: list) -> dict:
        texts = {}
        for t in steps:
            page.eval(f"window.__belloMap.closePanel(); window.__belloMap.select('node', {_js(t['id'])}, {{}}); 0")
            page.wait_for(f"{PANEL_OPEN} && !!{PANEL_TITLE} && {AT_REST}", message=f"the panel of {t['id']}")
            texts[t["id"]] = page.eval(PANEL_TEXT)
        page.eval("window.__belloMap.closePanel(); 0")
        return texts

    with _dated(browser, 12, 20), serving(project, sample=sample) as url, opened(browser, url, holiday=True) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && !!document.querySelector('#app.festive')", message="the finished run in the mood")
        dressed = page.eval(TEST_STEPS)
        assert any(t["ok"] for t in dressed), dressed
        assert page.eval("document.querySelectorAll('.holidayBall').length") == 0, "no glass ball anywhere"
        for t in dressed:
            # its own dot, filled, and nothing of the step hangs below it
            assert t["dot"][0] == "circle" and t["dot"][2:5] == ["1", "1", "visible"] and t["below"] == 0, t
        texts = panels(page, dressed)
        assert all(texts.values()), texts
        # the same steps without the mood: the same dots in the same colours, the same words on the step and in its panel
        page.eval("window.__belloMap.settings.set('holiday', 'off'); 0")
        page.wait_for(f"!document.querySelector('#app.festive') && {AT_REST}", message="the mood off")
        assert page.eval(TEST_STEPS) == dressed
        assert panels(page, dressed) == texts
        ok = {t["dot"][1] for t in dressed if t["ok"]}
        assert len(ok) == 1 and not ok & {t["dot"][1] for t in dressed if not t["ok"]}, dressed


def test_the_new_year_mood_leaves_the_steps_to_the_pointer_and_the_keyboard_and_asks_for_no_frame_but_the_snows(
        browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with _dated(browser, 12, 20), serving(project, sample=sample) as url, opened(browser, url, holiday=True) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && !!document.querySelector('#app.festive') && {CAPS} === 0", message="the finished run")
        # the snow falls and the lights twinkle: every frame the page asks for is one the snow draws
        got = page.eval("""(async () => { const h = window.__belloMap.mascot().holiday, real = window.requestAnimationFrame, f0 = h.snowFrames;
            let asked = 0;
            window.requestAnimationFrame = (fn) => { asked++; return real.call(window, fn); };
            try { await new Promise((done) => setTimeout(done, 1500)); } finally { window.requestAnimationFrame = real; }
            return {asked, snow: h.snowFrames - f0, timers: [!!window.__belloMap.graph.timer, !!window.__belloMap.state.ticker]}; })()""")
        assert got["snow"] >= 5 and abs(got["asked"] - got["snow"]) <= 1 and got["timers"] == [False, False], got
        # the mascot sits on the end, which wears nothing of the mood's: its sprite is drawn over the graph
        end = page.eval("window.__belloMap.graph.geo.nodes.find((n) => n.step.kind === 'end').id")
        assert page.eval(f"""(() => {{ const m = window.__belloMap.mascot(), svg = document.getElementById('gSvg');
            const me = document.getElementById('mascot'), step = document.querySelector({_js(_step_sel(end))});
            return m.home === {_js(end)} && m.mode === 'sit' && !step.querySelector('[class*="holiday"]')
              && me.parentNode === svg.parentNode && !!(svg.compareDocumentPosition(me) & Node.DOCUMENT_POSITION_FOLLOWING); }})()""")
        # the keyboard: one tab stop as ever, and a step focused from the keyboard lights its own ring
        assert page.eval("document.querySelectorAll('#gSvg [tabindex=\"0\"]').length") == 1
        page.eval(f"document.querySelector({_js(_step_sel(end))}).focus(); 0")
        page.key("ArrowLeft")
        page.eval(f"document.querySelector({_js(_step_sel(end))}).focus(); 0")
        lit = page.eval("""(() => { const e = document.activeElement, ring = e.firstElementChild;
            return {visible: e.matches(':focus-visible'), dressed: e.querySelectorAll('[class*="holiday"]').length, ring: ring.tagName,
              stroke: getComputedStyle(ring).stroke}; })()""")
        assert lit == {"visible": True, "dressed": 0, "ring": "circle", "stroke": "rgb(255, 255, 255)"}, lit
        # a hover on the top of a check, where a snow cap stood before, shows that step's card, and a click there opens it
        check = page.eval("""(() => { const g = window.__belloMap.graph;
            for (const [id, rec] of g.nodeRecs) { const n = rec.n;
              if (n.step.kind !== 'verdict') continue;
              const p = new DOMPoint(n.x, n.y - n.r * 0.7).matrixTransform(rec.g.getScreenCTM());
              if (p.y > 60 && p.y < innerHeight - 60) return {id, x: p.x, y: p.y}; }
            return null; })()""")
        assert check, "a check in view"
        page.hover(check["x"], check["y"])
        page.wait_for(f"{TIP} !== null && window.__belloMap.graph.hover === {_js(check['id'])}", message="the check's card")
        page.click_at(check["x"], check["y"])
        page.wait_for(f"{PANEL_OPEN} && {SELECTED} === {_js(check['id'])}", message="the check opened")
    # with less motion the mood is simply there, and a page where nothing changes asks for no frame and runs no timer
    browser.call("Emulation.setEmulatedMedia", features=LESS_MOTION)
    try:
        with _dated(browser, 12, 20), serving(project, sample=sample) as url, opened(browser, url, holiday=True) as page:
            page.wait_for(f"{ENDED} && {AT_REST} && !!document.querySelector('#app.festive') && {CAPS} === 0", message="the finished run")
            page.wait_for(NEXT_FRAMES)
            assert page.eval(IDLE) == NOTHING
    finally:
        browser.call("Emulation.setEmulatedMedia", features=MOTION)



def test_the_mascot_roams_on_a_single_short_row_and_never_naps_while_the_run_goes_on(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=60, speed=0.02) as url, opened(browser, url) as page:
        _paused(page)
        # a drawn row with no step to go with (as at the start of a live run): its line is walkable all the same
        got = json.loads(page.wait_for("""import('/static/mascot.js').then((M) => { const geo = window.__belloMap.graph.geo;
            const net = M.network({...geo, nodes: []}); return JSON.stringify({segs: geo.lineSegs.length, pts: net.pts.size, edges: net.edges.size}); })""",
                                       message="the walking network"))
        assert got["segs"] >= 1 and got["pts"] >= 2 and got["edges"] >= 1, got
        _play(page)
        page.wait_for("window.__belloMap.model.run.replay.playing", message="playing slowly")
        page.eval("(() => { const m = window.__belloMap.mascot(); m.setPose('nap'); m.settle(m.home, false); })(); 0")
        _record(page, MASCOT)
        page.wait_for(PAUSE.replace("MS", "7000"), timeout=20)
        frames = _recorded(page)
        assert page.eval("window.__belloMap.graph.geo.rows.length") == 1, "one row only"
        assert any(f["mode"] == "walk" for f in frames), "it roams on the one row"
        assert all(f["pose"] != "nap" for f in frames[5:]), "awake while the run goes on"


def test_a_small_action_shows_what_a_newer_bello_records_lines_a_listing_and_the_whole_command(browser: Browser, tmp_path: Path) -> None:
    run = RealRun(tmp_path / "recorded")
    run.at(2).note("turn/started", {"threadId": CODER, "turn": {"id": run.turn, "status": "inProgress"}}, thread=CODER, turn=run.turn)
    # a write as Bello's tools record it now: the lines it added and removed
    run.at(4).item({"type": "fileChange", "tool": "edit_file", "changes": [{"path": f"{WORK}/src/parser.py", "kind": {"type": "update"},
                                                                         "added": 42, "removed": 7}]})
    # a listing before other output: the start of the output keeps the names
    listing = "\n".join(["__init__.py", "lexer.py", "parser.py", "values.py"]) + "\n" + "\n".join(f"spec line {n}: words" for n in range(60))
    run.at(6).command("ls src; grep -n spec SPEC.md", output=listing)
    script = "python3 - <<'EOF'\nfrom src.parser import parse\nfor text in ['SELECT 1', 'SELECT (1 + 2)']:\n    print(parse(text))\nEOF"
    run.at(8).command(script, output="Select(1)\nSelect(3)\n")
    run.at(10).finish("complete", "completed normally")
    with serving(run.project) as url, opened(browser, url) as page:
        page.wait_for(ENDED, message="the run")

        def summary(title: str) -> dict:
            row = page.wait_for(f"window.__belloMap.findNode({_js(title)})", message=f"the row {title!r}")
            page.eval(f"window.__belloMap.closePanel(); window.__belloMap.select('node', {_js(row)}, {{}}); 0")
            page.wait_for(f"{PANEL_OPEN} && {PANEL_TITLE} === {_js(title)} && !!{SUMMARY_TAB}", message=title)
            return page.eval("""(() => ({lead: document.querySelector('#panel .spLead').innerText,
                code: (document.querySelector('#panel .spSummary .spCode') || {}).textContent || '',
                chips: [...document.querySelectorAll('#panel .spChip')].map((c) => c.textContent)}))()""")

        wrote = summary("Write src/parser.py")
        assert "src/parser.py (+42/−7 lines)." in wrote["lead"] and "keeps no count" not in wrote["lead"], wrote
        assert "+42 / −7 lines" in wrote["chips"], wrote
        listed = summary("List files")
        assert "The listing showed 4 entries: __init__.py, lexer.py, parser.py and values.py." in listed["lead"], listed
        assert "not recorded" not in listed["lead"] and listed["code"] == "ls src; grep -n spec SPEC.md", listed
        ran = summary("Run python3 -")
        assert "ran a short Python script" in ran["lead"] and "only the start" not in ran["lead"], ran
        assert ran["code"] == script, "the whole command line, the script fed through stdin included"


# --------------------------------------------------------------------------- ask the mascot
ASK = "window.__belloMap.mascot().ask"
THE_MASCOT = "window.__belloMap.mascot()"
MASCOT_SAYS = "document.querySelector('.mascotHit').getAttribute('aria-label')"  # its button's name for a screen reader


def _ask_runner(jobs: list[dict[str, Any]], gate: threading.Event | None = None, replies: list[dict[str, Any]] | None = None):
    def runner(job: dict[str, Any]) -> dict[str, Any]:
        jobs.append(job)
        if gate is not None:
            # (until the test lets the answer go, or as long as its waits may take: they go by the page's time)
            gate.wait(20 * SLOWER)
        if replies:
            return replies.pop(0)
        refs = [step["id"] for step in job["steps"] if step["kind"] in {"spawn", "spawned"}][:3]
        return {"ok": True, "answer": "Two helpers worked beside the coder.\n\nOne surveyed renderers; one listed edge cases.",
                "refs": refs, "facts": ["2 helpers"], "where": refs[0], "usage": {"input_total": 21000, "output": 400}, "ms": 6100}
    return runner


def _asks(project: Path, runner) -> Callable[[Engine], Any]:
    from supervisor.ui.ask import Asker

    return lambda engine: Asker(engine, runner=runner)


def test_ask_the_mascot_it_walks_there_reads_and_answers_with_numbered_steps_and_a_follow_up(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    jobs: list[dict[str, Any]] = []
    gate = threading.Event()
    with serving(project, sample=sample, asker=_asks(project, _ask_runner(jobs, gate))) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && {ASK}.enabled === true && !!document.querySelector('.mascotHit')", message="a map that takes questions")
        page.eval(f"{THE_MASCOT}.halt(); {THE_MASCOT}.settle({THE_MASCOT}.target(window.__belloMap.graph.geo), true); 0")
        page.click(".mascotHit")
        page.wait_for("!!document.querySelector('.askInput') && document.activeElement === document.querySelector('.askInput .askText')",
                      message="the input line by the mascot, ready to type")
        assert page.eval("[...document.querySelectorAll('.askHint')].map((b) => b.textContent)") == [
            "Is the run stuck?", "What is the coder doing?", "What did the subagents do?"]
        page.type("What did the helpers do?")
        page.key("Enter")
        page.wait_for(f"!!{ASK}.pending && {THE_MASCOT}.asking === 'reading' && !document.querySelector('.askInput')", message="the question went")
        where = page.eval(f"{ASK}.pending.where")
        assert page.eval(f"window.__belloMap.graph.story.stepById.get({_js(where)}).title") == "Spawn 2 subagents"
        page.wait_for(f"{THE_MASCOT}.mode === 'walk'", message="it walks there along the lines")
        page.wait_for(f"{THE_MASCOT}.home === {_js(where)} && {THE_MASCOT}.mode === 'sit' && {THE_MASCOT}.pose === 'read'", timeout=30,
                      message="it reads at the step the question is about")
        page.wait_for("/^Reading the record · \\d+ s$/.test((document.querySelector('.askThink') || {}).textContent || '')", message="reading")
        gate.set()
        page.wait_for(f"{THE_MASCOT}.asking === 'ready' && !document.querySelector('.askThink')", timeout=15, message="the answer is ready")
        assert page.eval(f"{THE_MASCOT}.aura.getAttribute('display') !== 'none' && {THE_MASCOT}.aura.getBoundingClientRect().width > 20"), "the yellow aura"
        assert page.eval(f"{THE_MASCOT}.badge.getAttribute('display') !== 'none' && {THE_MASCOT}.badge.textContent.includes('!')"), "the ! mark"
        view = page.eval(SCROLLED)
        page.click(".mascotHit")
        page.wait_for("!!document.querySelector('.askPanel')", message="the answer panel")
        got = page.eval("""(() => { const p = document.querySelector('.askPanel');
            return {q: p.querySelector('h4').textContent, meta: p.querySelector('.askMeta').textContent,
                    answer: [...p.querySelectorAll('.askAnswer')].map((e) => e.textContent), facts: [...p.querySelectorAll('.askFact')].map((e) => e.textContent),
                    refs: [...p.querySelectorAll('.askRef')].map((e) => [e.querySelector('.askRefN').textContent, e.querySelector('.askRefT').textContent]),
                    rings: [...document.querySelectorAll('.askRingN')].map((e) => e.textContent), docked: p.classList.contains('docked')}; })()""")
        assert got["q"] == "What did the helpers do?" and got["meta"] == "asked at 35:02 · 6 s · 21k tokens", got
        assert got["answer"] == ["Two helpers worked beside the coder.", "One surveyed renderers; one listed edge cases."]
        assert got["facts"] == ["2 helpers"] and [n for n, _ in got["refs"]] == ["1", "2", "3"] and got["rings"] == ["1", "2", "3"]
        assert got["refs"][0][1] == "Spawn 2 subagents", got
        hidden = page.eval("""(() => { const p = document.querySelector('.askPanel').getBoundingClientRect();
            return [...document.querySelectorAll('.askRing, .askRingN')].filter((r) => { const b = r.getBoundingClientRect();
              return b.right > p.left && b.left < p.right && b.bottom > p.top && b.top < p.bottom; }).length; })()""")
        assert hidden == 0, "the panel stands where it hides none of the steps it names"
        assert page.eval(SCROLLED)[0] == view[0], "nothing it names under the panel: the view does not move"
        # a numbered step opens on a click
        page.click(".askRef")
        page.wait_for(f"{PANEL_OPEN} && {SELECTED} === {_js(where)}", message="the first numbered step opens")
        # the next question goes from the field below the answer, with the first one as its context
        page.wait_for("!!document.querySelector('.askPanel .askText')", message="the follow-up field")
        page.eval("document.querySelector('.askPanel .askText').focus(); 0")
        page.type("And which one finished first?")
        page.key("Enter")
        page.wait_for(f"{THE_MASCOT}.asking === 'ready'", timeout=15, message="the follow-up is answered")
        assert jobs[1]["question"] == "And which one finished first?"
        assert jobs[1]["history"] == [{"question": "What did the helpers do?", "answer": jobs and "Two helpers worked beside the coder.\n\nOne surveyed renderers; one listed edge cases."}]
        page.key("Escape")


def test_the_answer_docks_at_the_right_edge_and_waits_on_a_tab_when_the_mascot_is_off_screen(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    jobs: list[dict[str, Any]] = []
    end = [{"ok": True, "answer": "It ended accepted by the second completion review.", "facts": [], "usage": {}, "ms": 900}]

    def runner(job: dict[str, Any]) -> dict[str, Any]:
        ids = [step["id"] for step in job["steps"]]
        return {**end[0], "refs": ids[-3:], "where": ids[-1]}

    with serving(project, sample=sample, asker=_asks(project, runner)) as url, opened(browser, url, width=760) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && {ASK}.enabled === true && !!document.querySelector('.mascotHit')", message="a map that takes questions")
        page.eval(f"{ASK}.submit('How did it end?'); 0")
        page.wait_for(f"{THE_MASCOT}.asking === 'ready' && {THE_MASCOT}.mode === 'sit'", timeout=30, message="the answer is ready")
        assert page.eval(f"window.__belloMap.graph.story.stepById.get({THE_MASCOT}.home).kind") == "end"
        # off screen: a tab at the graph's edge, at the mascot's height, pointing its way
        page.eval("window.__belloMap.graph.scroll.scrollLeft = 0; 0")
        page.wait_for("!!document.querySelector('.askEdge')", message="the tab at the edge")
        assert page.eval("document.querySelector('.askEdge').textContent") == "Bello has an answer →"
        page.click(".askEdge")
        page.wait_for(f"!!document.querySelector('.askPanel') && {THE_MASCOT}.inView(performance.now()) && !document.querySelector('.askEdge')",
                      message="the view goes to the mascot and the answer opens")
        page.click(".askPanel .askClose")
        # the mascot close to the right edge: the panel docks there, and the rings stay on the steps
        page.eval(f"(() => {{ const m = {THE_MASCOT}, v = m.view(); window.__belloMap.graph.scroll.scrollLeft += m.x - (v.x1 - 120); }})(); 0")
        page.wait_for(f"{THE_MASCOT}.inView(performance.now())", message="the mascot in view")
        page.eval(f"{ASK}.submit('How did it end?'); 0")
        page.wait_for(f"{THE_MASCOT}.asking === 'ready'", timeout=30, message="answered again")
        page.click(".mascotHit")
        page.wait_for("!!document.querySelector('.askPanel')", message="the panel")
        assert page.eval("document.querySelector('.askPanel').classList.contains('docked')")
        box = page.eval("(() => { const p = document.querySelector('.askPanel').getBoundingClientRect(), a = document.getElementById('graphArea').getBoundingClientRect();"
                        " return {right: a.right - p.right, top: p.top - a.top}; })()")
        assert 0 <= box["right"] <= 20 and 0 <= box["top"] <= 20, box
        assert page.eval("document.querySelectorAll('.askRing').length") == 3
        # a window this narrow: the panel may lie over the rings, but the mascot is kept in view, clear of it
        page.wait_for(AT_REST, message="at rest")
        clear = page.eval(CLEAR)
        assert "mascotHit" not in clear["hidden"] + clear["out"], clear
        page.click(".askPanel .askClose")
        page.wait_for(f"!document.querySelector('.askPanel') && !document.querySelector('.askRing') && {THE_MASCOT}.asking === ''", message="closed")


def test_a_failed_answer_says_why_and_try_again_asks_once_more(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    jobs: list[dict[str, Any]] = []
    replies = [{"ok": False, "error": "the model did not reply within 2 minutes"}]
    with serving(project, sample=sample, asker=_asks(project, _ask_runner(jobs, replies=replies))) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && {ASK}.enabled === true && !!document.querySelector('.mascotHit')", message="a map that takes questions")
        page.eval(f"{ASK}.submit('Is the run stuck?'); 0")
        page.wait_for(f"{THE_MASCOT}.asking === 'ready'", timeout=30, message="the failed answer is ready")
        page.click(".mascotHit")
        page.wait_for("!!document.querySelector('.askPanel .askFail')", message="the failure")
        assert page.eval("document.querySelector('.askFail').textContent") == (
            "I could not get an answer: the model did not reply within 2 minutes. Nothing was changed in the run.")
        assert page.eval("[...document.querySelectorAll('.askPanel .askBtn')].map((b) => b.textContent)") == ["Try again", "Ask something else"]
        page.click(".askPanel .askBtn.primary")
        page.wait_for(f"{THE_MASCOT}.asking === 'ready' && {ASK}.ready && {ASK}.ready.state === 'answered'", timeout=30, message="asked once more")
        assert [job["question"] for job in jobs] == ["Is the run stuck?", "Is the run stuck?"]


def test_a_long_silence_shows_who_thinks_how_long_by_the_current_time_line(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    # 13:00 into the recording: Subagent 1's last action ended 5 minutes before, and the record goes on after it
    with serving(project, sample=sample, until=780, asker=_asks(project, _ask_runner([]))) as url, opened(browser, url) as page:
        page.wait_for(f"{AT_REST} && {ASK}.enabled === true", message="a map that takes questions")
        page.wait_for("!!document.querySelector('.askSilence')", timeout=20, message="the silence hint")
        got = page.eval("""(() => { const p = document.querySelector('.askSilence'), g = window.__belloMap.graph;
            return {text: p.textContent, gone: p.classList.contains('gone'), x: parseFloat(p.style.left), now: g.geo.now.x}; })()""")
        assert got["text"] == "Subagent 1 thinking 5 min · process alive" and not got["gone"], got
        assert abs(got["x"] - (got["now"] + 8)) < 1, "by the current-time line"


def test_an_older_map_server_takes_no_questions_and_the_mascot_says_so(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && {ASK}.enabled === false && !!document.querySelector('.mascotHit')", message="no questions here")
        assert page.eval(f"{MASCOT_SAYS}") == "This map server takes no questions: restart it to ask", "its button says so to a screen reader too"
        page.click(".mascotHit")
        page.wait_for("!!document.querySelector('.askTip')", message="the tip")
        assert page.eval("document.querySelector('.askTip').textContent") == "This map server takes no questions: restart it to ask"
        assert not page.eval("document.querySelector('.askInput')")


# --------------------------------------------------------------------------- ask the mascot: what a real try showed (round 6)
def _visible(page: Browser, selector: str) -> bool:
    """Every corner of the element is on screen and not under anything else (the header, the names' column).

    Each corner is probed 3 px inside the element's own shape: a round corner (the end of a pill) is cut off the box,
    and a point 3 px inside the box's corner lies on that curve, where what is behind the element is hit instead."""

    return page.eval(f"""(() => {{ const e = document.querySelector({_js(selector)}); if (!e) return false;
        const r = e.getBoundingClientRect(), s = getComputedStyle(e);
        // on the corner's diagonal, 3 px further in along both sides than where its curve crosses it (a square corner: 3 px)
        const at = (radius) => 3 + Math.min(parseFloat(s[radius]) || 0, r.width / 2, r.height / 2) * (1 - Math.SQRT1_2);
        const a = at('borderTopLeftRadius'), b = at('borderTopRightRadius'), c = at('borderBottomLeftRadius'), d = at('borderBottomRightRadius');
        return [[r.left + a, r.top + a], [r.right - b, r.top + b], [r.left + c, r.bottom - c], [r.right - d, r.bottom - d]]
          .every(([x, y]) => {{ const hit = document.elementFromPoint(x, y); return !!hit && (hit === e || e.contains(hit)); }}); }})()""")


def test_the_input_line_and_the_answer_are_wholly_on_screen_wherever_the_mascot_stands(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, asker=_asks(project, _ask_runner([]))) as url, opened(browser, url, width=1100, height=640) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && {ASK}.enabled === true && !!document.querySelector('.mascotHit')", message="a map that takes questions")
        # the highest step on the lines, the view at the top: no room above the mascot for the input line
        top = page.eval(f"""(() => {{ const m = {THE_MASCOT}, g = window.__belloMap.graph;
            const n = g.geo.nodes.filter((x) => m.net.byId.has(x.id)).sort((a, b) => a.y - b.y)[0];
            g.scroll.scrollTop = 0; m.halt(); m.settle(n.id, true); return n.id; }})()""")
        page.wait_for(f"{THE_MASCOT}.home === {_js(top)} && {THE_MASCOT}.mode === 'sit'", message="the mascot on the highest step")
        page.click(".mascotHit")
        page.wait_for("!!document.querySelector('.askInput')", message="the input line")
        assert page.eval("document.querySelector('.askInput').classList.contains('below')"), "it opens below the mascot"
        assert _visible(page, ".askInput .askField") and _visible(page, ".askInput .askHint"), "the field M types in is on screen"
        page.type("What did the helpers do?")
        page.key("Enter")
        # (clicked where it stands: on its way it goes on between the frame that finds it and the one the click comes in,
        # the farther the more slowly the machine draws)
        page.wait_for(f"{THE_MASCOT}.asking === 'ready' && {THE_MASCOT}.mode === 'sit'", timeout=30, message="the answer, by its step")
        page.click(".mascotHit")
        page.wait_for("!!document.querySelector('.askPanel')", message="the panel")
        assert _visible(page, ".askPanel h4") and _visible(page, ".askPanel .askField"), "the answer panel is on screen, top to bottom"


def test_an_opened_answer_is_read_its_aura_goes_however_it_closes_and_the_input_line_offers_it_again(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, asker=_asks(project, _ask_runner([]))) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && {ASK}.enabled === true && !!document.querySelector('.mascotHit')", message="a map that takes questions")
        page.eval(f"{ASK}.submit('What did the helpers do?'); 0")
        page.wait_for(f"{THE_MASCOT}.asking === 'ready' && {THE_MASCOT}.aura.getAttribute('display') !== 'none'", timeout=30, message="the aura")
        page.click(".mascotHit")
        page.wait_for("!!document.querySelector('.askPanel')", message="the panel")
        assert page.eval(f"{THE_MASCOT}.aura.getAttribute('display') === 'none' && {THE_MASCOT}.badge.getAttribute('display') === 'none'"), \
            "opened: read, no aura and no mark"
        page.key("Escape")
        page.wait_for(f"!document.querySelector('.askPanel') && {THE_MASCOT}.asking === '' && !{ASK}.ready", message="closed with Esc")
        assert page.eval(f"{THE_MASCOT}.aura.getAttribute('display') === 'none'")
        page.wait_for(f"!!{THE_MASCOT}.timer || {THE_MASCOT}.mode === 'walk'", message="it roams again")
        page.click(".mascotHit")
        page.wait_for("!!document.querySelector('.askInput .askLast')", message="the input line offers the last answer")
        assert page.eval("document.querySelector('.askLast').textContent") == "Last answer: What did the helpers do?"
        page.click(".askLast")
        page.wait_for("!!document.querySelector('.askPanel') && !document.querySelector('.askInput')", message="the last answer again")
        assert page.eval("document.querySelector('.askPanel h4').textContent") == "What did the helpers do?"
        assert page.eval(f"{THE_MASCOT}.aura.getAttribute('display') === 'none'")
        page.click(".askPanel .askClose")
        page.wait_for(f"!document.querySelector('.askPanel') && {THE_MASCOT}.asking === ''", message="closed")


def test_steps_an_answer_names_inside_a_group_are_pointed_to_by_the_group(browser: Browser, tmp_path: Path) -> None:
    # five checks, four at once and one that waited: one "…" group on the coder's row, its own steps not drawn
    run, items = queued_run(tmp_path / "queued")
    finish_queued_run(run, items)
    run.at(12).note("item/completed", {"threadId": CODER, "turnId": run.turn, "item": {
        "type": "commandExecution", "command": "python3 tools/check.py part4", "cwd": "/w", "id": items[4],
        "exitCode": 0, "aggregatedOutput": "ok\n", "status": "completed", "durationMs": 3000}}, thread=CODER, turn=run.turn, item=items[4])
    run.at(13)
    picked: dict[str, Any] = {}

    def runner(job: dict[str, Any]) -> dict[str, Any]:
        # three of the group's steps, the run's first step (drawn as itself) and the group's own step, in this order
        rows = picked["rows"]
        return {"ok": True, "answer": "Five checks ran, four at once.", "refs": [rows[0], job["steps"][0]["id"], rows[1], picked["group"], rows[2]],
                "facts": [], "where": "", "usage": {}, "ms": 900}

    with serving(run.project, asker=_asks(run.project, runner)) as url, opened(browser, url) as page:
        page.wait_for(f"{GEO}.nodes.some((n) => n.kind === 'batch') && {ASK}.enabled === true && !!{THE_MASCOT}.net", message="the group")
        group = page.eval(f"""(() => {{ const m = {THE_MASCOT}, story = window.__belloMap.graph.story;
            const b = [...story.stepById.values()].find((s) => s.kind === 'batch' && m.net.byId.has(s.id));
            return {{id: b.id, rows: b.members.map((x) => x.row), drawn: b.members.filter((x) => m.net.byId.has(x.row)).length}}; }})()""")
        assert len(group["rows"]) >= 4 and group["drawn"] == 0, group
        picked.update(rows=group["rows"][:3], group=group["id"])
        page.eval(f"{ASK}.submit('What did the checks do?'); 0")
        page.wait_for(f"{THE_MASCOT}.asking === 'ready'", timeout=30, message="the answer")
        refs = page.eval(f"{ASK}.ready.refs")
        assert len(refs) == 5 and refs[1] not in group["rows"] + [group["id"]], refs
        page.click(".mascotHit")
        page.wait_for("!!document.querySelector('.askPanel .askRef')", message="the numbered steps")
        # each row names its very step, as the terminal does, with that step's own time; its number is its ring's: the
        # group's ring is 1 (its first step comes first) for its three steps and the group itself, the first step's is 2
        shown = page.eval("[...document.querySelectorAll('.askPanel .askRef')].map((e) => [...e.children].map((c) => c.textContent))")
        own = page.eval(f"""{_js(refs)}.map((id) => {{ const m = window.__belloMap.model, row = m.byId.get(id);
            return [window.__belloMap.term.titleOf(row), row.t0 - m.run.started]; }})""")
        assert [n for n, _title, _time in shown] == ["1", "2", "1", "1", "1"], shown
        assert [title for _n, title, _time in shown] == [title for title, _t in own], (shown, own)
        assert [shown[i][2] for i in (0, 2, 4)] == [_clock(own[i][1]) for i in (0, 2, 4)], (shown, own)
        assert page.eval("[...document.querySelectorAll('.askRingN')].map((e) => e.textContent)") == ["1", "2"]
        # a click opens that very step in the step panel, and the graph rings the group that stands for it
        for index, opened_id in ((2, refs[2]), (3, group["id"])):
            page.eval(MARK_PANEL)
            page.click(f".askPanel .askRef:nth-child({index + 1})")
            page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && window.__belloMap.state.sel.id === {_js(opened_id)} && {SELECTED} === {_js(group['id'])}"
                          f" && {PANEL_TITLE}.trim() !== ''", message="the step opens with its title")
    # a step inside an activity mark ("N actions"): the row names it, and a click opens it, not the mark's list
    project, sample = _project("legacy-codex", tmp_path / "codex")
    marked: dict[str, Any] = {}

    def answers(job: dict[str, Any]) -> dict[str, Any]:
        recent = {step["id"] for agent in job["recent"] for step in agent["steps"]}
        return {"ok": True, "answer": "It read the files.", "refs": [next(row for row in marked["rows"] if row in recent)], "facts": [], "where": "",
                "usage": {}, "ms": 900}

    with serving(project, sample=sample, asker=_asks(project, answers)) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && {ASK}.enabled === true && !!document.querySelector('.mascotHit')", message="a map that takes questions")
        mark = page.eval("""(() => { const s = window.__belloMap.story().steps.filter((x) => x.kind === 'activity').pop();
            return {id: s.id, rows: s.list.map((x) => x.row), count: s.count}; })()""")
        marked["rows"] = mark["rows"]
        page.eval(f"{ASK}.submit('What did it read?'); 0")
        page.wait_for(f"{THE_MASCOT}.asking === 'ready'", timeout=30, message="the answer")
        row = page.eval(f"{ASK}.ready.refs[0]")
        page.eval(f"{ASK}.showAnswer({ASK}.ready); 0")
        page.wait_for("!!document.querySelector('.askPanel .askRef')", message="the numbered step")
        assert page.eval("document.querySelector('.askPanel .askRefT').textContent") == page.eval(f"window.__belloMap.term.titleOf(window.__belloMap.model.byId.get({_js(row)}))")
        page.eval(MARK_PANEL)
        page.click(".askPanel .askRef")
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && window.__belloMap.state.sel.id === {_js(row)} && {SELECTED} === {_js(mark['id'])}"
                      f" && !['', {_js(str(mark['count']) + ' actions')}].includes({PANEL_TITLE}.trim())", message="the action opens, its mark ringed on the graph")


def test_the_mascot_goes_to_the_drawn_step_that_stands_for_the_step_a_question_is_about(
        browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import supervisor.ui.ask as ask_module

    # the step a question is about is a check inside a "…" group (its own step not drawn): the mascot goes to the group,
    # when the answer says so, when the map's first guess says so, and on a page reloaded while the answer is prepared
    run, items = queued_run(tmp_path / "queued")
    finish_queued_run(run, items)
    run.at(13)
    picked: dict[str, Any] = {"first": ""}
    gate = threading.Event()
    monkeypatch.setattr(ask_module, "where", lambda engine, question: picked["first"])

    def runner(job: dict[str, Any]) -> dict[str, Any]:
        if picked["first"]:
            gate.wait(20 * SLOWER)
        return {"ok": True, "answer": "Four checks ran at once.", "refs": [], "facts": [], "where": picked["rows"][1], "usage": {}, "ms": 900}

    with serving(run.project, asker=_asks(run.project, runner)) as url, opened(browser, url) as page:
        page.wait_for(f"{GEO}.nodes.some((n) => n.kind === 'batch') && {ASK}.enabled === true && !!{THE_MASCOT}.net && {AT_REST}", message="the group")
        group = page.eval(f"""(() => {{ const m = {THE_MASCOT}, b = [...window.__belloMap.graph.story.stepById.values()].find((s) => s.kind === 'batch' && m.net.byId.has(s.id));
            return {{id: b.id, rows: b.members.map((x) => x.row)}}; }})()""")
        picked["rows"] = group["rows"]
        assert page.eval(f"{THE_MASCOT}.home") != group["id"]
        page.eval(f"{ASK}.submit('What did the checks do?'); 0")
        page.wait_for(f"{THE_MASCOT}.asking === 'ready' && {THE_MASCOT}.home === {_js(group['id'])} && {THE_MASCOT}.mode === 'sit'", timeout=30,
                      message="the answer's step: the mascot at its group")
        page.eval(f"{ASK}.finish(); {THE_MASCOT}.halt(); {THE_MASCOT}.settle(window.__belloMap.model.rootId(), true); 0")
        picked["first"] = group["rows"][2]
        page.eval(f"{ASK}.submit('What did the checks do?'); 0")
        page.wait_for(f"{THE_MASCOT}.asking === 'reading' && {THE_MASCOT}.home === {_js(group['id'])} && {THE_MASCOT}.mode === 'sit'", timeout=30,
                      message="the first guess: the mascot at its group")
        _reload(page)
        page.wait_for(f"{ASK}.pending && {THE_MASCOT}.asking === 'reading' && {THE_MASCOT}.home === {_js(group['id'])} && {THE_MASCOT}.mode === 'sit'",
                      timeout=30, message="reloaded while the answer is prepared: the mascot at the group")
        gate.set()
        page.wait_for(f"{THE_MASCOT}.asking === 'ready' && {THE_MASCOT}.home === {_js(group['id'])}", timeout=30, message="the answer")


def _wait_through_errors(page: Browser, expression: str, *, timeout: float, message: str) -> None:
    """wait_for, while the page's requests to a server that is gone fail on purpose (they are what the test makes happen)."""

    limit = page.limit(timeout)
    while True:
        page.errors.clear()
        try:
            if page.eval(expression):
                page.errors.clear()
                return
        except RuntimeError:
            pass
        if limit.over():
            raise AssertionError(f"timed out waiting for {message}")
        time.sleep(0.1)


def _stop_server(server: MapServer) -> None:
    """Stop a map server a test started itself, waking each listener's 0.25 s poll at once."""

    done = threading.Event()

    def nudge() -> None:
        while not done.wait(0.01):
            for address in server.addresses:
                host, _, port = address.rpartition(":")
                with contextlib.suppress(OSError):
                    socket.create_connection((host, int(port)), timeout=0.2).close()

    threading.Thread(target=nudge, daemon=True).start()
    try:
        server.stop()
    finally:
        done.set()


def test_a_page_whose_server_is_gone_or_restarted_says_so_plainly(browser: Browser, tmp_path: Path) -> None:
    from supervisor.ui.ask import Asker

    project, sample = _project("activity-story", tmp_path)
    files = RunFiles.for_project(project)
    engine = Engine(files, replay=ReplayReader(files, speed=0), poll_seconds=0.05, sample_layout=sample)
    engine.start()
    stop = _stop_server
    first = MapServer(engine, port=0, asker=Asker(engine, runner=_ask_runner([])))
    first.start()
    second = None
    try:
        with opened(browser, first.url) as page:
            page.wait_for(f"{ENDED} && {AT_REST} && {ASK}.enabled === true", message="the map")
            stop(first)
            _wait_through_errors(page, f"{STATUS} === 'Connection lost' && /connection to the map server is lost/.test((document.getElementById('connBar') || {{}}).textContent || '')",
                                 timeout=20, message="the page says the connection is lost")
            page.click(".mascotHit")
            _wait_through_errors(page, "(document.querySelector('.askTip') || {}).textContent === 'Not connected to the map server'", timeout=5,
                                 message="the mascot says so")
            assert not page.eval("document.querySelector('.askInput')")
            # the server comes back restarted: the page's session is gone, so its link is no longer valid
            deadline = time.monotonic() + 30
            while second is None:
                try:
                    second = MapServer(engine, port=first.port, asker=Asker(engine, runner=_ask_runner([])))
                    second.start()
                except OSError:
                    second = None
                    if time.monotonic() > deadline:
                        pytest.skip("the port stayed busy after the first server stopped")
                    time.sleep(0.5)
            _wait_through_errors(page, f"{STATUS} === 'Link no longer valid' && /link is no longer valid/.test((document.getElementById('connBar') || {{}}).textContent || '')",
                                 timeout=30, message="the page says its link is no longer valid")
            page.eval("document.querySelectorAll('.askTip').forEach((e) => e.remove()); 0")
            page.click(".mascotHit")
            _wait_through_errors(page, "/link is no longer valid/.test((document.querySelector('.askTip') || {}).textContent || '')", timeout=5,
                                 message="the mascot says so")
            page.errors.clear()  # the refused requests of a dead or restarted server are what this test makes happen
    finally:
        if second is not None:
            stop(second)
        engine.stop()


def test_the_mascots_button_says_to_a_screen_reader_what_its_tip_says_in_each_state(browser: Browser, tmp_path: Path) -> None:
    from supervisor.ui.ask import Asker

    project, sample = _project("activity-story", tmp_path)
    gate = threading.Event()
    with serving(project, sample=sample, asker=_asks(project, _ask_runner([], gate))) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && {ASK}.enabled === true && !!document.querySelector('.mascotHit')", message="a map that takes questions")
        assert page.eval(MASCOT_SAYS) == "Ask Bello about this run"
        page.eval(f"{ASK}.submit('What did the helpers do?'); 0")
        page.wait_for(f"{MASCOT_SAYS} === 'Bello is looking into your question'", message="a question being looked into")
        gate.set()
        page.wait_for(f"{MASCOT_SAYS} === 'Bello has an answer: click to read it'", timeout=30, message="an answer ready")
        page.click(".mascotHit")
        page.wait_for(f"!!document.querySelector('.askPanel') && {MASCOT_SAYS} === 'Ask Bello about this run'", message="the answer read")
        page.key("Escape")
    # its map server is gone
    _wait_through_errors(browser, f"{MASCOT_SAYS} === 'Not connected to the map server'", timeout=20, message="not connected")
    browser.eval(f"{ASK}.tip(true); 0")
    assert browser.eval("document.querySelector('.askTip').textContent") == "Not connected to the map server", "the same words as its tip"
    # a map server that no longer knows the page's session and ends its stream, as one restarted under the page does
    files = RunFiles.for_project(project)
    engine = Engine(files, replay=ReplayReader(files, speed=0), poll_seconds=0.05, sample_layout=sample)
    engine.start()
    server = MapServer(engine, port=0, asker=Asker(engine, runner=_ask_runner([])))
    server.start()
    try:
        with opened(browser, server.url) as page:
            page.wait_for(f"{ENDED} && {AT_REST} && {ASK}.enabled === true && !!document.querySelector('.mascotHit')", message="a map that takes questions")
            server.access._sessions.clear()
            for listener in server._servers:
                listener.closing.set()
            _wait_through_errors(page, f"{MASCOT_SAYS} === 'This page’s link is no longer valid: open the new one'", timeout=30, message="the link no longer valid")
            page.eval(f"{ASK}.tip(true); 0")
            assert page.eval("document.querySelector('.askTip').textContent") == page.eval(MASCOT_SAYS), "the same words as its tip"
            page.errors.clear()  # the refused requests are what this test makes happen
    finally:
        _stop_server(server)
        engine.stop()


def test_words_above_a_top_row_step_never_reach_the_time_ruler_when_the_mascot_sits_there(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && !!window.__belloMap.mascot()", message="the run")
        step = page.eval(f"""(() => {{ const m = {THE_MASCOT}, g = window.__belloMap.graph;
            const tops = g.geo.captions.filter((c) => c.side === 'above' && m.net.byId.has(c.id))
              .map((c) => ({{c, n: g.geo.nodes.find((x) => x.id === c.id)}})).sort((a, b) => a.n.y - b.n.y);
            if (!tops.length) return null;
            m.halt(); m.settle(tops[0].n.id, true); return tops[0].n.id; }})()""")
        assert step, "a caption above a step on the lines"
        page.wait_for(f"{AT_REST} && window.__belloMap.graph.liftKey && window.__belloMap.graph.liftKey.startsWith({_js(step + ':')})", message="the words make room")
        got = page.eval(f"""(() => {{ const g = window.__belloMap.graph, c = g.geo.captions.find((x) => x.id === {_js(step)}),
            n = g.geo.nodes.find((x) => x.id === {_js(step)}); return {{y0: c.y0, y1: c.y1, ny: n.y, nr: n.r, ruler: g.geo.ruler.length ? g.geo.ruler[0].y : 0}}; }})()""")
        assert got["y0"] >= got["ruler"] + 8, got
        # above their step, as on every other row (never under it, where its own connector often is)
        assert got["y1"] <= got["ny"] - got["nr"], got


# --------------------------------------------------------------------------- the mascot on a top-row step: its words above it
# The two recorded runs of the review rounds, beside the runs of the layout test, when they are there.
RECORDED = RUNS_ROOT.parent / "recordings"


def _recorded_runs(tmp_path: Path) -> list[tuple[str, Path, bool]]:
    runs = []
    for name, folder in (("live-1124toml", RECORDED / "live-1124toml"), ("live-1124s", RECORDED / "live-1124s-r3" / "live-1124s")):
        if (folder / ".supervisor").is_dir():
            project = tmp_path / name
            shutil.copytree(folder, project, symlinks=True)
            (project / ".supervisor" / "ask.jsonl").unlink(missing_ok=True)
            runs.append((name, project, False))
    return runs


# The steps of the top row with words above them that the mascot can sit on.
TOP_ROW_WORDS = f"""(() => {{ const g = window.__belloMap.graph, m = {THE_MASCOT};
    return g.geo.captions.filter((c) => c.side === 'above' && m.net.byId.has(c.id) && g.geo.nodes.find((n) => n.id === c.id).row === 0).map((c) => c.id); }})()"""
# A step for the mascot to sit on that lifts no words.
NO_WORDS_ABOVE = f"""(() => {{ const g = window.__belloMap.graph, m = {THE_MASCOT};
    const n = g.geo.nodes.find((x) => m.net.byId.has(x.id) && !g.geo.captions.some((c) => c.id === x.id && c.side === 'above'));
    return n ? n.id : null; }})()"""
# The room the layout keeps for the top row's lifted words: from the ruler to the top of the room its words have (as many
# lines as words may have at this size, and their time), risen by the mascot's height, 3 px and the step's ring.
LIFT_ROOM = """(() => { const g = window.__belloMap.graph.geo, m = window.__belloMap.mascot();
    const rings = g.captions.filter((c) => c.side === 'above' && g.nodes.find((n) => n.id === c.id).row === 0).map((c) => g.nodes.find((n) => n.id === c.id).r);
    const words = g.lines * 14.5 * g.k + 12.5 * g.k;
    return {head: g.head, room: rings.length ? g.rows[0].y - Math.max(...rings) - m.heightAt(g.k) - 3 - words - g.ruler[0].y : null}; })()"""
# The words of the step the mascot sits on, as the page draws them: how far above their step and below the ruler they
# stand, whether they reach into the names' column, which of the page's other words and times, snow caps and agents'
# lines they lie over; and which words the mascot itself stands over, its step's own included.
LIFTED = """((id) => { const m = window.__belloMap.mascot(), geo = window.__belloMap.graph.geo, svg = document.getElementById('gSvg'), at = svg.getBoundingClientRect();
    const box = (e) => { const r = e.getBoundingClientRect(); return [r.left - at.left, r.top - at.top, r.right - at.left, r.bottom - at.top]; };
    const over = (a, b) => a[0] < b[2] - 0.5 && b[0] < a[2] - 0.5 && a[1] < b[3] - 0.5 && b[1] < a[3] - 0.5;
    const c = geo.captions.find((x) => x.id === id), n = geo.nodes.find((x) => x.id === id), cb = [c.x0, c.y0, c.x1, c.y1];
    const own = svg.querySelector('.dCap[data-step="' + id + '"]');
    const words = [...svg.querySelectorAll('text')].map((t) => ({t: t.textContent, b: box(t), own: own.contains(t)})).filter((w) => w.b[2] - w.b[0] > 0.5);
    const u = m.unit(), mb = [m.x - 6.5 * u, m.y - m.height(), m.x + 6.5 * u, m.y];
    return {above: n.y - n.r - c.y1, ruler: c.y0 - geo.ruler[0].y, left: c.x0, k: geo.k,
      words: words.filter((w) => !w.own && over(cb, w.b)).map((w) => w.t), caps: [...svg.querySelectorAll('.holidayCap')].filter((e) => over(cb, box(e))).length,
      lines: geo.lineSegs.filter((l) => over(cb, [l.x1, l.y - 1, l.x2, l.y + 1])).map((l) => l.agent), mascot: words.filter((w) => over(mb, w.b)).map((w) => w.t)}; })"""


def _seat(page: Browser, step: str) -> None:
    page.eval(f"(() => {{ const m = {THE_MASCOT}; m.halt(); m.settle({_js(step)}, true); }})(); 0")
    page.wait_for(f"window.__belloMap.graph.liftKey && window.__belloMap.graph.liftKey.startsWith({_js(step + ':')}) && {AT_REST}", message=f"the mascot on {step}")


def _lifted_words_clear(page: Browser, name: str, step: str) -> dict:
    got = page.eval(f"({LIFTED})({_js(step)})")
    # (1e-6: the room is laid out to the ruler's 8 px exactly, and the sums come out a hair either side)
    assert got["above"] >= 0 and got["ruler"] >= 8 - 1e-6 and got["left"] >= 0, (name, step, got)
    assert got["words"] == [] and got["caps"] == 0 and got["lines"] == [] and got["mascot"] == [], (name, step, got)
    return got


def _but_the_words_of(geo: dict, step: str) -> dict:
    return {**geo, "captions": [c for c in geo["captions"] if c["id"] != step]}


@pytest.mark.parametrize("hat", [True, False], ids=["with its hat", "without its hat"])
def test_the_mascot_on_a_top_row_step_lifts_its_words_into_room_kept_under_the_ruler_where_they_lie_over_nothing(
        browser: Browser, tmp_path: Path, hat: bool) -> None:
    """Every run of the layout test, and the recorded runs, at 1440x900 with the New Year mood in its season: the mascot
    sits on each step of the top row that has words above it. The words stay above their step, 8 px clear of the time
    ruler, and lie over nothing; the mascot stands over no words; nothing else moves; the room kept for them is as much
    as the top row's words may need, and none where no words stand above the top row."""

    checked, scales = [], set()
    with _dated(browser, 12, 20) if hat else _dated(browser, 7, 1):
        for name, project, sample in _recorded_runs(tmp_path) + _layout_runs(tmp_path / "layout"):
            # (in the mood the header is taller: the window is as much taller, so the graph has the same room as without it)
            with serving(project, sample=sample) as url, opened(browser, url, height=900 + (MOOD_HEADER if hat else 0), holiday=True) as page:
                page.wait_for(f"(window.__belloMap.model.rows.length > 0 && {ENDED} || !!window.__belloMap.model.run.status) && !!{THE_MASCOT}.net && {AT_REST}",
                              timeout=30, message=f"{name} loaded")
                assert page.eval(f"{THE_MASCOT}.hat") is hat
                page.eval("window.__belloMap.motion.off = true; 0")
                room = page.eval(LIFT_ROOM)
                if room["room"] is None:
                    assert room["head"] == 0, (name, "no words above the top row: no room for them")
                elif room["head"] > 0:
                    assert 8 - 1e-6 <= room["room"] <= 8.02, (name, "as much room as the words need, and no more", room)
                else:
                    assert room["room"] >= 8 - 1e-6, (name, room)
                _seat(page, page.eval(NO_WORDS_ABOVE))
                away = page.eval(GEO)
                for step in page.eval(TOP_ROW_WORDS):
                    _seat(page, step)
                    geo = page.eval(GEO)
                    assert _layout_problems(geo) == [], (name, step, _layout_problems(geo)[:6])
                    assert _but_the_words_of(geo, step) == _but_the_words_of(away, step), (name, step, "only the words of its step move")
                    scales.add(round(_lifted_words_clear(page, name, step)["k"], 2))
                checked.append(name)
    assert {"activity-story", "fanout", "legacy-codex", "legacy-goal", "legacy-pi"} <= set(checked)
    assert min(scales) == 1 and max(scales) == 1.35, scales


def test_words_the_mascot_lifts_beside_now_stay_clear_of_its_time(browser: Browser, tmp_path: Path) -> None:
    """A replay paused just after the runtime stepped in (the top row's step, the newest of Bello's): the mascot sits
    there, beside now, and the words it lifts stand clear of now's time under the ruler. The same on the recorded runs
    while their review runs, when they are there."""

    project, sample = _project("activity-story", tmp_path)
    scenes = [("activity-story", project, sample, 1063, 700)]
    scenes += [(name, folder, False, {"live-1124toml": 1520, "live-1124s": 1130}[name], 900) for name, folder, _ in _recorded_runs(tmp_path)]
    with _dated(browser, 12, 20):
        for name, folder, is_sample, until, height in scenes:
            with serving(folder, sample=is_sample, until=until) as url, opened(browser, url, height=height) as page:
                page.wait_for(f"!!{GEO}.now && !!{THE_MASCOT}.net && {AT_REST}", timeout=30, message=f"{name} paused at {until} s")
                page.eval("window.__belloMap.motion.off = true; 0")
                steps = page.eval(TOP_ROW_WORDS)
                assert steps, (name, "words above the top row")
                for step in steps:
                    _seat(page, step)
                    _lifted_words_clear(page, name, step)


def test_the_room_for_lifted_words_goes_with_the_mascot_and_the_words_on_the_graph_and_leaves_the_ruler_where_it_is(
        browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with _dated(browser, 12, 20), serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && !!{THE_MASCOT}.net && {AT_REST}", message="the run")
        laid = "(() => { const g = window.__belloMap.graph.geo; return {head: g.head, ruler: g.ruler[0].y, row: g.rows[0].y, k: g.k}; })()"
        on = page.eval(laid)
        assert on["head"] > 0, on
        # the mascot switched off: no room for words it would lift, and the ruler where it was
        page.eval("window.__belloMap.settings.set('mascot', false); 0")
        page.wait_for(f"window.__belloMap.graph.geo.head === 0 && {AT_REST}", message="no mascot")
        off = page.eval(laid)
        assert off["ruler"] == on["ruler"] and off["row"] < on["row"], (on, off)
        # the words on hover: none either
        page.eval("window.__belloMap.settings.set('mascot', true); window.__belloMap.settings.set('captions', 'hover'); 0")
        page.wait_for(f"window.__belloMap.graph.geo.hover && window.__belloMap.graph.geo.head === 0 && {AT_REST}", message="on hover")
        page.eval("window.__belloMap.settings.set('captions', 'story'); 0")
        page.wait_for(f"!window.__belloMap.graph.geo.hover && window.__belloMap.graph.geo.head > 0 && {AT_REST}", message="the story again")
        assert page.eval(laid) == on


# The words of the step the mascot sits on: how far over its head (at its size now) they stand, and the graph's size.
OVER_THE_HEAD = f"""((id) => {{ const g = window.__belloMap.graph, m = {THE_MASCOT};
    const c = g.geo.captions.find((x) => x.id === id && x.side === 'above'), n = g.geo.nodes.find((x) => x.id === id);
    return {{k: g.geo.k, gap: n.y - n.r - m.height() - c.y1}}; }})"""


# (at 1440x900 the graph goes from 1.05x to 1x without the hat; with it, it is 1x already there, and goes from 1.15x
# to 1x in a window 960 px high)
@pytest.mark.parametrize("hat,height", [(False, 900), (True, 960)], ids=["without its hat", "with its hat"])
def test_the_words_over_the_mascot_follow_its_size_when_the_graph_takes_another_size(browser: Browser, tmp_path: Path, hat: bool,
                                                                                     height: int) -> None:
    """The words of the step the mascot sits on rise to 3 px over its head. When the graph takes another size (the
    terminal opens whole, and closes again), the mascot takes that size and its words stand 3 px over it again, as on a
    page drawn at that size at once. Without its hat, one step of the graph's size changes its height by less than a
    pixel (17.55 px at 1x, 18.43 px at 1.05x)."""

    project, sample = _project("activity-story", tmp_path)
    with _dated(browser, 12, 20) if hat else _dated(browser, 7, 1), serving(project, sample=sample) as url, \
            opened(browser, url, height=height) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && !!{THE_MASCOT}.net", message="the finished run")
        step = page.eval(f"""(() => {{ const g = window.__belloMap.graph, m = {THE_MASCOT};
            return g.geo.captions.find((c) => c.side === 'above' && m.net.byId.has(c.id)).id; }})()""")
        _seat(page, step)
        seen = []
        for state in ("normal", "expanded", "normal"):
            if seen:
                page.click("#termSize")
            page.wait_for(f"document.getElementById('term').dataset.state === {_js(state)} && {AT_REST}", message=f"the terminal {state}")
            got = page.eval(f"({OVER_THE_HEAD})({_js(step)})")
            assert abs(got["gap"] - 3) < 1e-6, (state, got)
            seen.append(got["k"])
        assert seen[1] < seen[0] == seen[2], seen


# --------------------------------------------------------------------------- ask the mascot: the docked answer and what it is about
# What a docked answer could hide (the mascot's button, each ring and its number): what lies over it, by box (the answer,
# and the step panel when it is open) and by what the page shows at its middle (the rings let the pointer through: there
# it must be no panel), and what is not wholly in the graph's view (beside the names' column). With the right edge of the
# rightmost of them, or of their steps' words, beside the answer: how far the view went.
CLEAR = """(() => { const p = document.querySelector('.askPanel'), sp = document.getElementById('panel'), m = window.__belloMap.mascot();
    const box = (e) => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
    const view = box(document.getElementById('gScroll')), heads = box(document.getElementById('gHeads')), pb = box(p);
    const panels = [pb].concat(sp.hidden ? [] : [box(sp)]);
    const over = (b) => panels.some((q) => b[2] > q[0] && b[0] < q[2] && b[3] > q[1] && b[1] < q[3]);
    const shown = (b) => { const e = document.elementFromPoint((b[0] + b[2]) / 2, (b[1] + b[3]) / 2); return !!e && !e.closest('.askPanel, #panel'); };
    const things = [document.querySelector('.mascotHit'), ...document.querySelectorAll('.askRing, .askRingN')].map((e) => ({what: e.className, b: box(e)}));
    const ids = (m.ask.open.refs || []).concat([m.home]);
    const words = [...document.querySelectorAll('#gSvg .dCap')].filter((e) => ids.includes(e.dataset.step)).map(box);
    const beside = things.map((t) => t.b).concat(words).filter((b) => b[3] > pb[1] - 16 && b[1] < pb[3] + 16);
    return {docked: p.classList.contains('docked'), panel: pb, rings: things.length - 1, rightmost: Math.max(...beside.map((b) => b[2])),
      hidden: things.filter((t) => over(t.b) || !shown(t.b)).map((t) => t.what),
      out: things.filter((t) => t.b[0] < heads[2] || t.b[2] > view[2] || t.b[1] < view[1] || t.b[3] > view[3]).map((t) => t.what)}; })()"""
# Where the view is, and how wide what it scrolls over.
SCROLLED = "(() => { const b = document.getElementById('gScroll'); return [b.scrollLeft, b.scrollWidth]; })()"


def _the_end_answers(job: dict[str, Any]) -> dict[str, Any]:
    ids = [step["id"] for step in job["steps"]]
    return {"ok": True, "answer": "It ended accepted by the second review.", "refs": ids[-3:], "where": ids[-1], "facts": [], "usage": {}, "ms": 900}


def _clear_of_the_answer(page: Browser, what: str) -> dict:
    page.wait_for(NEXT_FRAMES)  # (a new size reaches the graph a frame later)
    page.wait_for(AT_REST, message=f"at rest: {what}")
    got = page.eval(CLEAR)
    assert got["docked"] and got["rings"] == 6, (what, got)
    assert got["hidden"] == [] and got["out"] == [], (what, got)
    return got


@pytest.mark.parametrize("width,height", [(1440, 900), (1100, 700)])
def test_a_docked_answer_moves_the_run_left_of_it_hiding_none_of_what_it_is_about_and_the_view_returns(
        browser: Browser, tmp_path: Path, width: int, height: int) -> None:
    # a finished run whose end stands at the right edge: the mascot sits there with no room at its right
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, asker=_asks(project, _the_end_answers)) as url, opened(browser, url, width=width, height=height) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && {ASK}.enabled === true && !!document.querySelector('.mascotHit')", message="a map that takes questions")
        page.eval(f"{ASK}.submit('How did it end?'); 0")
        page.wait_for(f"{THE_MASCOT}.asking === 'ready' && {THE_MASCOT}.mode === 'sit' && {AT_REST}", timeout=30, message="the answer is ready")
        before = page.eval(SCROLLED)
        page.click(".mascotHit")
        page.wait_for("!!document.querySelector('.askPanel')", message="the answer")
        got = _clear_of_the_answer(page, "the answer open")
        # the run's drawing went left, and no further than its rightmost part beside the answer needs
        assert page.eval(SCROLLED)[0] > before[0] + 100, (before, page.eval(SCROLLED))
        assert 0 < got["panel"][0] - got["rightmost"] <= 30, got
        # a numbered step opens beside it: the graph gets narrower (or the step panel lies over it), nothing goes under
        page.click(".askRef")
        page.wait_for(PANEL_OPEN, message="the step panel")
        _clear_of_the_answer(page, "with the step panel open")
        page.click("#panel .closeBtn")
        page.wait_for(f"!({PANEL_OPEN})", message="the step panel closed")
        _clear_of_the_answer(page, "with the step panel closed again")
        # the answer closes: the view is back where it was, with nothing more to scroll over
        page.click(".askPanel .askClose")
        page.wait_for(f"!document.querySelector('.askPanel') && {AT_REST}", message="the answer closed")
        assert page.eval(SCROLLED) == before
        # the same with the step panel open all the while (on the narrower window it lies over the mascot at the right edge,
        # so the answer opens again by script, as "Last answer" opens it)
        page.eval("window.__belloMap.select('node', window.__belloMap.model.rootId(), {from: 'graph'}); 0")
        page.wait_for(f"{PANEL_OPEN} && {AT_REST}", message="the task open in the step panel")
        before = page.eval(SCROLLED)
        page.eval(f"{ASK}.showAnswer({ASK}.last); 0")
        page.wait_for("!!document.querySelector('.askPanel')", message="the answer again")
        _clear_of_the_answer(page, "opened beside the step panel")
        # (there, the step panel lies over the answer and its close button: closed as that button closes it)
        page.eval(f"{ASK}.finish(); 0")
        page.wait_for(f"!document.querySelector('.askPanel') && {AT_REST}", message="the answer closed")
        assert page.eval(SCROLLED) == before


# At each frame: how far left of the docked answer now stands (its line and its time), what of the mascot and the rings
# lies under the answer, and how far each ring is from its step as drawn just then.
FOLLOWED = """(() => { const p = document.querySelector('.askPanel'), m = window.__belloMap.mascot();
    const box = (e) => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
    const pb = box(p), now = [...document.querySelectorAll('#gSvg .dNow, #gSvg .dNowClock')].map((e) => box(e)[2]);
    const things = [document.querySelector('.mascotHit'), ...document.querySelectorAll('.askRing, .askRingN')].map(box);
    const off = [...document.querySelectorAll('.askRing')].map((e, i) => { const b = box(e), n = box(document.querySelector('#gSvg [data-step="' + m.ask.open.refs[i] + '"] circle'));
      return Math.hypot((b[0] + b[2] - n[0] - n[2]) / 2, (b[1] + b[3] - n[1] - n[3]) / 2); });
    return {t: time, room: pb[0] - Math.max(...now), under: things.filter((b) => b[2] > pb[0] && b[0] < pb[2] && b[3] > pb[1] && b[1] < pb[3]).length,
      off: Math.max(...off), home: m.home, steps: window.__belloMap.graph.geo.nodes.length}; })()"""


def test_a_docked_answer_keeps_now_left_of_it_while_a_replay_plays_on_with_follow(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, until=200, speed=10, asker=_asks(project, _the_end_answers)) as url, \
            opened(browser, url, width=1100, height=700) as page:
        _paused(page)
        page.eval(f"{ASK}.submit('What is the coder doing now?'); 0")
        page.wait_for(f"{THE_MASCOT}.asking === 'ready' && {THE_MASCOT}.mode === 'sit' && {AT_REST}", timeout=30, message="the answer is ready")
        page.eval("document.querySelector('.mascotHit').click(); 0")  # (a click by script: the driver's would scroll the mascot into view)
        page.wait_for(f"!!document.querySelector('.askPanel.docked') && {AT_REST} && {FOLLOW}", message="the answer docked, Follow on")
        _record(page, FOLLOWED)
        _play(page)
        page.wait_for(PAUSE.replace("MS", "4000"))
        _play(page)
        frames = _recorded(page)
        assert frames[-1]["steps"] > frames[0]["steps"], "new steps came while it played"
        assert min(frame["room"] for frame in frames) > 0, [frame["room"] for frame in frames]
        assert max(frame["under"] for frame in frames) == 0 and max(frame["off"] for frame in frames) < 1.5, frames
        assert len({frame["home"] for frame in frames}) == 1, "the mascot stays by its step"
        # the answer closes: Follow takes the view back, and there is nothing more to scroll over at the right
        page.click(".askPanel .askClose")
        page.wait_for(f"!document.querySelector('.askPanel') && {AT_REST}", message="the answer closed")
        assert page.eval(f"(() => {{ const g = window.__belloMap.graph, b = g.scroll; return b.scrollWidth <= g.headWidth() + g.geo.svgW + 1 && {FOLLOW}; }})()")


def test_a_docked_answer_keeps_clear_when_the_window_changes_size_after_fit_and_stays_where_a_person_scrolls(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, asker=_asks(project, _the_end_answers)) as url, opened(browser, url, width=1440, height=900) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && {ASK}.enabled === true && !!document.querySelector('.mascotHit')", message="a map that takes questions")
        page.eval(f"{ASK}.submit('How did it end?'); 0")
        page.wait_for(f"{THE_MASCOT}.asking === 'ready' && {THE_MASCOT}.mode === 'sit' && {AT_REST}", timeout=30, message="the answer is ready")
        page.click(".mascotHit")
        page.wait_for("!!document.querySelector('.askPanel')", message="the answer")
        _clear_of_the_answer(page, "the answer open")
        page.size(1250, 820)
        page.wait_for("window.innerWidth === 1250", message="another size")
        _clear_of_the_answer(page, "after the window changed size")
        page.click("#gFit")
        page.wait_for(f"window.__belloMap.graph.fit && {AT_REST}", message="the whole run in the width")
        _clear_of_the_answer(page, "after Fit")
        page.click("#gFit")
        page.wait_for(f"!window.__belloMap.graph.fit && {AT_REST}", message="back to the normal size")
        _clear_of_the_answer(page, "back from Fit")
        # the person drags the run back to the right: the view stays where they put it, also when the answer closes
        at, box = page.eval(SCROLLED), page.eval("(() => { const r = document.getElementById('gScroll').getBoundingClientRect(); return {x: r.left + 300, y: r.bottom - 60}; })()")
        page.drag_to(box["x"], box["y"], box["x"] + 150, box["y"])
        page.wait_for(f"!{FOLLOW} && {AT_REST}", message="the person's pan")
        put = page.eval(SCROLLED)
        assert put[0] < at[0] - 100, (at, put)
        page.click(".askPanel .askClose")
        page.wait_for(f"!document.querySelector('.askPanel') && {AT_REST}", message="the answer closed")
        assert page.eval(SCROLLED)[0] == put[0]


def test_with_motion_off_the_view_goes_at_once_where_the_docked_answer_needs_it_and_back(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, asker=_asks(project, _the_end_answers)) as url, opened(browser, url, width=1100, height=700) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && {ASK}.enabled === true && !!document.querySelector('.mascotHit')", message="a map that takes questions")
        page.eval(f"{ASK}.submit('How did it end?'); 0")
        page.wait_for(f"{THE_MASCOT}.asking === 'ready' && {THE_MASCOT}.mode === 'sit' && {AT_REST}", timeout=30, message="the answer is ready")
        page.eval("window.__belloMap.motion.off = true; 0")
        before = page.eval(SCROLLED)
        page.click(".mascotHit")
        # with the click itself: nothing on its way, the view where it goes, nothing under the answer
        assert page.eval("!window.__belloMap.graph.scrollOff.on") and page.eval(SCROLLED)[0] > before[0] + 100
        got = page.eval(CLEAR)
        assert got["docked"] and got["hidden"] == [] and got["out"] == [], got
        page.click(".askPanel .askClose")
        assert page.eval(SCROLLED) == before


def test_a_docked_answer_beside_a_run_that_fits_the_width_lays_nothing_out_again(browser: Browser, tmp_path: Path) -> None:
    # the whole run fits the width with its end at the right edge: the answer docks, and the room the drawing gets at its
    # right brings no scrollbar (it would take the graph's height, and the graph would be laid out again)
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, asker=_asks(project, _the_end_answers)) as url, opened(browser, url, width=1030, height=700) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && {ASK}.enabled === true && !!document.querySelector('.mascotHit')", message="a map that takes questions")
        page.eval(f"{ASK}.submit('How did it end?'); 0")
        page.wait_for(f"{THE_MASCOT}.asking === 'ready' && {THE_MASCOT}.mode === 'sit' && {AT_REST}", timeout=30, message="the answer is ready")
        before = page.eval(SCROLLED)
        assert before[0] == 0 and page.eval("(() => { const b = document.getElementById('gScroll'); return b.scrollWidth === b.clientWidth; })()")
        page.eval("window.__laidOut = [window.__belloMap.graph.geo, document.getElementById('gScroll').clientHeight]; 0")
        page.click(".mascotHit")
        page.wait_for("!!document.querySelector('.askPanel')", message="the answer")
        _clear_of_the_answer(page, "the answer open")
        assert page.eval(SCROLLED)[0] > 0
        same = "window.__belloMap.graph.geo === window.__laidOut[0] && document.getElementById('gScroll').clientHeight === window.__laidOut[1]"
        assert page.eval(same), "the graph as it was laid out, at its height"
        page.click(".askPanel .askClose")
        page.wait_for(f"!document.querySelector('.askPanel') && {AT_REST}", message="the answer closed")
        assert page.eval(SCROLLED) == before and page.eval(same)


# --------------------------------------------------------------------------- ask the mascot: the answer panel, Esc and the rings
# A step for the mascot to sit on at a part of the view's width (0: its left, beside the names' column; 1: its right
# edge), the nearest one there; with `right_of`, the nearest step of the same row from 60 to 300 px right of that one.
STEP_AT = """((part, rightOf) => { const g = window.__belloMap.graph, m = window.__belloMap.mascot(), box = g.scroll;
    const want = box.scrollLeft + (box.clientWidth - g.headWidth()) * part;
    const steps = g.geo.nodes.filter((n) => m.net.byId.has(n.id));
    const near = (list, x) => list.reduce((a, b) => (Math.abs(b.x - x) < Math.abs(a.x - x) ? b : a));
    const at = near(steps, want);
    if (!rightOf) return at.id;
    const by = steps.filter((n) => n.row === at.row && n.x - at.x >= 60 && n.x - at.x <= 300);
    return by.length ? [at.id, by[0].id] : null; })"""
# The answer panel where it stands: beside the mascot (which side) or docked; how far the panel and its words go sideways
# when told to (they cannot: 0), how far its words reach past what they show sideways, how tall a scrollbar across the
# panel and its words would be (none: 0), how far its words scroll up and down (and whether they do), and what the page
# shows 4 px out from the panel's side where its tail points (the tail is outside the panel's box).
PANEL_SHOWS = """(() => { const p = document.querySelector('.askPanel'), b = p.querySelector('.askBody') || p, r = p.getBoundingClientRect();
    const side = p.classList.contains('docked') ? 'docked' : p.classList.contains('left') ? 'right of the mascot' : 'left of the mascot';
    const y = r.top + (parseFloat(p.style.getPropertyValue('--tailY')) || 0), x = side === 'right of the mascot' ? r.left - 4 : r.right + 4;
    const at = side === 'docked' ? null : document.elementFromPoint(x, y);
    p.scrollLeft = 50; b.scrollLeft = 50;
    const went = [p.scrollLeft, b.scrollLeft];
    const was = b.scrollTop; b.scrollTop = 40; const scrolled = b.scrollTop; b.scrollTop = was;
    const across = (e) => { const c = getComputedStyle(e); return e.offsetHeight - e.clientHeight - parseFloat(c.borderTopWidth) - parseFloat(c.borderBottomWidth); };
    return {side, sideways: went, beyond: b.scrollWidth - b.clientWidth, across: [across(p), across(b)],
      down: b.scrollHeight - b.clientHeight, scrolled, tail: at ? (at === p ? 'the tail' : String(at.className.baseVal ?? at.className)) : null}; })()"""
LONG_ANSWER = "\n\n".join(
    [f"Part {i}: the coder ran the tests, read the findings and changed the parser where the adversary pointed at it." for i in range(30)]
    + ["It kept the reports under " + "/".join(["supervisor", "ui", "static", "a-folder-with-a-long-name"] * 4) + " for later."])


def test_the_answer_never_scrolls_sideways_wherever_it_stands_its_words_scroll_down_and_its_tail_shows(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, asker=_asks(project, _the_end_answers)) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && {ASK}.enabled === true && !!{THE_MASCOT}.net", message="a map that takes questions")
        page.eval("window.__belloMap.motion.off = true; 0")
        scenes = {"right of the mascot": (0.2, False), "left of the mascot": (0.5, True), "docked": (0.97, False)}
        for side, (part, ring_right) in scenes.items():
            picked = page.eval(f"({STEP_AT})({part}, {_js(ring_right)})")
            assert picked, (side, "a step with another to its right")
            step, refs = (picked[0], [picked[1]]) if ring_right else (picked, [])
            _seat(page, step)
            for words in ("It ended accepted by the second review.", LONG_ANSWER):
                entry = {"id": "a1", "question": "What happened?", "state": "answered", "answer": words, "refs": refs, "facts": ["2 reviews"],
                         "where": step, "asked_at": "12:00", "ms": 900}
                page.eval(f"{ASK}.showAnswer({json.dumps(entry)}); 0")
                page.wait_for(f"!!document.querySelector('.askPanel') && {AT_REST}", message=f"the answer, {side}")
                got = page.eval(PANEL_SHOWS)
                assert got["side"] == side, (side, got)
                assert got["sideways"] == [0, 0] and got["beyond"] <= 0 and got["across"] == [0, 0], (side, "nothing sideways, no scrollbar across", got)
                if words == LONG_ANSWER:
                    assert got["down"] > 100 and got["scrolled"] == 40, (side, "a long answer scrolls up and down", got)
                else:
                    assert got["down"] == 0, (side, got)
                assert got["tail"] == (None if side == "docked" else "the tail"), (side, got)
                page.eval(f"{ASK}.finish(); 0")
                page.wait_for("!document.querySelector('.askPanel')", message="closed")


def test_a_step_panel_closed_before_its_details_came_shows_nothing_of_them(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST}", message="the run")
        step = page.eval("window.__belloMap.graph.geo.nodes[1].id")
        # the step's details come late (as on a busy machine), and Esc closes the panel before they come
        page.eval("""(() => { const real = window.fetch; window.__late = 0;
            window.fetch = (path, options) => (String(path).startsWith('/api/node/')
              ? new Promise((done) => setTimeout(done, 400)).then(() => { window.__late += 1; return real(path, options); }) : real(path, options)); })(); 0""")
        page.click(_step_sel(step))
        page.wait_for(PANEL_OPEN, message="the step")
        page.key("Escape")
        page.wait_for(f"!{PANEL_OPEN}", message="closed")
        page.wait_for("window.__late >= 1", message="its details came")
        page.wait_for(PAUSE.replace("MS", "400"))
        assert page.eval("document.getElementById('panel').children.length") == 0, "nothing of them in the closed panel"
        page.wait_for(AT_REST, message="nothing on its way")


ANSWER_OPEN = "!!document.querySelector('.askPanel')"
INPUT_OPEN = "!!document.querySelector('.askInput')"
LEGEND_OPEN = "!document.getElementById('legend').hidden"


def _esc(page: Browser, closed: str, still: str, message: str) -> None:
    page.key("Escape")
    page.wait_for(f"!({closed}) && {AT_REST}", message=message)
    page.wait_for(NEXT_FRAMES)
    assert page.eval(still), f"{message}: and only that"


def test_esc_closes_the_step_panel_and_the_answer_one_at_a_time_the_one_opened_last_first(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, asker=_asks(project, _the_end_answers)) as url, opened(browser, url) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && {ASK}.enabled === true && !!document.querySelector('.mascotHit')", message="a map that takes questions")
        page.eval(f"{ASK}.submit('How did it end?'); 0")
        page.wait_for(f"{THE_MASCOT}.asking === 'ready' && {AT_REST}", timeout=30, message="the answer is ready")
        task = page.eval("window.__belloMap.model.rootId()")
        select = f"window.__belloMap.select('node', {_js(task)}, {{from: 'graph'}}); 0"
        # the answer, then a step from its numbered list: Esc closes the step, the next Esc the answer
        page.click(".mascotHit")
        page.wait_for(ANSWER_OPEN, message="the answer")
        page.click(".askPanel .askRef")
        page.wait_for(f"{PANEL_OPEN} && {AT_REST}", message="the step from its list")
        _esc(page, PANEL_OPEN, ANSWER_OPEN, "Esc closes the step opened last")
        # (the step panel's own rule: the focus goes back to what opened it, the answer's row)
        assert page.eval("document.activeElement && document.activeElement.classList.contains('askRef')")
        _esc(page, ANSWER_OPEN, "true", "the next Esc closes the answer")
        # a step, then the answer (as "Last answer" opens it): Esc closes the answer, the next Esc the step
        page.eval(select)
        page.wait_for(f"{PANEL_OPEN} && {AT_REST}", message="a step")
        page.eval(f"{ASK}.showAnswer({ASK}.last); 0")
        page.wait_for(ANSWER_OPEN, message="the answer after it")
        _esc(page, ANSWER_OPEN, PANEL_OPEN, "Esc closes the answer opened last")
        _esc(page, PANEL_OPEN, "true", "the next Esc closes the step")
        # the input line counts as the answer does, both ways
        page.eval(select)
        page.wait_for(f"{PANEL_OPEN} && {AT_REST}", message="a step")
        page.eval(f"{ASK}.input(); 0")
        page.wait_for(INPUT_OPEN, message="the input line after it")
        _esc(page, INPUT_OPEN, PANEL_OPEN, "Esc closes the input line opened last")
        _esc(page, PANEL_OPEN, "true", "the next Esc closes the step")
        page.eval(f"{ASK}.input(); 0")
        page.wait_for(INPUT_OPEN, message="the input line")
        page.eval(select)
        page.wait_for(f"{PANEL_OPEN} && {AT_REST}", message="a step after it")
        _esc(page, PANEL_OPEN, INPUT_OPEN, "Esc closes the step opened last")
        _esc(page, INPUT_OPEN, "true", "the next Esc closes the input line")
        # the legend over the answer: Esc closes the legend first, as it does over the step panel
        page.eval(f"{ASK}.showAnswer({ASK}.last); 0")
        page.wait_for(ANSWER_OPEN, message="the answer")
        page.eval("document.activeElement && document.activeElement.blur(); 0")
        page.key("?")
        page.wait_for(LEGEND_OPEN, message="the legend")
        _esc(page, LEGEND_OPEN, ANSWER_OPEN, "Esc closes the legend")
        _esc(page, ANSWER_OPEN, "true", "the next Esc closes the answer")


# What the page shows at the middle of each ring of an open answer, of its number and of its step (the rings let the
# pointer through: for this look they take it), by step: the names' column, the ring itself, or something else.
RINGS_SHOW = """(() => { const m = window.__belloMap.mascot(), out = {};
    const what = (e, own) => !e ? 'nothing' : e.closest('#gHeads') ? 'the names' : e === own ? 'itself' : String(e.className.baseVal ?? e.className);
    const mid = (e) => { const r = e.getBoundingClientRect(); return [(r.left + r.right) / 2, (r.top + r.bottom) / 2]; };
    for (const {id, ring, tag} of m.ask.ringed) {
      const step = what(document.elementFromPoint(...mid(document.querySelector('#gSvg [data-step="' + id + '"]'))), null);
      ring.style.pointerEvents = 'auto'; tag.style.pointerEvents = 'auto';
      out[id] = {ring: what(document.elementFromPoint(...mid(ring)), ring), number: what(document.elementFromPoint(...mid(tag)), tag), step};
      ring.style.pointerEvents = ''; tag.style.pointerEvents = '';
    }
    return out; })()"""


def test_a_ringed_step_under_the_names_column_has_its_ring_and_number_under_it_too(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    # (in the New Year mood's season: the snow caps on the steps are there too)
    with _dated(browser, 12, 20), serving(project, sample=sample, asker=_asks(project, _the_end_answers)) as url, \
            opened(browser, url, holiday=True) as page:
        page.wait_for(f"{ENDED} && {AT_REST} && {ASK}.enabled === true && !!{THE_MASCOT}.net", message="a map that takes questions")
        page.eval("window.__belloMap.motion.off = true; 0")
        # an answer naming the run's first step, one some way right of it and the last, the mascot on the last
        first, middle, last = page.eval(f"""(() => {{ const m = {THE_MASCOT}, steps = window.__belloMap.graph.geo.nodes.filter((n) => m.net.byId.has(n.id))
            .sort((a, b) => a.x - b.x); const next = steps.find((n) => n.x > steps[0].x + 250);
            return [steps[0].id, next.id, steps[steps.length - 1].id]; }})()""")
        _seat(page, last)
        entry = {"id": "a1", "question": "What happened?", "state": "answered", "answer": "It ran and ended.", "refs": [first, middle, last],
                 "facts": [], "where": last, "asked_at": "12:00", "ms": 900}
        page.eval(f"{ASK}.showAnswer({json.dumps(entry)}); 0")
        page.wait_for(f"!!document.querySelector('.askPanel') && {THE_MASCOT}.ask.ringed.length === 3 && {AT_REST}", message="the answer and its rings")
        # the drawing scrolled so that the first step stands under the names' column and the middle one in view
        page.eval(f"(() => {{ const g = window.__belloMap.graph, x = g.geo.nodes.find((n) => n.id === {_js(first)}).x;"
                  f" g.setFollow(false); g.scroll.scrollLeft = x + 30; }})(); 0")
        page.wait_for(NEXT_FRAMES)
        page.wait_for(AT_REST, message="the view moved")
        shows = page.eval(RINGS_SHOW)
        assert shows[first] == {"ring": "the names", "number": "the names", "step": "the names"}, shows
        # in view, a ring and its number stay over the graph's own drawing (and the snow cap on its step)
        assert shows[middle]["ring"] == "itself" and shows[middle]["number"] == "itself", shows


# What the page shows at the middle of each of these (a thing that lets the pointer through is asked as if it did not):
# the thing itself, the names' column over it, or what else.
SHOWS_AT = """((selectors, y) => { const out = {};
    for (const sel of selectors) {
      const e = document.querySelector(sel);
      if (!e) { out[sel] = null; continue; }
      const r = e.getBoundingClientRect(), was = e.style.pointerEvents;
      e.style.pointerEvents = 'auto';
      const at = document.elementFromPoint((r.left + r.right) / 2, y == null ? (r.top + r.bottom) / 2 : y);
      e.style.pointerEvents = was;
      out[sel] = !at ? null : e.contains(at) ? 'itself' : at.closest('#gHeads') ? 'the names' : at.tagName.toLowerCase() + '.' + (at.getAttribute('class') || '');
    }
    return out; })"""


def test_the_note_of_a_long_silence_and_the_mascots_button_go_under_the_names_column_as_the_drawing_does(
        browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    # 13:00 into the recording: right of the now line, the note says that Subagent 1 thinks
    with serving(project, sample=sample, until=780, asker=_asks(project, _ask_runner([]))) as url, opened(browser, url) as page:
        page.wait_for(f"{AT_REST} && {ASK}.enabled === true && !!document.querySelector('.askSilence') && !!document.querySelector('.mascotHit')",
                      timeout=20, message="the note and the mascot")
        page.eval("window.__belloMap.motion.off = true; 0")
        parts = [".askSilence", ".mascotHit"]
        assert page.eval(f"({SHOWS_AT})({json.dumps(parts)})") == {".askSilence": "itself", ".mascotHit": "itself"}
        # the mascot's button over a ring on its step, as before
        step = page.eval(NO_WORDS_ABOVE)
        _seat(page, step)
        page.eval(f"{ASK}.ring([{_js(step)}]); 0")
        top = page.eval("document.querySelector('.askRing').getBoundingClientRect().top + 3")
        assert page.eval(f"({SHOWS_AT})(['.askRing'], {top})") == {".askRing": "button.mascotHit"}
        page.eval(f"{ASK}.unring(); 0")
        # the view moves each under the names' column in turn (the room a docked answer makes at the drawing's right
        # lets it go that far): the column lies over it, and a click there is the column's
        page.eval("(() => { const g = window.__belloMap.graph; g.setFollow(false); g.setCover(1200, 0); })(); 0")
        for part in parts:
            page.eval(f"""(() => {{ const g = window.__belloMap.graph, r = document.querySelector({_js(part)}).getBoundingClientRect();
                const at = g.scroll.getBoundingClientRect().left;
                g.scroll.scrollLeft += (r.left + r.right) / 2 - at - g.headWidth() / 2; }})(); 0""")
            page.wait_for(NEXT_FRAMES)
            page.wait_for(AT_REST, message=f"{part} under the names")
            assert page.eval(f"({SHOWS_AT})([{_js(part)}])") == {part: "the names"}
        hit = page.eval("(() => { const r = document.querySelector('.mascotHit').getBoundingClientRect(); return [(r.left + r.right) / 2, (r.top + r.bottom) / 2]; })()")
        page.hover(*hit)
        page.click_at(*hit)
        page.wait_for(NEXT_FRAMES)
        assert page.eval("!document.querySelector('.askInput') && !document.querySelector('.askTip')"), "the hidden mascot takes no click and shows no tip"


# --------------------------------------------------------------------------- ask the mascot: a ring's number covers nothing that is read
# Each number as the page draws it: the corner of its ring where it stands ('tr', 'br', 'tl', 'bl'; null: none), what
# it covers by more than 2 px each way (the page's words and times, another ring or number, a snow cap, a step drawn
# as a mark or a big ring), and the corners that are clear of all of that by 3 px.
NUMBERS = """(() => { const m = window.__belloMap.mascot(), g = window.__belloMap.graph, svg = document.getElementById('gSvg'), at = svg.getBoundingClientRect();
    const box = (e) => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
    const over = (a, b, by) => a[0] < b[2] - by && b[0] < a[2] - by && a[1] < b[3] - by && b[1] < a[3] - by;
    const read = [...svg.querySelectorAll('text')].filter((t) => !t.closest('.dGhost') && t.getBoundingClientRect().width > 0.5)
      .map((t) => ({what: t.textContent, b: box(t)}));
    for (const e of svg.querySelectorAll('.holidayCap')) read.push({what: 'snow cap', id: e.closest('[data-step]').dataset.step, b: box(e)});
    for (const n of g.geo.nodes) { const rec = g.nodeRecs.get(n.id);
      if (rec && (rec.mark || rec.mile)) read.push({what: 'mark', id: n.id, b: [at.left + n.x - n.r, at.top + n.y - n.r, at.left + n.x + n.r, at.top + n.y + n.r]}); }
    const rings = m.ask.ringed.map(({id, ring, tag}) => ({id, ring: box(ring), tag: box(tag), n: tag.textContent}));
    const out = {};
    for (const r of rings) {
      const w = r.tag[2] - r.tag[0], h = r.tag[3] - r.tag[1], [x0, y0, x1, y1] = r.ring;
      const corners = {tr: [x1 - 4, y0 - 9], br: [x1 - 4, y1 + 9 - h], tl: [x0 + 4 - w, y0 - 9], bl: [x0 + 4 - w, y1 + 9 - h]};
      const things = read.filter((o) => o.id !== r.id).concat(rings.filter((o) => o.id !== r.id).flatMap((o) => [{what: 'ring ' + o.n, b: o.ring}, {what: 'number ' + o.n, b: o.tag}]));
      const corner = Object.keys(corners).find((c) => Math.abs(corners[c][0] - r.tag[0]) <= 1.5 && Math.abs(corners[c][1] - r.tag[1]) <= 1.5) || null;
      const clear = Object.keys(corners).filter((c) => { const b = [corners[c][0], corners[c][1], corners[c][0] + w, corners[c][1] + h];
        return b[0] >= at.left && !things.some((o) => over(b, [o.b[0] - 3, o.b[1] - 3, o.b[2] + 3, o.b[3] + 3], 0)); });
      out[r.n] = {id: r.id, corner, covers: things.filter((o) => over(r.tag, o.b, 2)).map((o) => o.what), clear};
    }
    return out; })()"""


def _numbers_cover_nothing(page: Browser, name: str) -> dict:
    got = page.eval(NUMBERS)
    for n, number in got.items():
        assert number["corner"] is not None, (name, n, number)
        # the top right where that is clear; else a corner nearer to it is not
        order = ["tr", "br", "tl", "bl"]
        if "tr" in number["clear"]:
            assert number["corner"] == "tr", (name, n, number)
        else:
            assert not set(number["clear"]) & set(order[:order.index(number["corner"])]), (name, n, number)
        # it covers nothing that is read, unless no corner is free (then it keeps the top right)
        assert number["covers"] == [] or (number["corner"] == "tr" and number["clear"] == []), (name, n, number)
    return got


# An answer for a run as it stands: two steps with words above them (the first of them on the top row where there is
# one) and the two steps closest to each other, the mascot on the last of them.
CLOSE_AND_WORDED = f"""(() => {{ const g = window.__belloMap.graph, m = {THE_MASCOT}, geo = g.geo;
    const steps = geo.nodes.filter((n) => m.net.byId.has(n.id));
    const worded = geo.captions.filter((c) => c.side === 'above' && m.net.byId.has(c.id)).map((c) => geo.nodes.find((n) => n.id === c.id))
      .sort((a, b) => a.row - b.row || a.x - b.x).slice(0, 2).map((n) => n.id);
    let pair = null, best = Infinity;
    for (const a of steps) for (const b of steps) {{ const d = Math.hypot(a.x - b.x, a.y - b.y); if (a.id < b.id && d < best) {{ best = d; pair = [a.id, b.id]; }} }}
    const refs = [];
    for (const id of worded.concat(pair || [])) if (!refs.includes(id)) refs.push(id);
    return refs; }})()"""


def test_a_rings_number_stands_by_its_ring_where_it_covers_no_words_no_time_no_other_ring_and_no_mark(browser: Browser, tmp_path: Path) -> None:
    """Every run of the layout test, and the recorded runs, at 1440x900 with the New Year mood in its season: an answer
    rings two steps with words above them and the two steps closest to each other. Each number stands at its ring's top
    right where nothing is there, else at the nearest corner of its ring that is clear, and covers none of the page's
    words or times, other rings or numbers, snow caps or steps drawn as a mark."""

    moved = []
    with _dated(browser, 12, 20):
        for name, project, sample in _recorded_runs(tmp_path) + _layout_runs(tmp_path / "layout"):
            with serving(project, sample=sample) as url, opened(browser, url, holiday=True) as page:
                page.wait_for(f"(window.__belloMap.model.rows.length > 0 && {ENDED} || !!window.__belloMap.model.run.status) && !!{THE_MASCOT}.net && {AT_REST}",
                              timeout=30, message=f"{name} loaded")
                page.eval("window.__belloMap.motion.off = true; 0")
                refs = page.eval(CLOSE_AND_WORDED)
                assert len(refs) >= 2, (name, refs)
                _seat(page, refs[-1])
                entry = {"id": "a1", "question": "What happened here?", "state": "answered", "answer": "These steps.", "refs": refs,
                         "facts": [], "where": refs[-1], "asked_at": "12:00", "ms": 900}
                page.eval(f"{ASK}.showAnswer({json.dumps(entry)}); 0")
                page.wait_for(f"!!document.querySelector('.askPanel') && {ASK}.ringed.length === {len(refs)} && {AT_REST}", message=f"{name}: the rings")
                page.wait_for(NEXT_FRAMES)
                got = _numbers_cover_nothing(page, name)
                moved += [(name, n["corner"]) for n in got.values() if n["corner"] != "tr"]
    # (the top right is not always clear: some numbers had to go to another corner)
    assert moved, "every number could stay at the top right: the answers ring nothing close"


# At every frame: the layout the graph has (numbered in the order they came), and the corner of its ring where each number
# is drawn ('tr', 'br', 'tl', 'bl'; null: none).
NUMBER_CORNERS = """(() => { const m = window.__belloMap.mascot(), g = window.__belloMap.graph, ids = window.__geoIds || (window.__geoIds = new WeakMap());
    if (!ids.has(g.geo)) ids.set(g.geo, (window.__geoN = (window.__geoN || 0) + 1));
    const box = (e) => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
    const out = {t: performance.now(), geo: ids.get(g.geo), left: g.scroll.scrollLeft, corners: {}};
    for (const {ring, tag} of m.ask.ringed) {
      const [x0, y0, x1, y1] = box(ring), [a, b, c, d] = box(tag), w = c - a, h = d - b;
      const at = {tr: [x1 - 4, y0 - 9], br: [x1 - 4, y1 + 9 - h], tl: [x0 + 4 - w, y0 - 9], bl: [x0 + 4 - w, y1 + 9 - h]};
      out.corners[tag.textContent] = Object.keys(at).find((k) => Math.abs(at[k][0] - a) <= 1.5 && Math.abs(at[k][1] - b) <= 1.5) || null;
    }
    return out; })()"""


def test_a_rings_number_keeps_its_corner_while_the_replay_plays_and_the_view_glides_and_a_layout_gives_it_again(
        browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    # (a narrow window: the view has a way to glide)
    with serving(project, sample=sample, until=1300, speed=8) as url, opened(browser, url, width=NARROW) as page:
        _paused(page)
        refs = page.eval(CLOSE_AND_WORDED)
        entry = {"id": "a1", "question": "What happened here?", "state": "answered", "answer": "These steps.", "refs": refs,
                 "facts": [], "where": refs[-1], "asked_at": "12:00", "ms": 900}
        page.eval(f"{ASK}.showAnswer({json.dumps(entry)}); 0")
        page.wait_for(f"{ASK}.ringed.length === {len(refs)} && {AT_REST}", message="the rings")
        # the replay plays on: new steps come, the layout changes again and again
        _record(page, NUMBER_CORNERS)
        _play(page)
        page.wait_for("window.__geoN >= 6", timeout=30, message="six layouts")
        _play(page)
        page.wait_for(AT_REST, message="at rest")
        frames = _recorded(page)
        assert all(None not in frame["corners"].values() and len(frame["corners"]) == len(refs) for frame in frames), frames[-1]
        for n in frames[0]["corners"]:
            # a number goes to another corner only with a new layout (drawn in that frame or the next)
            hops = [i for i in range(1, len(frames)) if frames[i]["corners"][n] != frames[i - 1]["corners"][n]]
            assert all(frames[i]["geo"] != frames[i - 1]["geo"] or (i > 1 and frames[i - 1]["geo"] != frames[i - 2]["geo"]) for i in hops), (n, hops)
        # the view glides back to now from most of a screen away: no number moves to another corner
        page.eval("(() => { const g = window.__belloMap.graph; g.setFollow(false); g.scroll.scrollLeft -= 0.8 * g.scroll.clientWidth; })(); 0")
        page.wait_for(AT_REST, message="the view moved away")
        _record(page, NUMBER_CORNERS)
        page.eval("document.getElementById('gFollow').click(); 0")
        page.wait_for(f"{FOLLOW} && window.__belloMap.graph.scrollOff.on", message="the view on its way")
        page.wait_for(AT_REST, message="the view back")
        frames = _recorded(page)
        assert len({frame["left"] for frame in frames}) > 5, "the view glided"
        assert len({json.dumps(frame["corners"], sort_keys=True) for frame in frames}) == 1, frames[0]
        # the page drawn at once at that moment, the mascot on the same step, the same answer: the same corners
        _seat(page, refs[-1])
        shown = page.eval(NUMBER_CORNERS)["corners"]
        _reload(page)
        page.wait_for(f"{STATUS} === 'Paused' && {AT_REST} && !!{THE_MASCOT}.net", message="the page drawn at once")
        _seat(page, refs[-1])
        page.eval(f"{ASK}.showAnswer({json.dumps(entry)}); 0")
        page.wait_for(f"{ASK}.ringed.length === {len(refs)} && {AT_REST}", message="the rings again")
        assert page.eval(NUMBER_CORNERS)["corners"] == shown
