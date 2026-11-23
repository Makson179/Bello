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
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import re
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from supervisor.ui.engine import Engine
from supervisor.ui.safe_files import RunFiles
from supervisor.ui.server import MapServer
from supervisor.ui.sources import ReplayReader
from tests.support import narration as NS
from tests.support.activity_story import write_run
from tests.support.browser import Browser, BrowserUnavailable, find_browser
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


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    assert CHROME is not None
    with contextlib.ExitStack() as stack:
        try:
            instance = stack.enter_context(Browser(CHROME))
        except BrowserUnavailable as exc:
            pytest.skip(f"the browser {CHROME} could not start: {exc}")
        yield instance


@contextlib.contextmanager
def serving(project: Path, *, sample: bool = False, until: float | None = None, live: bool = False,
            speed: float = 0) -> Iterator[str]:
    files = RunFiles.for_project(project)
    replay = None if live else ReplayReader(files, speed=speed, until=until)
    engine = Engine(files, replay=replay, poll_seconds=0.05, sample_layout=sample)
    engine.start()
    server = MapServer(engine, port=0)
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


@contextlib.contextmanager
def opened(browser: Browser, url: str, *, width: int = 1440, height: int = 900, keep_cookies: bool = False,
           keep_storage: bool = False) -> Iterator[Browser]:
    browser.errors.clear()
    browser.size(width, height)
    if not keep_cookies:
        # The settings cookie is shared by every port on 127.0.0.1: each test starts from the defaults.
        browser.call("Network.clearBrowserCookies")
    if not keep_storage:
        # The captions choice is kept per viewer in localStorage (per address): start from the default too.
        with contextlib.suppress(Exception):
            browser.eval("try { localStorage.removeItem('bello.runMap.captions.v1'); } catch (e) {} 0")
    _goto(browser, url)
    if not keep_storage:
        browser.eval("try { localStorage.removeItem('bello.runMap.captions.v1'); } catch (e) {} "
                     "window.__belloMap.settings.set('captions', 'story'); 0")
    yield browser
    browser.pump()
    assert browser.errors == [], "the page reported errors"


def _reload(page: Browser) -> None:
    page.eval("window.__belloStale = true; location.reload(); 0")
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
        # A caption opens its step too.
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
        # The describer's name, and beside it the word itself: "Subagent 1".
        assert shown["Renderer survey"][1] == "Subagent 1" and shown["Width rules"][1] == "Subagent 2", shown
        assert shown["Coder"][1] == "" and not shown["Coder"][3]
        # Indented under the coder; each level of nesting further.
        assert shown["Renderer survey"][2] == shown["Width rules"][2] == shown["Coder"][2] + 10, shown
        tag_box = page.eval("""(() => { const h = [...document.querySelectorAll('#gHeads .gHead.sub')][0];
            const n = h.querySelector('.gHeadText').getBoundingClientRect(), t = h.querySelector('.gHeadTag').getBoundingClientRect();
            return {beside: t.left > n.left && Math.abs((t.top + t.bottom) / 2 - (n.top + n.top + 18) / 2) < 12, right: t.right,
                    column: document.getElementById('gHeads').getBoundingClientRect().right}; })()""")
        assert tag_box["beside"] and tag_box["right"] <= tag_box["column"], tag_box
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
        # "Story" by default: the story steps' words and their small times on the graph.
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
        assert page.eval(f"{GEO}.captions.find((c) => c.id === {_js(mark)}).tag") == "context compressed ×5"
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
        caption = next(c for c in geo["captions"] if c["id"] == batch)
        assert " ".join(caption["lines"]) == "5 commands in parallel · all passed · one waited 3 s", caption
        # Its commands are not steps of their own: each one's row stands for the batch.
        members = page.eval(f"window.__belloMap.story().stepById.get({_js(batch)}).members.map((m) => m.row)")
        assert len(members) == 5
        assert page.eval(f"{_js(members)}.every((id) => window.__belloMap.graph.nodeForRow(id) === {_js(batch)})")
        assert len([n for n in geo["nodes"] if n["agent"] == "coder"]) == 2, "the task and the batch"
        page.eval(MARK_PANEL)
        page.click(_reveal(page, batch))
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && !!document.querySelector('#panel [data-list=\"batch\"]')", message="the batch's panel")
        listed = page.eval("[...document.querySelectorAll('#panel [data-list=\"batch\"] .plistItem')].map((li) => li.textContent)")
        assert len(listed) == 5 and sum("waited 3 s" in text for text in listed) == 1 and all(text.endswith("ok") for text in listed), listed
        assert page.eval("[...document.querySelectorAll('#panel .h3')].map((h) => h.textContent)").count("Ran at the same time (5)") == 1
        assert "Side by side" not in page.eval(PANEL_TEXT), "one list of the commands, not two"
        # A command in the list opens its own row.
        page.eval(MARK_PANEL)
        page.click("#panel [data-list='batch'] .plistItem:nth-child(2) .plistText")
        page.wait_for(f"{PANEL_REDRAWN} && /^(Re)?run python3 tools\\/check\\.py/i.test({PANEL_TITLE})", message="the command's own details")
    # A recording that ends while one command still runs: that one has no result, and nothing says "all passed".
    unfinished, items = queued_run(tmp_path / "unfinished")
    finish_queued_run(unfinished, items)
    unfinished.at(12)
    with serving(unfinished.project) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('statusText').textContent === 'Recording ends'", message="the end of the recording")
        batch = page.eval(f"{GEO}.nodes.find((n) => n.kind === 'batch').id")
        assert " ".join(page.eval(f"{GEO}.captions.find((c) => c.id === {_js(batch)}).lines")) == \
            "5 commands in parallel · 1 without a result · one waited 3 s"
        page.eval(MARK_PANEL)
        page.click(_reveal(page, batch))
        page.wait_for(f"{PANEL_REDRAWN} && !!document.querySelector('#panel [data-list=\"batch\"]')", message="the batch's panel")
        notes = page.eval("[...document.querySelectorAll('#panel [data-list=\"batch\"] .plistItem')].map((li) => li.lastChild.textContent)")
        assert notes == ["ok", "ok", "ok", "ok", "no result"], notes


