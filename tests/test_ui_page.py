"""The run-graph page in a real headless browser.

Each test serves a run with the real engine and server, opens the page in Chrome or Chromium
over the DevTools protocol and drives it with real mouse, wheel, touch and key events. Any
JavaScript exception, unhandled rejection, console error or CSP violation fails the test.
Without an installed Chrome, Chromium or Edge, or when it cannot start, the tests are skipped
(``BELLO_TEST_CHROME`` points at a browser explicitly).

The page draws asynchronously: every check of what it shows waits for it.
"""
from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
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
SELECTED = "window.__belloMap.graph.sel"
FOLLOW = "window.__belloMap.graph.follow"
NEXT_FRAMES = "new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))"
# The panel keeps what it shows until the next view has loaded: mark it, then wait for the mark to go.
MARK_PANEL = "document.querySelectorAll('#panel > *').forEach((e) => { e.dataset.stale = '1'; }); 0"
PANEL_REDRAWN = "!document.querySelector('#panel > [data-stale]')"
LANES = "window.__belloMap.graph.scene.lanes.map((l) => l.name + (l.off ? ' (off)' : ''))"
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


READY = ("!window.__belloStale && window.__belloMap && window.__belloMap.graph.scene"
         " && window.__belloMap.graph.scene.nodes.length > 0")


def _goto(browser: Browser, url: str) -> None:
    # Until the new page has replaced the old one, every check would read the old one.
    browser.eval("window.__belloStale = true; 0")
    browser.goto(url)
    browser.wait_for(READY, timeout=20, message="the first graph nodes")
    browser.wait_for(NEXT_FRAMES)


@contextlib.contextmanager
def opened(browser: Browser, url: str, *, width: int = 1440, height: int = 900, keep_cookies: bool = False) -> Iterator[Browser]:
    browser.errors.clear()
    browser.size(width, height)
    if not keep_cookies:
        # The settings cookie is shared by every port on 127.0.0.1: each test starts from the defaults.
        browser.call("Network.clearBrowserCookies")
    _goto(browser, url)
    yield browser
    browser.pump()
    assert browser.errors == [], "the page reported errors"


def _reload(page: Browser) -> None:
    page.eval("window.__belloStale = true; location.reload(); 0")
    page.wait_for(READY, timeout=20, message="the reloaded page")


def _node_id(page: Browser, title: str) -> str:
    row = page.wait_for(f"window.__belloMap.findNode({_js(title)})", message=f"the row {title!r}")
    return page.wait_for(f"window.__belloMap.graph.nodeForRow({_js(row)})", message=f"the node of {title!r}")


def _show(page: Browser, title: str) -> str:
    """Bring the graph node of the row titled ``title`` into view; returns the node's selector."""

    node = _node_id(page, title)
    page.eval(f"(() => {{ const g = window.__belloMap.graph; g.setFollow(false); g.reveal({_js(node)}); g.render(true); }})(); 0")
    selector = f"#gLayer .gNode[data-nid={_js(node)}]"
    page.wait_for(f"!!document.querySelector({_js(selector)})", message=f"the node {title!r} drawn")
    page.wait_for(NEXT_FRAMES)
    return selector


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