def test_a_distilled_log_is_a_tag_on_its_command_and_activity_marks_open_to_their_actions(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(ENDED, message="the run")
        command = _node_id(page, "Run npm test")
        tag = page.eval(f"({GEO}.captions.find((c) => c.id === {_js(command)}) || {{}}).tag")
        assert tag == "log 31.2 KB → 4.1 KB", tag
        assert page.eval(f"{GEO}.nodes.filter((n) => n.kind === 'distill').length") == 0, "a tag, not a step"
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
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(ENDED, message="the run")
        page.wait_for(f"{FOLLOW} && document.getElementById('gScroll').scrollLeft > 100", message="following to the end")
        view = _view(page)
        assert view["svgW"] > view["view"] + 200 and view["k"] == pytest.approx(1), "wider than the screen, nothing smaller than normal"
        _assert_end_in_view(page)
    # Played: now stays in view while it moves (the run gets wider than the screen from about 3 minutes on).
    with serving(project, sample=sample, until=150, speed=3) as url, opened(browser, url) as page:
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
    with serving(project, sample=sample, until=240) as url, opened(browser, url) as page:
        page.wait_for(f"{FOLLOW} && document.getElementById('gScroll').scrollLeft > 150", message="following a run wider than the view")
        page.wait_for(NEXT_FRAMES)
        # The page scrolls itself, then the main thread is blocked for 400 ms before the next frame.
        moved = page.eval("""(() => { const g = window.__belloMap.graph, box = document.getElementById('gScroll'), before = box.scrollLeft;
            g.setScroll(before - 120);
            const until = performance.now() + 400; while (performance.now() < until) { /* the main thread is blocked */ }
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
    with serving(project, sample=sample) as url, opened(browser, url) as page:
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
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.click("#railSettings")
        page.wait_for("!document.getElementById('settingsPop').hidden && document.getElementById('railSettings').getAttribute('aria-expanded') === 'true'",
                      message="the settings next to the gear")
        names = page.eval("[...document.querySelectorAll('#settingsPop .setName')].map((e) => e.textContent)")
        assert names == ["Captions", "Model descriptions", "Terminal", "Time"], names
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
        for words in ("How to read the graph", "Working", "Waiting for someone else", "Subagent 1", "A step of the story", "A test run",
                      "did not happen", "Smart Execution", "log distiller", "No Need For Context", "one mark with their count",
                      "Now", "next:", "The end of the run", "Captions can be switched off"):
            assert words in text, words
        for gone in ("Coming next", "Cheap triage: one tick", "glows", "Band around the line"):
            assert gone not in text, gone
        assert page.eval("document.querySelectorAll('#legend svg').length") >= 10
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
        page.wait_for("document.getElementById('savedValue').textContent === '–' && document.getElementById('statusText').textContent === 'Finished'",
                      message="a dash on an old run that recorded nothing")
        notes = page.eval("window.__belloMap.term.lines().filter((l) => l.note).map((l) => l.note)")
        assert len(notes) == 1 and notes[0].startswith("Older Bello: partial data"), notes
    project, sample = _project("activity-story", tmp_path / "story")
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('savedValue').textContent === '≈ 82.8k'", message="the tokens saved")
        page.click("#savedBtn")
        page.wait_for(f"{PANEL_TITLE} === '82,780 tokens'", message="the breakdown")
        parts = page.eval("[...document.querySelectorAll('#panel .h3')].map((h) => h.textContent)")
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
        assert "Width rules reports back" in captions and not re.search(r"Subagent \d", captions), captions
        assert page.eval("[...document.querySelectorAll('#gHeads .gHeadText')].map((e) => e.textContent)").count("Renderer survey") == 1
        # Run data is text on the graph: no element came from a description.
        assert page.eval("document.querySelectorAll('#gCanvas b, #gCanvas img, #gHeads b, #gHeads img').length === 0 && window.__narrXss === undefined")
        # The terminal: the key step's line shows the description's title, a small action keeps Bello's.
        line = _line_for(page, "First test run fails two checks")
        assert "First test run fails two checks" in page.eval(f"document.querySelector({_js(line)}).textContent")
        fetch = _line_for(page, "Fetch spec.example.org")
        text = page.eval(f"document.querySelector({_js(fetch)}).textContent")
        assert "Fetch spec.example.org" in text and "Spec page fetched" not in text and "Renderer survey" in text, text
        # The panel: the summary first, who wrote it and Bello's title; HTML in it is text.
        page.eval(MARK_PANEL)
        page.click(_show(page, "First test run fails two checks"))
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && {PANEL_TITLE} === 'First test run fails two checks'", message="the panel")
        facts = page.eval("""(() => ({summary: document.querySelector('#panel .nsum').textContent,
            note: document.querySelector('#panel .nnote').textContent,
            bad: document.querySelectorAll('#panel img, #panel script, #panel [onerror]').length}))()""")
        assert facts["summary"].startswith("The coder ran npm test.") and '<img src=x onerror="window.__narrXss = 1">' in facts["summary"]
        assert facts["note"] == "Described by claude-haiku-5-5 · Bello's title: Run npm test"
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
        page.wait_for(f"{CAPTIONS}.some((c) => c.startsWith('Subagent 2 reports back'))", message="Bello's subagent names again")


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