@pytest.mark.parametrize("kind", ["activity-story", "legacy-codex"])
def test_the_graph_draws_a_lane_per_agent_and_the_terminal_lists_every_action(browser: Browser, tmp_path: Path, kind: str) -> None:
    project, sample = _project(kind, tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('statusText').textContent === 'Finished'", message="the finished run")
        assert page.eval(f"!({PANEL_OPEN})"), "nothing selected: no panel"
        lanes = page.eval(LANES)
        assert lanes[:6] == ["Runtime supervisor", "Cheap triage", "Completion review", "Adversary", "Findings checker", "Coder"], lanes
        assert all(name.startswith("Subagent") for name in lanes[6:]) and len(lanes) >= 7, lanes
        facts = page.eval("""(() => { const m = window.__belloMap, g = m.graph, s = g.scene;
            return {keys: s.nodes.filter((n) => n.key).length, small: s.nodes.filter((n) => !n.key && !n.tick && n.shape === 'dot').length,
              edges: s.edges.length, rows: m.model.rows.filter((n) => !['ph', 'gap'].includes(n.h)).length,
              terminal: m.term.lines().filter((n) => !n.note).length, heads: document.querySelectorAll('#gHeads .gHead').length,
              tracks: document.querySelectorAll('#gSvg .gSeg').length, arrows: document.querySelectorAll('#gSvg .gEdge path').length}; })()""")
        assert facts["keys"] > 8 and facts["small"] > 5 and facts["edges"] > 5, facts
        assert facts["terminal"] == facts["rows"], "every row is a line in the terminal"
        assert facts["heads"] == len(lanes) and facts["tracks"] > 5, facts
        # The terminal shows the three latest lines; Show all opens it.
        assert page.eval("document.querySelectorAll('#termInner .tl').length") >= 3
        assert page.eval("document.getElementById('termBody').clientHeight") == 72
        assert page.eval("document.getElementById('termTotal').textContent") == f"{facts['terminal']} actions"

        # A node opens the details panel on the right; the close button and Escape close it again.
        end = _show(page, page.eval("window.__belloMap.model.endRow().t"))
        width_before = page.eval("document.getElementById('gScroll').clientWidth")
        page.eval(MARK_PANEL)
        page.click(end)
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && !!document.querySelector('#panel .pmeta')", message="the end's details")
        page.wait_for(f"document.querySelector({_js(end)}).classList.contains('sel')", message="the end drawn as selected")
        panel = page.eval("(() => { const b = document.getElementById('panel').getBoundingClientRect(); return {w: b.width, right: innerWidth - b.right}; })()")
        assert 380 <= panel["w"] <= 420 and panel["right"] == 0, panel
        page.wait_for(f"document.getElementById('gScroll').clientWidth < {width_before} - 300", message="the graph to make room")
        page.click("#panel .closeBtn")
        page.wait_for(f"!({PANEL_OPEN}) && {SELECTED} === ''", message="the close button to close the panel")
        page.wait_for(f"document.getElementById('gScroll').clientWidth === {width_before}", message="the graph back to full width")
        label = page.eval("""(() => { const l = [...document.querySelectorAll('#gLayer .gLabel')].find((e) => {
            const b = e.getBoundingClientRect(); return b.left > 260 && b.right < innerWidth - 60 && b.top > 70 && b.bottom < innerHeight - 200; });
            return l && l.dataset.nid; })()""")
        assert label, "a label in view"
        page.click(f"#gLayer .gLabel[data-nid={_js(label)}]")
        page.wait_for(PANEL_OPEN, message="a click on a label opens its step")
        page.key("Escape")
        page.wait_for(f"!({PANEL_OPEN}) && {SELECTED} === ''", message="Escape to close the panel")

        # The keyboard: one node takes Tab, the arrows move along time, Enter opens it.
        assert page.eval("document.querySelectorAll('#gLayer .gNode[tabindex=\"0\"]').length") == 1
        page.eval("document.querySelector('#gLayer .gNode[tabindex=\"0\"]').focus(); 0")
        first = page.eval("document.activeElement.dataset.nid")
        # Along time to a neighbour (forward when the focused step is the run's first).
        earlier = page.eval(f"""(() => {{ const g = window.__belloMap.graph, x = g.L.pos.get({_js(first)}).x;
            return g.scene.nodes.some((n) => g.drawable(n) && g.L.pos.get(n.id) && g.L.pos.get(n.id).x < x - 0.5); }})()""")
        arrow = "ArrowLeft" if earlier else "ArrowRight"
        page.key(arrow)
        page.wait_for(f"document.activeElement.classList.contains('gNode') && document.activeElement.dataset.nid !== {_js(first)}",
                      message=f"{arrow} moves to a neighbouring node")
        assert not page.eval(PANEL_OPEN), "moving the focus selects nothing"
        page.key("Enter")
        page.wait_for(PANEL_OPEN, message="Enter opens the focused node")
        page.key("Escape")
        page.wait_for(f"!({PANEL_OPEN})", message="Escape")

        # A lane head opens the agent's card.
        page.click("#gHeads .gHead[data-lane='coder']")
        page.wait_for(f"{PANEL_TITLE} === 'Coder' && !!document.querySelector('#panel .grid2')", message="the coder's card")
        page.key("Escape")
        page.wait_for(f"!({PANEL_OPEN})", message="Escape to close the card")


def test_hover_keeps_a_node_and_what_it_connects_bright_and_dims_the_rest(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        node = _show(page, "Spawn 2 subagents")
        spawn = page.eval(f"document.querySelector({_js(node)}).dataset.nid")
        related = page.eval(f"[...window.__belloMap.graph.rel.get({_js(spawn)})]")
        assert len(related) >= 3, "the spawn and the two subagent starts"
        box = page.rect(node)
        page.hover(box["x"], box["y"])
        page.wait_for("document.getElementById('gCanvas').classList.contains('hovering')", message="hovering")
        facts = page.eval(f"""(() => {{ const rel = new Set({_js(related)});
            const nodes = [...document.querySelectorAll('#gLayer .gNode')];
            return {{ lit: nodes.filter((n) => rel.has(n.dataset.nid)).every((n) => !n.classList.contains('dim')),
              dim: nodes.filter((n) => !rel.has(n.dataset.nid)).every((n) => n.classList.contains('dim')),
              others: nodes.filter((n) => !rel.has(n.dataset.nid)).length,
              edgesLit: [...document.querySelectorAll('#gSvg .gEdge')].filter((e) => e.dataset.from === {_js(spawn)}).every((e) => !e.classList.contains('dim')),
              edgesDim: [...document.querySelectorAll('#gSvg .gEdge')].filter((e) => !rel.has(e.dataset.from) || !rel.has(e.dataset.to)).every((e) => e.classList.contains('dim')),
              opacity: getComputedStyle(nodes.find((n) => !rel.has(n.dataset.nid))).opacity }}; }})()""")
        assert facts["lit"] and facts["dim"] and facts["others"] > 3 and facts["edgesLit"] and facts["edgesDim"], facts
        page.wait_for("getComputedStyle([...document.querySelectorAll('#gLayer .gNode.dim')][0]).opacity === '0.2'", message="dimmed to 20 %")
        page.hover(5, 5)
        page.wait_for("!document.getElementById('gCanvas').classList.contains('hovering') && !document.querySelector('#gLayer .gNode.dim')",
                      message="nothing dimmed once the mouse leaves")


LABEL_TIERS = "[...document.querySelectorAll('#gLayer .gLabel')].map((e) => window.__belloMap.graph.scene.byId.get(e.dataset.nid).tier)"


def test_zoom_opens_at_two_screens_names_by_tier_and_fit_shows_the_whole_run(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        zoom = "window.__belloMap.graph.zoomValue()"
        page.wait_for("window.__belloMap.graph.scene.ended", message="the run")
        # It opens at the largest level at which the whole run fits in about two screen widths.
        fits = page.eval("""(() => { const g = window.__belloMap.graph, box = document.getElementById('gScroll'), z = g.zoomValue();
            const up = [0.3, 0.45, 0.6, 0.8, 1].find((v) => v > z + 1e-6);
            return {zoom: z, width: g.layoutAt(z).xRight + 40, up: up ? g.layoutAt(up).xRight + 40 : null, two: 2 * box.clientWidth}; })()""")
        assert fits["width"] <= fits["two"] and (fits["zoom"] == 1 or fits["up"] > fits["two"]), fits
        assert page.eval("window.__belloMap.graph.zoomFitting(50)") == 0.3, "never below the smallest level on open"
        page.eval("window.__belloMap.graph.setZoom(1); 0")
        page.wait_for(f"{zoom} === 1 && document.getElementById('gZoomFit').textContent === '100%'", message="100 %")
        page.click("#gZoomIn")
        page.wait_for(f"{zoom} === 1.3 && document.getElementById('gZoomFit').textContent === '130%'", message="130 %")
        page.click("#gZoomOut")
        page.click("#gZoomOut")
        page.wait_for(f"{zoom} === 0.8 && {LABEL_TIERS}.includes('i')", message="80 %: important steps keep their names")
        page.click("#gZoomOut")
        page.wait_for(f"{zoom} === 0.6 && {LABEL_TIERS}.length > 0 && {LABEL_TIERS}.every((t) => t === 'm')",
                      message="60 %: only the milestones' names")
        # Without labels a hover shows the step's name.
        node = page.eval("""(() => { const n = [...document.querySelectorAll('#gLayer .gNode.key')].find((e) => {
            const b = e.getBoundingClientRect(); return b.left > 270 && b.right < innerWidth - 300 && b.top > 90 && b.bottom < innerHeight - 220; });
            return n && n.dataset.nid; })()""")
        box = page.rect(f"#gLayer .gNode[data-nid={_js(node)}]")
        page.hover(box["x"], box["y"])
        page.wait_for("!document.getElementById('gTip').hidden && document.querySelector('#gTip .gTipTitle').textContent.length > 3",
                      message="the tooltip")
        page.hover(5, 5)
        page.click("#gZoomFit")
        page.wait_for("window.__belloMap.graph.zoom === 'fit' && document.getElementById('gZoomFit').textContent === 'fit'"
                      " && document.getElementById('gZoomFit').getAttribute('aria-pressed') === 'true'", message="fit")
        fits = page.eval("""(() => { const g = window.__belloMap.graph, box = document.getElementById('gScroll');
            return {end: g.L.xRight, available: box.clientWidth - g.headWidth() - 30, zoom: g.fitZ}; })()""")
        assert fits["end"] + 40 <= fits["available"], fits
        bigger = page.eval(f"window.__belloMap.graph.layoutAt({fits['zoom']} === 0.3 ? 0.45 : {fits['zoom']} / 0.75).xRight")
        assert bigger + 40 > fits["available"] or fits["zoom"] >= 1.7, "fit picks the largest level that fits"
        page.click("#gZoomFit")
        page.wait_for(f"{zoom} === 1", message="fit again: back to 100 %")


def test_a_new_step_pops_in_at_its_own_place_on_the_graph(browser: Browser, tmp_path: Path) -> None:
    """Its entry animation must not take it out of the graph (a class shared with the popovers once did)."""
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, until=5, speed=10) as url, opened(browser, url) as page:
        page.wait_for(FOLLOW, message="the graph")
        # Every frame, every step on the graph: positioned in the graph's layer, not against the window.
        page.eval("""(() => { window.__offGraph = []; window.__newSteps = 0;
            const seen = new Set([...document.querySelectorAll('#gLayer .gNode')].map((b) => b.dataset.nid));
            const tick = () => {
              for (const b of document.querySelectorAll('#gLayer .gNode')) {
                if (!seen.has(b.dataset.nid)) { seen.add(b.dataset.nid); window.__newSteps += 1; }
                if (getComputedStyle(b).position !== 'absolute') window.__offGraph.push(b.dataset.nid);
              }
              requestAnimationFrame(tick);
            };
            requestAnimationFrame(tick); })(); 0""")
        page.click("#replayPlay")
        page.wait_for("window.__newSteps >= 3", timeout=30, message="new steps")
        assert page.eval("window.__offGraph.slice(0, 5)") == []


LANE_LINES = """(() => { const g = window.__belloMap.graph, L = g.L, lanes = g.scene.lanes, box = document.getElementById('gScroll');
    const ys = lanes.map((l) => L.laneY[l.id]);
    return {ys, natural: lanes.slice(1).map((l, i) => l.top + lanes[i].bottom), fit: L.lanesFit, tail: lanes[lanes.length - 1].bottom + 30,
            heads: lanes.map((l, i) => parseFloat(document.querySelector('#gHeads .gHead[data-lane="' + l.id + '"]').style.top) - ys[i]),
            scrolls: box.scrollHeight > box.clientHeight + 1}; })()"""


def test_a_short_graph_sits_in_the_middle_of_its_area_and_a_tall_one_scrolls(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("legacy-pi", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for("window.__belloMap.graph.scene.ended", message="the run")
        lanes = page.eval(LANE_LINES)
        fit = lanes["fit"]
        assert fit["natural"] < fit["room"], lanes
        gaps = [b - a for a, b in zip(lanes["ys"], lanes["ys"][1:])]
        ratios = [gap / natural for gap, natural in zip(gaps, lanes["natural"])]
        # Every gap between lanes grows by the same share, at most 1.4 times ...
        assert all(abs(r - ratios[0]) < 0.03 for r in ratios) and 1.0 < ratios[0] <= 1.4 + 0.01, ratios
        # ... and what is left is shared above and below: the lanes sit in the middle of the area.
        above = lanes["ys"][0] - 64
        below = fit["room"] - (lanes["ys"][-1] + lanes["tail"])
        assert above >= 0 and abs(above - below) <= 2, (above, below)
        # The lane heads follow their lines; nothing scrolls.
        assert all(offset in (-25, -29, -8) for offset in lanes["heads"]), lanes["heads"]
        assert not lanes["scrolls"]
        assert _layout_problems(page.eval("window.__belloMap.geometry(1)")) == []
        # A lower window: the same scene, laid out again for the new height.
        page.eval("window.__sceneBefore = window.__belloMap.graph.scene; 0")
        page.size(1440, 760)
        page.wait_for(f"window.__belloMap.graph.L.lanesFit.room < {fit['room']} - 100", message="a layout for the new height")
        assert page.eval("window.__belloMap.graph.scene === window.__sceneBefore"), "a resize does not rebuild the scene"
        lower = page.eval(LANE_LINES)
        assert lower["ys"][-1] < lanes["ys"][-1] and all(offset in (-25, -29, -8) for offset in lower["heads"])
        # In fit mode a new height is fitted again.
        page.eval("window.__belloMap.graph.setZoom('fit'); 0")
        page.wait_for("window.__belloMap.graph.zoom === 'fit'", message="fit")
        page.size(1440, 820)
        page.wait_for(f"window.__belloMap.graph.L.lanesFit.room > {lower['fit']['room']} + 30 && window.__belloMap.graph.zoom === 'fit'"
                      " && window.__belloMap.graph.L.zoom === window.__belloMap.graph.fitZ", message="the fit for the new height")
    # The same graph in a low window needs more than its area: as before, and it scrolls.
    with serving(project, sample=sample) as url, opened(browser, url, width=1440, height=430) as page:
        page.wait_for("window.__belloMap.graph.scene.ended", message="the run")
        lanes = page.eval(LANE_LINES)
        assert lanes["fit"]["natural"] > lanes["fit"]["room"], lanes
        assert [b - a for a, b in zip(lanes["ys"], lanes["ys"][1:])] == lanes["natural"] and lanes["ys"][0] == 64
        assert lanes["scrolls"]


def test_only_important_steps_carry_names_and_below_80_only_the_milestones(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for("window.__belloMap.graph.scene.ended", message="the run")
        named = page.eval("""(() => { const g = window.__belloMap.graph, L = g.layoutAt(1);
            return g.scene.nodes.filter((n) => L.labs.has(n.id)).map((n) => ({k: n.row && n.row.k, tier: n.tier, lane: n.lane,
              title: n.row ? window.__belloMap.model.title(n.row) : '', words: n.words || n.label})); })()""")
        kinds = {n["k"] for n in named}
        # Milestones: the task, the spawn, the ready signals, every verdict, the runtime stepping in, the triage
        # escalation, the end; important: the first failure, a compaction (its numbers only), the coder receiving
        # the runtime's message and the adversary's findings.
        assert {"task", "spawn", "ready", "review", "attack", "check", "alert", "triage", "end", "exec", "nnfc", "recv"} <= kinds, kinds
        # No names: subagent starts, reads and writes, the patch, a rerun whose result did not change.
        assert not kinds & {"spawned", "read", "write", "patch", "think", "send"}, kinds
        titles = [n["title"] for n in named]
        assert "Run npm test" in titles and "Rerun npm test" not in titles, titles
        assert [n["words"] for n in named if n["k"] == "nnfc"] == ["41.9k → 11.4k"]
        # Each subagent's outcome once (here where its result reaches the coder: no step of its own on its lane).
        assert sum(1 for n in named if n["k"] == "recv" and n["tier"] == "m") == 2, named
        assert 12 <= len(named) <= 20, len(named)
        # Not too few: every lane that did something, and every stage, keeps a name.
        bare = page.eval("""(() => { const g = window.__belloMap.graph, L = g.layoutAt(1), named = new Set(L.labs.keys());
            const step = (n) => n.key && !n.free && !n.tick && n.shape !== 'wake' && (n.row || {}).k !== 'spawned';
            const lanes = g.scene.lanes.filter((lane) => g.scene.nodes.some((n) => n.lane === lane.id && step(n))
              && !g.scene.nodes.some((n) => n.lane === lane.id && named.has(n.id))).map((lane) => lane.id);
            const stages = g.scene.visits.filter((v) => !g.scene.nodes.some((n) => named.has(n.id) && n.t >= v.a - 1e-6
              && (v.b == null || n.t <= v.b + 1e-6))).map((v) => v.stage);
            return {lanes, stages}; })()""")
        assert bare == {"lanes": [], "stages": []}, bare
        # Below 80 % only the milestones keep their names.
        low = page.eval("""(() => { const g = window.__belloMap.graph, L = g.layoutAt(0.6);
            return [...L.labs.keys()].map((id) => g.scene.byId.get(id).tier); })()""")
        assert low and all(tier == "m" for tier in low), low
        # An unnamed step keeps its tooltip.
        page.eval("window.__belloMap.graph.setZoom(1); 0")
        node = _show(page, "Rerun npm test")
        box = page.rect(node)
        page.hover(box["x"], box["y"])
        page.wait_for("!document.getElementById('gTip').hidden && document.querySelector('#gTip .gTipTitle').textContent === 'Rerun npm test'",
                      message="the tooltip of a step without a name")


def test_names_follow_results_returns_and_leave_a_reviewers_compactions_quiet(browser: Browser, tmp_path: Path) -> None:
    run = RealRun(tmp_path / "names", nnfc=True)
    run.at(2).note("turn/started", {"threadId": CODER, "turn": {"id": run.turn, "status": "inProgress"}}, thread=CODER, turn=run.turn)
    run.at(4).command("pytest", output="1 failed, 3 passed in 0.2s", exit_code=1)
    run.at(6).item({"type": "commandExecution", "command": "pytest", "cwd": WORK, "status": "interrupted", "aggregatedOutput": ""})
    run.at(8).command("pytest", output="4 passed in 0.2s", took=0.3)
    run.at(9).command("pytest", output="4 passed in 0.2s", took=0.3)
    run.at(10).ready()
    run.at(11).log({"type": "completion_accept_gate_rejection", "reason": "One more check is missing"})
    run.at(13)
    run.wakes += 10
    thread = f"c0c0{run.seq + run.wakes:04d}-0000-4000-8000-000000000002"
    run.activity.review("started", "completion", wake=run.seq + run.wakes, seq=run.seq, model=REVIEW_MODEL, attempt=1, summary="review")
    run.activity.bind("completion_review", thread)
    run.thread(thread, model=REVIEW_MODEL, effort="low", role="completion_review")
    run.at(14).activity.client_event("compaction.start", {"engine": "claude-code", "thread": thread, "turn": "review-turn",
                                                          "before": 26_500, "threshold": 14_000, "trigger": "threshold"})
    run.at(16).note("thread/contextCompacted", {"threadId": thread, "previousTokens": 26_500, "freshTokens": 13_400,
                                                "effectiveThresholdTokens": 14_000, "trigger": "threshold"}, thread=thread)
    run.at(17)
    with serving(run.project, until=17) as url, opened(browser, url) as page:
        page.wait_for("window.__belloMap.graph.scene.nodes.some((n) => n.k === 'nnfc')", message="the review's compaction")
        named = page.eval("""(() => { const g = window.__belloMap.graph, L = g.layoutAt(1), t0 = g.scene.start;
            return g.scene.nodes.filter((n) => L.labs.has(n.id)).map((n) => [Math.round(n.row.t0 - t0), n.row.k, n.lane, n.words || n.label]); })()""")
        # The first failure (4 s), the first pass after it (8 s) and the last check before ready (9 s); never the
        # interrupted run (6 s), which is neither a pass nor a failure.
        assert sorted(e[0] for e in named if e[1] == "exec") == [4, 8, 9], named
        assert ["Accept gate: the coder must address one more check"] == [e[3] for e in named if e[1] == "review"], named
        assert not [e for e in named if e[1] == "nnfc"], "a reviewer's compaction has no words, even as its lane's only step"


def test_a_wait_of_minutes_takes_the_room_of_seconds_and_the_ruler_keeps_true_times(browser: Browser, tmp_path: Path) -> None:
    run = RealRun(tmp_path / "pause")
    run.at(2).note("turn/started", {"threadId": CODER, "turn": {"id": run.turn, "status": "inProgress"}}, thread=CODER, turn=run.turn)
    for second in (4, 12, 312, 320):
        run.at(second).command(f"ls part{second}", took=0.1)
    run.at(330).message("Done.")
    with serving(run.project) as url, opened(browser, url) as page:
        page.wait_for("window.__belloMap.graph.scene.nodes.length > 4", message="the steps")
        page.eval("window.__belloMap.graph.setZoom(1); 0")
        widths = page.eval("""(() => { const g = window.__belloMap.graph, L = g.L, t0 = g.scene.start;
            const x = (s) => L.X(t0 + s); return {linear: x(12) - x(4), wait: x(312) - x(12), after: x(320) - x(312)}; })()""")
        # Up to 10 s as it is (6 px per second at 100 %); 5 minutes about as much as 20 s of it.
        assert abs(widths["linear"] - 8 * 6) <= 2, widths
        assert widths["wait"] <= 20.5 * 6 + 2 and widths["wait"] < 3 * widths["linear"], widths
        assert abs(widths["after"] - 8 * 6) <= 2, widths
        # The ruler's times stay true: each tick stands where its time is.
        page.eval("(() => { const g = window.__belloMap.graph; g.setFollow(false); g.setScroll(0); g.render(true); })(); 0")
        ticks = page.eval("""(() => { const g = window.__belloMap.graph, t0 = g.scene.start;
            return [...document.querySelectorAll('#gRuler .gTick')].map((e) => { const [m, sec] = e.textContent.split(':').map(Number);
              return [m * 60 + sec, parseFloat(e.style.left), g.L.X(t0 + m * 60 + sec)]; }); })()""")
        assert len(ticks) >= 3, ticks
        assert all(abs(left - x) < 1 for _t, left, x in ticks), ticks
        assert [t for t, _l, _x in ticks] == sorted(t for t, _l, _x in ticks) and all(b[1] - a[1] >= 69 for a, b in zip(ticks, ticks[1:])), ticks


LAYOUT_OF = """((scene, opts) => window.__belloMap.layout.layout(Object.assign({lanes: [{id: 'a', top: 30, bottom: 34},
    {id: 'b', top: 30, bottom: 34}], edges: [], strands: [], times: [0], start: 0, end: null}, scene),
    Object.assign({zoom: 1, labels: true, measure: (text) => text.length * 6 + 8}, opts || {})))"""


def test_minor_steps_after_the_last_step_keep_their_place_and_a_queued_wait_stays_visible(browser: Browser, tmp_path: Path) -> None:
    """The layout on made-up scenes: minor steps (ticks) after the last major one are measured from it, so
    nothing jumps when the next one comes; a queued command keeps a visible dotted wait at every zoom."""
    project, sample = _project("legacy-pi", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for("!!(window.__belloMap && window.__belloMap.layout)", message="the page")
        ticks = page.eval(f"""(() => {{ const L = {LAYOUT_OF}({{nodes: [{{id: 'm', lane: 'a', t: 0, key: true, r: 13, label: 'start', tier: 'm'}},
            {{id: 't1', lane: 'b', t: 20, minor: true, tick: 'wcheck', r: 5}}, {{id: 't2', lane: 'b', t: 40, minor: true, tick: 'wcheck', r: 5}}]}});
            const c = window.__belloMap.layout.compress;
            return {{t1: L.pos.get('t1').x - L.pos.get('m').x, t2: L.pos.get('t2').x - L.pos.get('m').x, want1: c(20) * 6, want2: c(40) * 6}}; }})()""")
        assert abs(ticks["t1"] - ticks["want1"]) < 0.5 and abs(ticks["t2"] - ticks["want2"]) < 0.5, ticks
        for zoom in (1, 0.6, 0.3):
            gap = page.eval(f"""(() => {{ const L = {LAYOUT_OF}({{nodes: [{{id: 'b0', lane: 'a', t: 0, key: true, r: 13}}],
                strands: [{{id: 's', lane: 'a', level: 0, s: 0, q: 0, t0: 0.5, t1: 3, batch: 'b0', to: null, label: 'pytest', row: {{p: []}}}}]}},
                {{zoom: {zoom}}}); return L.X(0.5) - L.X(0); }})()""")
            assert gap >= 16 + 8, (zoom, gap)  # the strand's rise and some dotted wait


def test_scrolling_near_the_end_of_a_run_keeps_what_is_drawn(browser: Browser, tmp_path: Path) -> None:
    """The drawn window reaches the canvas's end: a small scroll there redraws nothing."""
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for("window.__belloMap.graph.scene.ended", message="the run")
        page.eval("(() => { const g = window.__belloMap.graph; g.setZoom(1); g.setFollow(true, {scroll: true}); g.render(true); })(); 0")
        page.wait_for(NEXT_FRAMES)
        kept = page.eval("""(() => { const g = window.__belloMap.graph, root = document.getElementById('gSvg');
            root.firstChild.dataset.kept = '1'; g.setScroll(g.scroll.scrollLeft - 20); g.render(false);
            return root.firstChild && root.firstChild.dataset.kept === '1'; })()""")
        assert kept, "a small scroll at the end redrew the whole graph"


def test_follow_stays_on_when_the_pages_own_scroll_arrives_late(browser: Browser, tmp_path: Path) -> None:
    """A slow frame (a big redraw, a busy or recorded browser) delivers the page's own scroll event late: that is
    no person's scroll, so Follow stays on. A scroll to another place from outside turns it off."""
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=240) as url, opened(browser, url) as page:
        page.wait_for(f"{FOLLOW}", message="following on open")
        page.eval("window.__belloMap.graph.setZoom(1.7); 0")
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
        clamped = page.eval("""(() => { const box = document.getElementById('gScroll'), canvas = document.getElementById('gCanvas');
            const ghosts = canvas.querySelector('.gGhosts'); if (ghosts) ghosts.replaceChildren();
            const before = box.scrollLeft, width = parseFloat(canvas.style.width) - (before + 50), svg = document.getElementById('gSvg');
            canvas.style.width = width + 'px';
            svg.setAttribute('width', Math.max(0, width - parseFloat(svg.style.left || '0')));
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


def test_follow_keeps_now_in_view_until_a_manual_pan_and_the_button_brings_it_back(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, until=60, speed=1) as url, opened(browser, url) as page:
        page.wait_for(f"{FOLLOW} && document.getElementById('gFollow').getAttribute('aria-pressed') === 'true'", message="following on open")
        page.eval("window.__belloMap.graph.setZoom(1.7); 0")  # wider than the view, so there is something to follow
        page.click("#replayPlay")
        page.wait_for("document.getElementById('statusText').textContent === 'Running'", message="playing")
        at_now = """(() => { const g = window.__belloMap.graph, box = document.getElementById('gScroll');
            const x = g.L.X(window.__belloMap.graph.handlers.nowSeconds()); const view = box.clientWidth - g.headWidth();
            return Math.abs(x - box.scrollLeft - view * 0.62) < 40; })()"""
        page.wait_for(at_now, timeout=15, message="now at 62 % of the view")
        box = page.rect("#gScroll")
        page.wheel(box["x"], box["y"], -400)
        page.wait_for(f"!{FOLLOW} && document.getElementById('gFollow').getAttribute('aria-pressed') === 'false'", message="a wheel turns Follow off")
        parked = page.wait_still("document.getElementById('gScroll').scrollLeft", message="the view to stay where it was put")
        page.wait_for("new Promise((d) => setTimeout(() => d(true), 1200))")
        assert abs(page.eval("document.getElementById('gScroll').scrollLeft") - parked) < 2, "it no longer follows"
        page.click("#gFollow")
        page.wait_for(f"{FOLLOW} && {at_now}", timeout=10, message="Follow brings now back")
        # Dragging pans, and turns Follow off too.
        page.drag_to(box["x"] + 200, box["y"] - 100, box["x"] + 500, box["y"] - 100)
        page.wait_for(f"!{FOLLOW}", message="a drag turns Follow off")


def test_the_stepper_marks_the_stages_and_what_comes_next_waits_ahead_of_now(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=6 * 60, speed=10) as url, opened(browser, url) as page:
        steps = "[...document.querySelectorAll('#stepper .step')].map((s) => s.querySelector('.stepLabel').textContent + (s.classList.contains('cur') ? '*' : s.classList.contains('done') ? '+' : ''))"
        page.wait_equal(steps, ["Coding*", "Review", "Adversary", "Follow-up", "Done"], message="coding is the current stage")
        page.click("#replayPlay")
        page.wait_for("document.querySelectorAll('#gCanvas .gGhost').length >= 3", message="what comes next")
        ghosts = page.eval("[...document.querySelectorAll('#gCanvas .gGhostText')].map((e) => e.textContent)")
        assert ghosts[:3] == ["Review starts when the coder says ready", "Adversary runs after the review accepts",
                              "Checker reads the adversary's report"], ghosts
        assert "Finish" in ghosts
        page.eval("document.querySelector('#replayBar [data-action=\"speed100\"]').click(); 0")
        page.wait_for("document.getElementById('statusText').textContent === 'Finished'", timeout=40, message="the end")
        page.wait_equal(steps, ["Coding+", "Review+", "Adversary+", "Follow-up+", "Done+"], message="every stage done")
        page.wait_for("document.querySelectorAll('#gCanvas .gGhost').length === 0", message="nothing comes next any more")
        stages = page.eval("[...document.querySelectorAll('#gBands .gStageName')].map((e) => e.textContent)")
        assert stages and all(stage.split(" · ")[0] in {"CODING", "REVIEW", "ADVERSARY", "FOLLOW-UP", "DONE"} for stage in stages), stages
    # A review that returned the work says so on the stepper.
    project, sample = _project("legacy-pi", tmp_path / "pi")
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_equal("(document.querySelector('#stepper .stepNote') || {}).textContent", "returned 1×", message="returned 1×")


def test_a_paused_replay_shows_what_comes_next_like_the_live_run(browser: Browser, tmp_path: Path) -> None:
    """Before the review: the dashed circles of the stages to come, staggered, without pressing Play."""
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=20) as url, opened(browser, url) as page:
        page.wait_equal("document.getElementById('statusText').textContent", "Paused", message="a paused replay")
        page.wait_for("document.querySelectorAll('#gCanvas .gGhost').length >= 4", message="what comes next")
        ghosts = page.eval("""[...document.querySelectorAll('#gCanvas .gGhost')].map((e) => [e.querySelector('.gGhostText').textContent,
            parseFloat(e.style.left)])""")
        names = [name for name, _x in ghosts]
        assert names[:3] == ["Review starts when the coder says ready", "Adversary runs after the review accepts",
                             "Checker reads the adversary's report"] and "Finish" in names, names
        xs = [x for _name, x in ghosts[:3]]
        assert xs == sorted(xs) and len(set(xs)) == 3, "staggered left to right in stage order"
        now = page.eval("window.__belloMap.graph.L.X(window.__belloMap.graph.handlers.nowSeconds())")
        assert all(x > now for _name, x in ghosts), "ahead of now"
    # After the end nothing comes next.
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for("window.__belloMap.graph.scene.ended", message="the end")
        assert page.eval("document.querySelectorAll('#gCanvas .gGhost').length") == 0


def test_smart_execution_strands_and_the_log_distillers_taper(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.eval("window.__belloMap.graph.setZoom(1); 0")  # a strand's words show from 80 %
        strands = page.eval("window.__belloMap.graph.scene.strands.map((k) => [k.id, k.taper, k.q != null, k.batch])")
        assert any(k[1] for k in strands), "a distilled log has a taper"
        assert any(k[2] for k in strands), "a command that waited for a slot has a dotted start"
        page.eval("""(() => { const g = window.__belloMap.graph, k = g.scene.strands.find((s) => s.taper);
            g.setFollow(false); g.setScroll(g.L.X(k.t1) - 400); g.render(true); })(); 0""")
        page.wait_for("!!document.querySelector('#gSvg .gTaper') && !!document.querySelector('#gLayer .gChip')", message="the taper and its chip")
        chips = page.eval("[...document.querySelectorAll('#gLayer .gChipText')].map((e) => e.textContent)")
        assert any(text.startswith("log ") and " KB → " in text for text in chips), chips
        page.eval("""(() => { const g = window.__belloMap.graph, k = g.scene.strands.find((s) => s.q != null);
            g.setScroll(g.L.X(k.s) - 300); g.render(true); })(); 0""")
        page.wait_for("!!document.querySelector('#gSvg .gStrand .queued') && [...document.querySelectorAll('#gLayer .gTiny')].some((e) => / waited \\d/.test(e.textContent))",
                      message="the dotted wait and its words")


def test_a_command_waiting_for_a_slot_is_a_dotted_strand_from_its_queue_record(browser: Browser, tmp_path: Path) -> None:
    run, items = queued_run(tmp_path / "queued")
    finish_queued_run(run, items)
    run.at(12)
    waiting = "!!document.querySelector('#gSvg .gLive path.queued') && [...document.querySelectorAll('#gLayer .gTiny.queued')].some((e) => e.textContent === 'queued')"
    # While it waits (before its own row exists): dotted from the batch to now, with "queued".
    with serving(run.project, until=7) as url, opened(browser, url) as page:
        page.wait_for(waiting, message="the waiting command")
        strand = page.eval("window.__belloMap.graph.scene.strands.filter((k) => k.waiting).map((k) => [k.level, k.batch === k.row.id])")
        assert strand == [[4, True]], strand
    # Once it ran: a strand of its batch like the others, its wait dotted and in its words.
    with serving(run.project) as url, opened(browser, url) as page:
        page.wait_for("window.__belloMap.graph.scene.ended || window.__belloMap.graph.scene.strands.length >= 5", message="the batch")
        page.wait_for("!document.querySelector('#gSvg .gLive path.queued') && !!document.querySelector('#gSvg .gStrand .queued')"
                      " && [...document.querySelectorAll('#gLayer .gTiny')].some((e) => / waited 3\\.0 s/.test(e.textContent))",
                      message="the wait, after it ran")


def test_a_compaction_glows_with_a_seconds_ring_while_it_runs_and_has_a_badge_after(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "nnfc"
    run = RealRun(project, nnfc=True)
    run.at(2).note("turn/started", {"threadId": CODER, "turn": {"id": run.turn, "status": "inProgress"}}, thread=CODER, turn=run.turn)
    run.activity.client_event("context", {"engine": "claude-code", "thread": CODER, "turn": run.turn, "prompt": 15_000})
    run.at(4).command("cat big.log", took=0.2)
    run.at(6)
    run.activity.client_event("compaction.start", {"engine": "claude-code", "thread": CODER, "turn": run.turn, "before": 15_100,
                                                   "projected": 15_300, "threshold": 14_000, "trigger": "threshold"})
    with serving(project, live=True) as url, opened(browser, url) as page:
        node = _show(page, "Compress context with NNFC")
        page.wait_for(f"document.querySelector({_js(node)}).classList.contains('compressing')"
                      f" && !!document.querySelector({_js(node)} + ' .gGlow') && !!document.querySelector({_js(node)} + ' .gRing')",
                      message="the glow and the ring")
        assert "compressing its context" in page.eval("document.querySelector(\"#gHeads .gHead[data-lane='coder']\").textContent")
        assert page.eval("document.querySelector(\"#gHeads .gHead[data-lane='coder'] .gGauge\").classList.contains('compressing')")
        run.at(14).note("thread/contextCompacted", {"threadId": CODER, "previousTokens": 15_100, "freshTokens": 4_200, "summarizedRounds": 3,
                                                    "retainedRounds": 1, "effectiveThresholdTokens": 14_000, "trigger": "threshold"}, thread=CODER)
        page.wait_for(f"!!document.querySelector({_js(node)} + ' .gBadge') && !document.querySelector({_js(node)} + ' .gGlow')",
                      timeout=10, message="the badge after it")
        page.wait_for("[...document.querySelectorAll('#gLayer .gLabel')].some((e) => e.textContent === '15.1k → 4.2k')",
                      message="the label says what it did, short")


def test_the_compaction_ring_spins_and_counts_its_seconds_in_text(browser: Browser, tmp_path: Path) -> None:
    """No engine reports progress: an arc that spins and the seconds as text, never a fill (GRAPH-DESIGN.md)."""
    project = tmp_path / "ring"
    run = RealRun(project, nnfc=True)
    run.at(2).note("turn/started", {"threadId": CODER, "turn": {"id": run.turn, "status": "inProgress"}}, thread=CODER, turn=run.turn)
    run.at(4).command("cat big.log", took=0.2)
    run.at(6)
    run.activity.client_event("compaction.start", {"engine": "claude-code", "thread": CODER, "turn": run.turn, "before": 15_100,
                                                   "projected": 15_300, "threshold": 14_000, "trigger": "threshold"})
    run.at(40).note("thread/contextCompacted", {"threadId": CODER, "previousTokens": 15_100, "freshTokens": 4_200, "summarizedRounds": 3,
                                                "retainedRounds": 1, "effectiveThresholdTokens": 14_000, "trigger": "threshold"}, thread=CODER)
    ring = "document.querySelector('#gLayer .gNode.compressing .gRing')"
    seconds = "document.querySelector('#gLayer .gNode.compressing .gRingText')"
    counted = f"(() => {{ const t = {seconds}; const m = t && /^(\\d+) s$/.exec(t.textContent); return m ? +m[1] : -1; }})()"
    with serving(project, until=9, speed=4) as url, opened(browser, url) as page:
        page.wait_for(f"!!{ring} && !!{seconds}", message="the ring and its seconds")
        assert page.eval(counted) == 3, page.eval(f"{seconds}.textContent")
        style = page.eval(f"(() => {{ const s = getComputedStyle({ring}); return [s.backgroundImage, s.animationName]; }})()")
        assert "conic" not in style[0] and "gradient" not in style[0], style
        assert style[1] == "gSpin", "the arc spins"
        assert page.eval(f"{seconds}.getBoundingClientRect().width") > 0, "the seconds are visible text, not a title"
        page.click("#replayPlay")
        page.wait_for(f"{counted} >= 6", timeout=10, message="the seconds count while it runs")
        # Reduced motion: the arc stands still, the seconds still count.
        page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": "reduce"}])
        try:
            page.wait_for(f"getComputedStyle({ring}).animationName === 'none'", message="no spin with reduced motion")
            before = page.eval(counted)
            page.wait_for(f"{counted} > {before}", timeout=10, message="the seconds still count")
        finally:
            page.call("Emulation.setEmulatedMedia", features=[])
        page.wait_for(f"!{ring} && !!document.querySelector('#gLayer .gBadge')", timeout=20, message="the badge after it")


def test_triage_ticks_wake_checks_and_the_switches_that_hide_them(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "ticks"
    run = RealRun(project)
    run.at(2).note("turn/started", {"threadId": CODER, "turn": {"id": run.turn, "status": "inProgress"}}, thread=CODER, turn=run.turn)
    run.at(4).command("python3 -m unittest", output="Ran 4 tests in 0.1s\n\nOK", took=0.2)
    run.trace(run.seq, command="python3 -m unittest", files=[], lines=0, additions=0, deletions=0)
    run.at(6).command("ls", took=0.1)
    run.trace(run.seq, command="ls", files=[], lines=0, additions=0, deletions=0)
    run.at(8).ready()
    run.at(9)
    run.completion_review("accept")
    run.at(12).finish("complete", "accepted by completion_review: done", accepted=True)
    with serving(project) as url, opened(browser, url) as page:
        ticks = "document.querySelectorAll('#gLayer .gNode.tick.wcheck').length"
        page.eval("(() => { const g = window.__belloMap.graph; g.setZoom('fit'); })(); 0")
        page.wait_for(f"{ticks} === 2", message="two wake checks on the runtime lane")
        page.click("#railSettings")
        page.wait_for("!document.getElementById('settingsPop').hidden", message="the settings")
        page.click("#settingsPop [data-key='ticks'] input")
        page.wait_for(f"{ticks} === 0", message="the switch hides the wake checks")
        page.click("#settingsPop [data-key='small'] input")
        page.wait_for("document.querySelectorAll('#gLayer .gNode.dot').length === 0", message="no small actions")
        page.click("#settingsPop [data-key='labels'] input")
        page.wait_for("document.querySelectorAll('#gLayer .gLabel').length === 0", message="no step names")
    project, sample = _project("activity-story", tmp_path / "story")
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        facts = page.eval("""(() => { const s = window.__belloMap.graph.scene; const t = s.nodes.filter((n) => n.lane === 'triage');
            return {ticks: t.filter((n) => n.tick).length, esc: t.filter((n) => n.tick === 'esc').length,
              escLabel: t.filter((n) => n.tick === 'esc' && n.key && n.label).length,
              edge: s.edges.some((e) => e.kind === 'escalate')}; })()""")
        assert facts == {"ticks": 4, "esc": 1, "escLabel": 1, "edge": True}, facts
        page.wait_for("document.querySelector(\"#gHeads .gHead[data-lane='triage']\").textContent.includes('4 checks · 1 wake')",
                      message="the triage head counts its checks")


def test_a_closed_subagents_lane_folds_when_many_agents_do_not_fit(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url, height=700) as page:
        page.wait_for("window.__belloMap.graph.scene.lanes.filter((l) => l.collapsed).length >= 5", message="folded lanes")
        lane = page.eval("window.__belloMap.graph.scene.lanes.find((l) => l.collapsed).id")
        page.eval(f"(() => {{ const g = window.__belloMap.graph; document.getElementById('gScroll').scrollTop = g.L.laneY[{_js(lane)}] - 200; }})(); 0")
        page.click(f"#gHeads .gHead[data-lane={_js(lane)}]")
        page.wait_for(f"!window.__belloMap.graph.scene.laneById.get({_js(lane)}).collapsed", message="a click opens the lane")
        page.click(f"#gHeads .gHead[data-lane={_js(lane)}]")
        page.wait_for(f"window.__belloMap.graph.scene.laneById.get({_js(lane)}).collapsed", message="a second click folds it")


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


def _layout_problems(geo: dict) -> list:
    problems: list = []
    xs, times = geo["xs"], geo["T"]
    if any(xs[i] < xs[i - 1] - 1e-6 for i in range(1, len(xs))) or any(times[i] <= times[i - 1] for i in range(1, len(times))):
        problems.append("time is not monotonic")
    nodes = sorted(geo["nodes"], key=lambda n: n["t"])
    for before, after in zip(nodes, nodes[1:]):
        if after["t"] > before["t"] and after["x"] < before["x"] - 1e-6:
            problems.append(("a later step stands left of an earlier one", before["id"], after["id"]))
    labels = geo["labels"]
    for a in labels:
        if a["x1"] - a["x0"] > 130.5 or a["y1"] - a["y0"] > 3 * 15 + 2.5:
            problems.append(("a name wider than 130 px or longer than 3 lines", a["id"]))
    for i, a in enumerate(labels):
        for b in labels[i + 1:]:
            if _overlap(a, b):
                problems.append(("label over label", a["id"], b["id"]))
        for n in geo["nodes"]:
            if n["id"] == a["id"]:
                continue
            half = 4 if n["tick"] else n["r"]
            if _overlap(a, {"x0": n["x"] - half, "x1": n["x"] + half, "y0": n["y"] - n["r"], "y1": n["y"] + n["r"]}):
                problems.append(("label over node", a["id"], n["id"]))
        for k in geo["strands"]:
            if _overlap(a, {"x0": k["x0"], "x1": k["x1"], "y0": k["y"] - 1, "y1": k["y"] + 1}):
                problems.append(("label over strand", a["id"], k["id"]))
            # The strand's small words and the log distiller's chip.
            problems.extend(("label over a strand's words" if box.get("words") else "label over a distiller chip", a["id"], k["id"])
                            for box in k["boxes"] if _overlap(a, box))
    # A strand's rise does not cross another strand's words or chip.
    for k in geo["strands"]:
        x, top, bottom = k["rise"]
        for other in geo["strands"]:
            if other["id"] == k["id"]:
                continue
            problems.extend(("a strand's rise through another's words", k["id"], other["id"]) for box in other["boxes"]
                            if box["x0"] + 0.5 < x < box["x1"] - 0.5 and box["y0"] < bottom and top < box["y1"])
    # Steps of different agents at the same moment share one x.
    by_time: dict[float, set] = {}
    for n in geo["nodes"]:
        by_time.setdefault(round(n["t"], 3), set()).add(round(n["x"], 3))
    problems.extend(("same moment, different x", t, sorted(x)) for t, x in by_time.items() if len(x) > 1)
    return problems


def test_the_layout_keeps_time_monotonic_aligned_and_labels_clear_on_every_run(browser: Browser, tmp_path: Path) -> None:
    """At zoom 1 and 1.3: no label over another label, a node or a strand; time monotonic; parallel work aligned.

    Without labels (60 %), only the compression rules place steps: two steps of different agents a
    few milliseconds apart stand within 2 px of each other."""

    checked = []
    for name, project, sample in _layout_runs(tmp_path):
        with serving(project, sample=sample) as url, opened(browser, url) as page:
            page.wait_for("window.__belloMap.model.rows.length > 0 && window.__belloMap.graph.scene.nodes.length > 0", timeout=30,
                          message=f"{name} loaded")
            for zoom in (1, 1.3):
                geo = page.eval(f"window.__belloMap.geometry({zoom})")
                assert geo["withLabels"], name
                problems = _layout_problems(geo)
                assert problems == [], (name, zoom, problems[:8])
            # Alignment by the compression rules alone: no names at all (the milestones keep theirs below 80 %).
            plain = page.eval("window.__belloMap.geometry(0.6, {labels: false})")
            assert not plain["withLabels"] and not plain["labels"]
            nodes = sorted(plain["nodes"], key=lambda n: n["t"])
            for a, b in zip(nodes, nodes[1:]):
                if a["lane"] != b["lane"] and 0 <= b["t"] - a["t"] <= 0.005 and not a["free"] and not b["free"]:
                    # Only a lane's own spacing (30 px between key steps) or an edge's rule (its target 26 px right of its
                    # source) may set them apart, both scaled by the zoom.
                    assert abs(b["x"] - a["x"]) <= 2.0 + 30 * 0.6, (name, a["id"], b["id"], a["x"], b["x"])
            checked.append(name)
    assert {"activity-story", "fanout", "legacy-codex"} <= set(checked)


# --------------------------------------------------------------------------------------------- settings

SETTINGS_COOKIE = ("(() => { const c = document.cookie.split(';').map((s) => s.trim()).find((s) => s.startsWith('bello_map_settings='));"
                   " return c ? decodeURIComponent(c.slice(19)) : null; })()")
COOKIE_NOTE = ("Kept in this browser in a cookie for 127.0.0.1, so every map you open with bello ui finds them again, "
               "whatever its port. The map server ignores it.")


def test_settings_show_four_graph_switches_change_the_graph_and_persist(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.click("#railSettings")
        page.wait_for("!document.getElementById('settingsPop').hidden && document.getElementById('railSettings').getAttribute('aria-expanded') === 'true'",
                      message="the settings next to the gear")
        names = page.eval("[...document.querySelectorAll('#settingsPop .setName')].map((e) => e.textContent)")
        assert names == ["Step names", "Small actions", "Wake checks", "Coming next", "Model descriptions", "Terminal", "Time"], names
        assert page.eval("document.querySelector('#settingsPop .setTitle').textContent") == "Show on the graph"
        note = page.eval("document.querySelector('#settingsPop .setNote').textContent")
        assert note == COOKIE_NOTE, note
        labels = "document.querySelectorAll('#gLayer .gLabel').length"
        page.wait_for(f"{labels} > 0", message="step names on by default")
        page.click("#settingsPop [data-key='labels'] input")
        page.click("#settingsPop [data-key='ghosts'] input")
        page.click("#settingsPop [data-key='time'] input[value='clock']")
        page.wait_for(f"{labels} === 0", message="no step names")
        page.wait_for("/^\\d\\d:\\d\\d:\\d\\d$/.test(document.querySelector('#gRuler .gTick').textContent)", message="clock times on the ruler")
        page.key("Escape")
        page.wait_for("document.getElementById('settingsPop').hidden", message="Escape closes the settings")
        _reload(page)
        page.wait_for(f"{labels} === 0", message="kept after a reload")
        stored = json.loads(page.eval(SETTINGS_COOKIE))
        assert stored == {"labels": False, "small": True, "ticks": True, "ghosts": False, "terminal": True, "narration": True, "time": "clock"}
        assert page.eval("localStorage.getItem('bello.runMap.settings.v1')") is None
        page.click("#railSettings")
        page.click("#settingsPop [data-key='terminal'] input")
        page.wait_for("document.getElementById('term').hidden", message="the terminal hidden")
        # Bad stored values fall back to the defaults.
        page.eval("document.cookie = 'bello_map_settings=' + encodeURIComponent(JSON.stringify({labels: 'yes', time: 'huge',"
                  " terminal: false, narration: 'off', evil: '<img>'})) + '; Path=/; SameSite=Strict'; 0")
        _reload(page)
        page.wait_equal("JSON.stringify(window.__belloMap.settings.values)",
                        json.dumps({"labels": True, "small": True, "ticks": True, "ghosts": True, "terminal": False,
                                    "narration": True, "time": "elapsed"}, separators=(",", ":")),
                        message="known values kept, unknown ones back to the default")


def test_settings_are_found_again_by_a_map_on_another_port(browser: Browser, tmp_path: Path) -> None:
    """`bello ui` picks a new port on each start: the cookie is shared by every port on 127.0.0.1."""

    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        first_port = page.eval("location.port")
        page.click("#railSettings")
        page.click("#settingsPop [data-key='labels'] input")
        page.click("#settingsPop [data-key='narration'] input")
        page.wait_for("document.querySelectorAll('#gLayer .gLabel').length === 0", message="no step names")
    with serving(project, sample=sample) as url, opened(browser, url, keep_cookies=True) as page:
        assert page.eval("location.port") != first_port
        page.wait_for("document.querySelectorAll('#gLayer .gLabel').length === 0", message="the other map keeps the setting")
        assert page.eval("window.__belloMap.settings.values.narration") is False
        assert page.eval("window.__belloMap.settings.where") == "cookie"
    # An older page kept them in localStorage: they move to the cookie once.
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.eval("localStorage.setItem('bello.runMap.settings.v1', JSON.stringify({labels: false, time: 'clock'})); 0")
        _reload(page)
        page.wait_for("document.querySelectorAll('#gLayer .gLabel').length === 0", message="kept from localStorage")
        assert json.loads(page.eval(SETTINGS_COOKIE))["time"] == "clock"


def test_without_cookies_the_settings_stay_in_local_storage_for_this_address(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    script = browser.call("Page.addScriptToEvaluateOnNewDocument", source=(
        "Object.defineProperty(Document.prototype, 'cookie', {configurable: true, get() { return ''; }, set(value) {}});"))
    try:
        with serving(project, sample=sample) as url, opened(browser, url) as page:
            page.click("#railSettings")
            port = page.eval("location.port")
            page.click("#settingsPop [data-key='labels'] input")
            page.wait_equal("document.querySelector('#settingsPop .setNote').textContent",
                            "Kept in this browser for this address only (cookies are off). bello ui picks a new port on each start: "
                            f"start it with --port {port} to find them again.", message="the localStorage note")
            assert json.loads(page.eval("localStorage.getItem('bello.runMap.settings.v1')"))["labels"] is False
    finally:
        browser.call("Page.removeScriptToEvaluateOnNewDocument", identifier=script["identifier"])


def test_the_page_works_where_the_browser_keeps_no_storage(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    script = browser.call("Page.addScriptToEvaluateOnNewDocument", source=(
        "Object.defineProperty(window, 'localStorage', {configurable: true, get() { throw new DOMException('denied', 'SecurityError'); }});"
        "Object.defineProperty(Document.prototype, 'cookie', {configurable: true, get() { return ''; }, set(value) {}});"))
    try:
        with serving(project, sample=sample) as url, opened(browser, url) as page:
            page.click("#railSettings")
            page.wait_equal("document.querySelector('#settingsPop .setNote').textContent",
                            "This browser does not keep them: they last until the page is closed.", message="the note without storage")
            page.click("#settingsPop [data-key='labels'] input")
            page.wait_for("document.querySelectorAll('#gLayer .gLabel').length === 0", message="the setting works for this page")
    finally:
        browser.call("Page.removeScriptToEvaluateOnNewDocument", identifier=script["identifier"])


def test_two_maps_open_at_once_keep_each_others_settings(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        result = page.wait_for("""import('/static/settings.js').then(({ Settings }) => {
            const a = new Settings(), b = new Settings();   // two pages, each with its own copy
            a.set('narration', false);
            b.set('labels', false);
            return JSON.stringify(new Settings().values); })""", message="two pages' settings")
        values = json.loads(result)
        assert values["narration"] is False and values["labels"] is False


# --------------------------------------------------------------------------------------------- the terminal

def test_a_terminal_line_selects_its_step_and_brings_its_node_into_view(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url, height=760) as page:
        page.wait_equal("document.getElementById('termSize').textContent", "Show all", message="three lines first")
        line = _line_for(page, "Fetch spec.example.org")
        page.wait_equal("document.getElementById('termSize').textContent", "Show less", message="Show all opened it")
        fetch = page.eval("window.__belloMap.findNode('Fetch spec.example.org')")
        line_text = page.eval(f"document.querySelector({_js(line)}).textContent")
        assert line_text.startswith("02:30") and "Sub 1" in line_text and "Fetch spec.example.org" in line_text, line_text
        tip = page.eval(f"document.querySelector({_js(line)}).title")
        assert tip.startswith("Subagent 1 (Survey how common Markdown renderers") and tip.endswith(": Fetch spec.example.org"), tip
        assert page.eval(f"document.querySelector({_js(line)} + ' .tlIcon svg') !== null")
        page.eval("(() => { const g = window.__belloMap.graph; g.setFollow(false); g.setScroll(0); g.render(true); })(); 0")
        page.eval(MARK_PANEL)
        page.click(line)
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && {PANEL_TITLE} === 'Fetch spec.example.org'", message="the action's details")
        node = page.eval(f"window.__belloMap.graph.nodeForRow({_js(fetch)})")
        page.wait_for(f"{SELECTED} === {_js(fetch)} && !!document.querySelector('#gLayer .gNode.sel[data-nid=' + {_js(json.dumps(node))} + ']')",
                      message="its node selected on the graph")
        page.wait_for(f"""(() => {{ const n = document.querySelector('#gLayer .gNode[data-nid=' + {_js(json.dumps(node))} + ']');
            if (!n) return false; const r = n.getBoundingClientRect(), b = document.getElementById('gScroll').getBoundingClientRect();
            return r.left >= b.left + 190 && r.right <= b.right && r.top >= b.top && r.bottom <= b.bottom; }})()""",
                      message="the graph scrolled to the node")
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
        page.key("Enter")
        page.wait_for(f"document.getElementById('termCount').textContent === '1 of 2' && {PANEL_TITLE} === 'Run npm test'", message="the first match")
        page.key("Enter")
        page.wait_for(f"document.getElementById('termCount').textContent === '2 of 2' && {PANEL_TITLE} === 'Rerun npm test'", message="the second")
        page.click("#termSearch")
        page.key("Escape")
        page.wait_for("document.getElementById('termSearch').value === ''", message="Escape to clear the search")
        page.click("#termSize")
        page.wait_for("document.getElementById('term').dataset.state === 'normal' && document.getElementById('termBody').clientHeight === 72",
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
        node = _show(page, "Result from Subagent 7")
        page.click(node)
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
        # Nothing of the run's text reaches the graph as markup either.
        assert page.eval("document.querySelectorAll('#gCanvas script, #gCanvas img, #gCanvas iframe').length") == 0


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


def test_the_graph_scrolls_on_a_phone_with_small_lane_heads_and_the_panel_opens_full_screen(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url, width=390, height=844) as page:
        page.wait_for("document.documentElement.scrollWidth <= innerWidth", message="no sideways scroll of the page itself")
        rail = page.eval("(() => { const b = document.getElementById('rail').getBoundingClientRect(); return {top: b.top, w: b.width}; })()")
        assert rail["top"] >= 844 - 60 and rail["w"] == 390, "the rail is a bottom bar on a phone"
        assert page.eval("document.getElementById('gHeads').getBoundingClientRect().width") == 64
        assert page.eval("[...document.querySelectorAll('#gHeads .gHeadText')].length") == 0, "only a dot and a tag"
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
        for words in ("How to read the graph", "Working", "Waiting for someone else", "NNFC", "Log distiller", "Smart Execution",
                      "Cheap triage", "Coming next"):
            assert words in text, words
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


def test_long_model_names_and_titles_wrap_inside_the_panel(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "long"
    write_run(project)
    keys = NS.keys(project)
    subs = NS.agents(project)
    NS.write(project, NS.record(agents=[{"key": subs["Subagent 1"], "name": "Tableformatteredgecasereviewer"},
                                        {"key": subs["Subagent 2"], "name": "Columnwidthandalignmentrules"}],
                                steps=[{"key": keys["Subagent 1 starts"]["key"], "title": "Startofthereviewerforedgecasesandotherthings",
                                        "summary": "It starts."}]))
    with serving(project) as url, opened(browser, url) as page:
        page.eval(MARK_PANEL)
        page.click(_show(page, "Spawn 2 subagents"))
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && !!document.querySelector('#panel .cardLabel')", message="the spawn panel")
        page.wait_for(NEXT_FRAMES)
        assert page.eval("(() => { const p = document.getElementById('panel'); return p.scrollWidth <= p.clientWidth + 1; })()"), \
            "nothing widens the panel"
        assert page.eval("[...document.querySelectorAll('#panel .ptag')].every((t) => t.getBoundingClientRect().height < 24)"), \
            "the Sub N tags stay on one line"
        # A long described name wraps in its lane head instead of pushing the graph.
        assert page.eval("document.getElementById('gHeads').getBoundingClientRect().width") == 196


# --------------------------------------------------------------------------------------------- run states

def _stopped(project: Path, pid: int) -> None:
    state = project / ".supervisor"
    config = json.loads((state / "config.json").read_text())
    (state / "config.json").write_text(_js({**config, "status": "running"}))
    lines = (state / "activity.jsonl").read_text().splitlines(keepends=True)
    meta = json.loads(lines[0])
    assert meta["kind"] == "run.meta"
    (state / "activity.jsonl").write_text(_js({**meta, "pid": pid}) + "\n" + "".join(lines[1:]))


def test_a_run_whose_controller_is_gone_reads_as_stopped(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "stopped"
    write_run(project)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    _stopped(project, gone.pid)
    with serving(project, live=True) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('statusText').textContent === 'Stopped'", message="the stopped status")

        def drawn_as_stopped() -> None:
            assert page.eval("document.querySelectorAll('#gCanvas .gCursor, #gLayer .gPulse, #gSvg .gFlow').length") == 0, "nothing moves"
            assert page.eval("document.querySelectorAll('#gCanvas .gGhost').length") == 0, "nothing comes next"
            assert "Stopped: the controller of this run is not running" in page.eval("window.__belloMap.term.lines().map((l) => l.note || '').join(' ')")

        page.until(drawn_as_stopped, message="the header, the graph and the terminal drawn as stopped")
        page.click("#gHeads .gHead[data-lane='coder']")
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
            assert page.eval("document.querySelectorAll('#gCanvas .gCursor, #gLayer .gPulse').length") == 0
            assert "The recording ends here" in page.eval("window.__belloMap.term.lines().map((l) => l.note || '').join(' ')")

        page.until(drawn_as_ended, message="the graph and the terminal drawn as ended")
        # It ends at its last record: the ruler runs to there and the view opens on it, like a finished run.
        page.wait_for("window.__belloMap.graph.scene.ended && window.__belloMap.graph.scene.end === window.__belloMap.model.run.replay.t",
                      message="the scene ends at the recording's end")
        page.wait_for("document.querySelectorAll('#gRuler .gTick').length > 0", message="a ruler")
        _assert_end_in_view(page)


def _assert_end_in_view(page: Browser) -> None:
    """The run's last vertex and its words are in the view, and the last stage band reaches past it."""
    page.wait_for("""(() => { const g = window.__belloMap.graph, box = document.getElementById('gScroll');
        const view = box.clientWidth - g.headWidth(), x = g.L.xEnd - box.scrollLeft;
        return x > 0 && x < view && g.L.xRight - box.scrollLeft <= view; })()""", message="the end in view")
    page.wait_for("""(() => { const g = window.__belloMap.graph, bands = [...document.querySelectorAll('#gBands .gStage')];
        return bands.length > 0 && bands.some((b) => parseFloat(b.style.left) + parseFloat(b.style.width) >= g.L.xEnd); })()""",
                  message="the last stage band reaches the end vertex")


def test_a_finished_run_opens_with_its_end_vertex_and_its_words_in_view(browser: Browser, tmp_path: Path) -> None:
    for kind in ("activity-story", "fanout", "legacy-pi"):
        project, sample = _project(kind, tmp_path / kind)
        with serving(project, sample=sample) as url, opened(browser, url) as page:
            page.wait_for("window.__belloMap.graph.scene.ended && window.__belloMap.graph.scene.nodes.length > 0", message=f"{kind} ended")
            _assert_end_in_view(page)


def test_the_end_stays_in_view_when_the_window_changes_size(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for("window.__belloMap.graph.scene.ended && window.__belloMap.graph.scene.nodes.length > 0", message="ended")
        _assert_end_in_view(page)
        following = page.eval(FOLLOW)
        page.size(390, 844)
        _assert_end_in_view(page)
        assert page.eval(FOLLOW) == following, "a resize is not a pan"


def test_a_controller_that_dies_while_the_page_is_open_reads_as_stopped(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "dies"
    write_run(project)
    alive = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        _stopped(project, alive.pid)
        with serving(project, live=True) as url, opened(browser, url) as page:
            page.wait_for("document.getElementById('statusText').textContent === 'Running'", message="a live run")
            page.wait_for("document.querySelectorAll('#gCanvas .gGhost').length > 0", message="what comes next while it runs")
            alive.kill()
            alive.wait()
            page.wait_for("document.getElementById('statusText').textContent === 'Stopped'", timeout=15, message="stopped once the controller is gone")
            page.wait_for("document.querySelectorAll('#gCanvas .gGhost').length === 0", message="nothing comes next once it stopped")
            page.wait_for("window.__belloMap.term.lines().some((l) => (l.note || '').startsWith('Stopped:'))", message="the terminal's stop note")
            page.wait_for("document.querySelectorAll('#gCanvas .gCursor, #gLayer .gPulse').length === 0", message="nothing moves")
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


def test_the_findings_checker_has_a_lane_of_its_own_with_the_report_and_delivery_edges(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    # While the checker works (the story's 27:51-28:06), its lane works and the coder waits for it.
    with serving(project, sample=sample, until=27 * 60 + 58) as url, opened(browser, url) as page:
        page.wait_for("window.__belloMap.model.now.checker !== undefined", message="the checker checking")
        page.wait_for("document.querySelector(\"#gHeads .gHead[data-lane='checker']\").textContent.includes('working')",
                      message="the checker's head says it works")
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        facts = page.eval("""(() => { const s = window.__belloMap.graph.scene;
            const verdict = s.nodes.find((n) => n.lane === 'checker' && n.key);
            const adversary = s.nodes.find((n) => n.lane === 'adversary' && n.key);
            return {verdict: !!verdict && verdict.shape, report: s.edges.filter((e) => e.kind === 'report').map((e) => [s.byId.get(e.from).lane, s.byId.get(e.to).lane]),
              deliver: s.edges.filter((e) => e.kind === 'deliver').map((e) => [s.byId.get(e.from).lane, s.byId.get(e.to).lane]),
              adversary: !!adversary && adversary.shape}; })()""")
        assert facts["verdict"] == "diamond-sm" and facts["adversary"] == "diamond", facts
        assert facts["report"] == [["adversary", "checker"]] and facts["deliver"] == [["checker", "coder"]], facts
        node = _show(page, "Findings checked: 2 findings kept")
        page.wait_for("[...document.querySelectorAll('#gSvg .gEdge[data-kind=\"deliver\"] path')].some((p) => p.getAttribute('stroke') === '#F7A6B5')"
                      " && [...document.querySelectorAll('#gSvg .gEdge[data-kind=\"report\"] path')].some((p) => p.getAttribute('stroke') === '#FF7A8C' && !p.getAttribute('stroke-dasharray'))",
                      message="the pink delivery and the solid report edge")
        assert node


def test_nodes_and_lines_are_one_tab_stop_each_and_keep_the_keyboard(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url, height=700) as page:
        assert page.eval("document.querySelectorAll('#gLayer .gNode[tabindex=\"0\"]').length") == 1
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


def test_descriptions_name_the_steps_the_subagents_and_the_task_and_a_setting_hides_them(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    _describe_story(project, sample=sample)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.eval("window.__narrXss = undefined; 0")
        page.wait_equal("document.getElementById('taskTitle').textContent", "Markdown table formatter", message="the short task title")
        assert page.eval("document.getElementById('taskTitle').title") == (
            "The task and this run's settings: Build a Markdown table formatter")
        assert page.eval("document.title") == "Markdown table formatter · Bello run graph"
        # Names on the graph: the described key step, a subagent's outcome under the describer's name, a dropped
        # description. A subagent's start carries no name: its lane head says who it is.
        page.eval("window.__belloMap.graph.setZoom(1); 0")
        labels = "[...document.querySelectorAll('#gLayer .gLabel')].map((e) => e.textContent)"
        for title, label in (("First test run fails two checks", "First test run fails two checks"),
                             ("Renderer survey comes back", "Renderer survey comes back"),
                             ("Spawn 2 subagents", "Spawn 2 subagents"),
                             ("Result from Width rules", "Result from Width rules")):
            _show(page, title)
            page.wait_for(f"{labels}.includes({_js(label)})", message=f"the label {label!r}")
        start = _show(page, "Width rules starts")
        assert not page.eval(f"!!document.querySelector('#gLayer .gLabel[data-nid=' + JSON.stringify(document.querySelector({_js(start)}).dataset.nid) + ']')")
        assert page.eval(f"{labels}.every((t) => !/Subagent \\d/.test(t))"), "the describer's names on the graph"
        assert page.eval("[...document.querySelectorAll('#gHeads .gHeadText')].map((e) => e.textContent)").count("Renderer survey") == 1
        # Run data is text on the graph: no element came from a description.
        assert page.eval("document.querySelectorAll('#gCanvas b, #gCanvas img').length === 0 && window.__narrXss === undefined")
        # The terminal: the key step's line shows the description's title, a small action keeps Bello's.
        line = _line_for(page, "First test run fails two checks")
        assert "First test run fails two checks" in page.eval(f"document.querySelector({_js(line)}).textContent")
        fetch = _line_for(page, "Fetch spec.example.org")
        text = page.eval(f"document.querySelector({_js(fetch)}).textContent")
        assert "Fetch spec.example.org" in text and "Spec page fetched" not in text and "Sub 1" in text, text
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
        _show(page, "Run npm test")
        page.wait_for(f"{labels}.includes('Run npm test')", message="Bello's own title again")
        _show(page, "Result from Subagent 2")
        page.wait_for(f"{labels}.includes('Result from Subagent 2')", message="Bello's subagent names again")


def test_a_description_that_arrives_live_changes_the_label_and_the_open_panel(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "live"
    write_run(project)
    keys = NS.keys(project)
    with serving(project, live=True) as url, opened(browser, url) as page:
        page.eval("window.__belloMap.graph.setZoom(1); 0")  # the first failure carries its name from 80 %
        node = _show(page, "Run npm test")
        nid = page.eval(f"document.querySelector({_js(node)}).dataset.nid")
        page.eval(MARK_PANEL)
        page.click(node)
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && {PANEL_TITLE} === 'Run npm test'", message="the panel")
        page.eval("document.querySelector('#panel .jobCmd').dataset.kept = '1'; 0")
        lane_and_time = f"(() => {{ const n = window.__belloMap.graph.scene.byId.get({_js(nid)}); return [n.lane, n.t]; }})()"
        before = page.eval(lane_and_time)
        NS.write(project, NS.record(steps=[{"key": keys["Run npm test"]["key"], "title": "First test run fails two checks",
                                            "summary": "The coder ran npm test. Two of eight checks failed."}],
                                    task="Markdown table formatter"))
        page.wait_for(f"!!document.querySelector('#gLayer .gLabel[data-nid=' + {_js(json.dumps(nid))} + ']')"
                      f" && document.querySelector('#gLayer .gLabel[data-nid=' + {_js(json.dumps(nid))} + ']').textContent === 'First test run fails two checks'",
                      timeout=10, message="the new label")
        page.wait_for(f"{PANEL_TITLE} === 'First test run fails two checks'", message="the open panel's title")
        assert page.eval(lane_and_time) == before, "the step keeps its lane and its moment"
        assert page.eval("document.querySelector('#panel .jobCmd').dataset.kept === '1'"), "the panel was patched, not redrawn"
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
    labels = "[...document.querySelectorAll('#gLayer .gLabel')].map((e) => e.textContent)"
    task = "document.getElementById('taskTitle').textContent"
    for until, title in ((780, "Run npm test"), (830, "First test run fails two checks")):
        with serving(project, until=until) as url, opened(browser, url) as page:
            page.wait_equal("document.getElementById('statusText').textContent", "Paused", message=f"paused at {until} s")
            page.eval("window.__belloMap.graph.setZoom(1); 0")
            _show(page, title)
            page.wait_for(f"{labels}.includes({_js(title)})", message=f"the step's title at {until} s")
            assert page.eval(f"{labels}.includes({_js('First test run fails two checks' if until < 800 else 'Run npm test')})") is False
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
        head = "document.querySelector('#gHeads .gHead[data-lane=\"' + " + _js(subs["Subagent 2"]) + " + '\"]')"
        page.wait_for(f"{head}.textContent.includes('Width rules')", message="the new name on its lane head")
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
