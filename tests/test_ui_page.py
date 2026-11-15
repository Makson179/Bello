"""The run-map page in a real headless browser.

Each test serves a scripted run with the real engine and server, opens the
page in Chrome or Chromium over the DevTools protocol and drives it with real
mouse, wheel, touch and key events. Any JavaScript exception, unhandled
rejection, console error or CSP violation fails the test. Without an installed
Chrome, Chromium or Edge the tests are skipped (``BELLO_TEST_CHROME`` points
at a browser explicitly).
"""
from __future__ import annotations

import contextlib
import json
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
from tests.support.activity_story import write_run
from tests.support.browser import Browser, find_browser
from tests.support.scripted_runs import write

CHROME = find_browser()
pytestmark = pytest.mark.skipif(CHROME is None, reason="no Chrome, Chromium or Edge installed")

PANEL_TITLE = "((document.querySelector('#panel h2') || {}).textContent || '')"
FOLLOW = "document.getElementById('followBtn').getAttribute('aria-pressed')"


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    assert CHROME is not None
    with Browser(CHROME) as instance:
        yield instance


@contextlib.contextmanager
def serving(project: Path, *, sample: bool = False, until: float | None = None, live: bool = False) -> Iterator[str]:
    files = RunFiles.for_project(project)
    replay = None if live else ReplayReader(files, speed=0, until=until)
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


@contextlib.contextmanager
def opened(browser: Browser, url: str, *, width: int = 1440, height: int = 900) -> Iterator[Browser]:
    browser.errors.clear()
    browser.size(width, height)
    # Until the new page has replaced the old one, every check would read the old one.
    browser.eval("window.__belloStale = true; 0")
    browser.goto(url)
    browser.wait_for("!window.__belloStale && window.__belloMap && document.querySelectorAll('#treeInner .row').length > 0",
                     timeout=15, message="the first rows")
    # The panel and the chips render on the first model update.
    browser.wait_for("document.querySelectorAll('#chips .chip').length > 0", message="the agent chips")
    yield browser
    browser.pump()
    assert browser.errors == [], "the page reported errors"


def _chips(browser: Browser) -> list[str]:
    return browser.eval("[...document.querySelectorAll('#chips .chip .chipName')].map((e) => e.textContent)")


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
        browser.wait_for("new Promise((done) => setTimeout(() => done(true), 50))")
        browser.pump()
        text = " ".join(browser.errors)
        assert "thrown on purpose" in text and "rejected on purpose" in text
        browser.errors.clear()


# --------------------------------------------------------------------------------------------- interactions

@pytest.mark.parametrize("kind", ["activity-story", "legacy-codex"])
def test_chips_rows_filters_search_and_closing_the_panel(browser: Browser, tmp_path: Path, kind: str) -> None:
    project, sample = _project(kind, tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        assert page.wait_for(PANEL_TITLE) == "Right now"

        # Every agent chip opens that agent's card; clicking it again goes back to "Right now".
        names = _chips(page)
        assert len(names) >= 4
        for index, name in enumerate(names):
            page.click(f"#chips .chip:nth-child({index + 1})")
            page.wait_for(f"{PANEL_TITLE} === {json.dumps(name)} && !!document.querySelector('#panel .grid2')",
                          message=f"the card of {name}")
            assert page.eval("document.querySelector('#panel .agentLabel').textContent") == "Agent"
            # A finished run has no now-markers; every card still leads to the agent's last step.
            assert page.eval("[...document.querySelectorAll('#panel .tbtn')].map((b) => b.textContent)") == ["Show its last step"]
            assert page.eval(f"document.querySelector('#chips .chip:nth-child({index + 1})').getAttribute('aria-pressed')") == "true"
        page.click(f"#chips .chip:nth-child({len(names)})")
        page.wait_for(f"{PANEL_TITLE} === 'Right now'", message="the toggled chip to close the card")
        page.click("#chips .chip:nth-child(1)")
        page.wait_for(f"{PANEL_TITLE} === {json.dumps(names[0])}", message="the coder card again")
        page.click("#panel .tbtn")
        last = page.eval("window.__belloMap.model.lastNodeOf('coder')")
        page.wait_for(f"window.__belloMap.tree.selected === {json.dumps(last)} && !!document.querySelector('#panel .closeBtn')",
                      message="Show its last step to select the coder's last step")
        page.key("Escape")

        # A row opens its details; the close button and Escape go back to "Right now".
        rows = page.eval("""[...document.querySelectorAll('#treeInner .row')]
            .filter((r) => { const b = r.getBoundingClientRect(); return b.top > 120 && b.bottom < innerHeight - 80; })
            .map((r) => r.getAttribute('aria-label'))""")
        assert len(rows) >= 3
        for label in rows[:3]:
            selector = f"#treeInner .row[aria-label={json.dumps(label)}]"
            title = label.rsplit(", ", 2)[0]
            page.click(selector)
            page.wait_for(f"!!document.querySelector('#panel .closeBtn') && {PANEL_TITLE} !== 'Right now'",
                          message=f"the details of {title!r}")
            page.wait_for(f"document.querySelector({json.dumps(selector)}).classList.contains('selected')",
                          message=f"{title!r} drawn as selected")
            assert page.eval("!!document.querySelector('#panel .pmeta')")
        page.click("#panel .closeBtn")
        page.wait_for(f"{PANEL_TITLE} === 'Right now'", message="the close button")
        page.click(f"#treeInner .row[aria-label={json.dumps(rows[0])}]")
        page.wait_for(f"{PANEL_TITLE} !== 'Right now'", message="the details again")
        page.key("Escape")
        page.wait_for(f"{PANEL_TITLE} === 'Right now'", message="Escape")
        assert page.eval("document.querySelectorAll('#treeInner .row.selected').length") == 0

        # Arrow keys work right after a mouse click on a row: the row keeps focus when it is drawn as selected.
        page.click(f"#treeInner .row[aria-label={json.dumps(rows[0])}]")
        first_id = page.wait_for("window.__belloMap.tree.selected", message="the clicked row selected")
        order = "window.__belloMap.model.view().items.filter((i) => !['ph', 'gap'].includes(i.n.h)).map((i) => i.n.id)"
        page.key("ArrowDown")
        second_id = page.eval(f"{order}[{order}.indexOf({json.dumps(first_id)}) + 1]")
        page.wait_for(f"window.__belloMap.tree.selected === {json.dumps(second_id)}", message="ArrowDown after a click")
        page.wait_for("document.activeElement.classList.contains('selected')", message="focus to follow the selection")
        page.key("ArrowDown")
        page.key("ArrowUp")
        page.wait_for(f"window.__belloMap.tree.selected === {json.dumps(second_id)}", message="ArrowDown, ArrowUp")
        page.key("Escape")

        # A double click opens a group and leaves it selected; another one closes it again.
        group = page.eval("(window.__belloMap.model.view().items.find((i) => i.n.g && i.n.g.m && i.n.g.m.length > 1) || {n: {}}).n.id")
        if group:
            page.eval(f"window.__belloMap.tree.scrollToNode({json.dumps(group)}); 0")
            page.wait_for("new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))")
            label = page.eval(f"window.__belloMap.model.byId.get({json.dumps(group)}).t")
            selector = f"#treeInner .row[aria-label^={json.dumps(label + ',')}] .rowTitle"
            page.double_click(selector)
            page.wait_for(f"window.__belloMap.model.expanded.has({json.dumps(group)}) && window.__belloMap.tree.selected === {json.dumps(group)}",
                          message="a double click to open the group and keep it selected")
            page.double_click(selector)
            page.wait_for(f"!window.__belloMap.model.expanded.has({json.dumps(group)}) && window.__belloMap.tree.selected === {json.dumps(group)}",
                          message="a second double click to close it")
            page.key("Escape")

        # Filters hide and show subagent and supervision rows.
        roles_shown = "[...new Set(window.__belloMap.model.view().items.map((i) => window.__belloMap.model.agentRole(i.n.a)))]"
        assert "subagent" in page.eval(roles_shown)
        page.click("#fltSubagents")
        page.wait_for(f"!{roles_shown}.includes('subagent')", message="subagents hidden")
        assert page.eval("document.getElementById('fltSubagents').getAttribute('aria-pressed')") == "false"
        page.click("#fltSubagents")
        page.wait_for(f"{roles_shown}.includes('subagent')", message="subagents shown again")
        lanes_shown = "window.__belloMap.model.view().items.some((i) => i.n.l === 0 && !['div', 'ph', 'gap'].includes(i.n.h))"
        thin_rows = "window.__belloMap.model.view().items.filter((i) => ['ph', 'gap'].includes(i.n.h)).length"
        assert page.eval(lanes_shown)
        phases = page.eval(thin_rows)
        page.click("#fltWatch")
        page.wait_for(f"!{lanes_shown} && !document.querySelector('#laneHeads').textContent.includes('WATCH')",
                      message="supervision hidden")
        assert 0 < page.eval(thin_rows) <= phases  # phase headers and gaps stay (an emptied phase gives way)
        page.click("#fltWatch")
        page.wait_for(lanes_shown, message="supervision shown again")
        page.click("#fltTriage")
        page.wait_for(f"!{roles_shown}.includes('triage')", message="triage hidden")
        # Search does not count rows a filter hides.
        page.click("#search")
        page.type("Triage:")
        page.wait_for("document.getElementById('searchCount').textContent === 'none'", message="no hits among hidden rows")
        page.key("Escape")
        page.click("#fltTriage")
        page.wait_for(f"{roles_shown}.includes('triage')", message="triage shown again")

        # Search: "/" focuses it, typing counts the hits, Enter selects them in turn.
        page.click("#treeInner .laneHeads")
        page.key("/")
        page.wait_for("document.activeElement && document.activeElement.id === 'search'", message="/ to focus search")
        page.type("run")
        hits = int(page.wait_for("(/^(\\d+) found$/.exec(document.getElementById('searchCount').textContent) || [])[1]",
                                 message="search hits"))
        assert hits >= 1
        page.key("Enter")
        page.wait_for(f"document.getElementById('searchCount').textContent === '1 of {hits}'", message="the first hit")
        first = page.wait_for(f"{PANEL_TITLE} !== 'Right now' && {PANEL_TITLE}", message="the first hit's details")
        page.wait_for("document.querySelector('#treeInner .row.selected.match') !== null", message="the hit drawn as selected")
        if hits > 1:
            page.key("Enter")
            page.wait_for(f"document.getElementById('searchCount').textContent === '2 of {hits}'", message="the second hit")
            page.wait_for(f"{PANEL_TITLE} !== {json.dumps(first)}", message="the second hit's details")
        page.key("Escape")
        page.wait_for("document.getElementById('search').value === '' && document.querySelectorAll('.row.match').length === 0",
                      message="Escape to clear the search")
        # With one hit, Enter again keeps it selected.
        page.click("#search")
        page.type("Task:")
        page.wait_for("document.getElementById('searchCount').textContent === '1 found'", message="one hit")
        page.key("Enter")
        page.key("Enter")
        page.wait_for("document.getElementById('searchCount').textContent === '1 of 1' && window.__belloMap.tree.selected !== ''",
                      message="the single hit still selected")
        page.key("Escape")


def test_scrolling_up_turns_follow_off_and_jump_to_now_turns_it_on(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    # Paused at 19:40 with the newest rows below the fold; Play later releases the rest at once.
    with serving(project, sample=sample, until=19 * 60 + 40) as url, opened(browser, url, height=800) as page:
        box = page.rect("#treeBox")
        x, y = box["x"], box["y"]
        bottom = "(() => { const b = document.getElementById('treeBox'); return b.scrollHeight - b.clientHeight - b.scrollTop; })()"
        top = "document.getElementById('treeBox').scrollTop"
        newest_visible = """(() => { const m = window.__belloMap.model, v = m.view(), b = document.getElementById('treeBox');
            const last = v.items[v.items.length - 1]; return last.y >= b.scrollTop && last.y + last.h <= b.scrollTop + b.clientHeight; })()"""
        assert page.eval(FOLLOW) == "true"
        page.wait_for(newest_visible, message="the newest row in view at the start")
        assert page.eval("document.getElementById('treeBox').scrollHeight > document.getElementById('treeBox').clientHeight + 300")

        def back_to_now() -> None:
            page.click("#nowBtn")
            page.wait_for(f"{FOLLOW} === 'true'", message="Jump to now to turn Follow on")
            page.wait_for(newest_visible, message="Jump to now to show the newest row")

        # Mouse wheel.
        start = page.eval(top)
        page.wheel(x, y, -400)
        page.wait_for(f"{FOLLOW} === 'false'", message="a wheel scroll up to turn Follow off")
        # New rows do not pull the view back while Follow is off.
        page.wait_for(f"{top} < {start} - 100", message="the wheel scroll to move the view up")
        parked = page.eval(top)
        rows = page.eval("window.__belloMap.model.rows.length")
        page.click("#replayControls .tbtn")  # Play
        page.wait_for(f"window.__belloMap.model.rows.length > {rows}", message="new rows after Play")
        page.wait_for("new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))")
        assert page.eval(top) == parked
        assert page.eval(FOLLOW) == "false"
        back_to_now()

        # Keyboard on the focused tree.
        page.eval("document.getElementById('treeBox').focus(); 0")
        page.key("PageUp")
        page.wait_for(f"{FOLLOW} === 'false'", message="PageUp to turn Follow off")
        back_to_now()

        # PageUp right after a mouse click on a row.
        low = page.eval("""[...document.querySelectorAll('#treeInner .row')].map((r) => [r.getBoundingClientRect(), r])
            .filter(([b]) => b.bottom < document.getElementById('treeBox').getBoundingClientRect().bottom - 10)
            .sort(([a], [b]) => b.top - a.top)[0][1].getAttribute('aria-label')""")
        page.click(f"#treeInner .row[aria-label={json.dumps(low)}]")
        page.wait_for("window.__belloMap.tree.selected", message="a row selected")
        assert page.eval(FOLLOW) == "true"
        page.key("PageUp")
        page.wait_for(f"{FOLLOW} === 'false'", message="PageUp after a row click to turn Follow off")
        page.key("Escape")
        back_to_now()

        # Touch.
        page.call("Input.synthesizeScrollGesture", x=x, y=y, yDistance=300, gestureSourceType="touch", speed=2000)
        page.wait_for(f"{FOLLOW} === 'false'", message="a touch scroll up to turn Follow off")
        back_to_now()

        # The Follow button turns it off and on and keeps its pressed state in step.
        page.click("#followBtn")
        page.wait_for(f"{FOLLOW} === 'false'", message="the Follow button off")
        assert page.eval("window.__belloMap.tree.follow") is False
        page.click("#followBtn")
        page.wait_for(f"{FOLLOW} === 'true' && window.__belloMap.tree.follow === true", message="the Follow button on")
        page.wait_for(newest_visible, message="Follow to show the newest row")

        # Scrolling down to the newest row does not turn Follow off; only a scroll up does.
        page.wheel(x, y, 400)
        page.wait_for(f"{bottom} < 2", message="the wheel scroll down")
        assert page.eval(FOLLOW) == "true"


def test_the_agent_card_and_the_panel_fit_a_phone(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url, width=390, height=844) as page:
        assert page.eval("document.documentElement.scrollWidth <= innerWidth")
        name = _chips(page)[0]
        page.click("#chips .chip:nth-child(1)")
        page.wait_for(f"{PANEL_TITLE} === {json.dumps(name)}", message="the card on a phone")
        assert page.eval("document.documentElement.scrollWidth <= innerWidth")
        # The stacked panel comes into view, or the tap would seem to do nothing.
        page.wait_for("document.querySelector('#panel h2').getBoundingClientRect().top < innerHeight - 40",
                      message="the stacked panel in view")


def test_a_run_whose_controller_is_gone_reads_as_stopped(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "stopped"
    write_run(project)
    state = project / ".supervisor"
    config = json.loads((state / "config.json").read_text())
    (state / "config.json").write_text(json.dumps({**config, "status": "running"}))
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    lines = (state / "activity.jsonl").read_text().splitlines(keepends=True)
    meta = json.loads(lines[0])
    assert meta["kind"] == "run.meta"
    (state / "activity.jsonl").write_text(json.dumps({**meta, "pid": gone.pid}) + "\n" + "".join(lines[1:]))
    with serving(project, live=True) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('statusText').textContent === 'controller not running'",
                      message="the stopped status")
        chips = page.eval("""[...document.querySelectorAll('#chips .chip')].map((c) => ({
            name: c.querySelector('.chipName').textContent, status: c.querySelector('.chipStatus').textContent,
            filled: getComputedStyle(c.querySelector('.chipDot')).backgroundColor !== 'rgba(0, 0, 0, 0)'}))""")
        states = page.eval("Object.fromEntries([...window.__belloMap.model.agents.values()].map((a) => [a.name, a.state]))")
        assert chips and not any(chip["filled"] for chip in chips)
        moving = [chip for chip in chips if states[chip["name"]] not in ("done", "closed")]
        assert moving and all(chip["status"].startswith("Stopped") for chip in moving), chips
        assert page.eval("document.querySelectorAll('#treeInner .pulse').length") == 0
        assert page.eval("[...document.querySelectorAll('#treeInner .tag')].map((t) => t.textContent)") in ([], ["STOPPED"])
        now_list = page.eval("[...document.querySelectorAll('#panel .nowStatus')].map((e) => e.textContent)")
        assert sorted(now_list) == sorted(chip["status"] for chip in chips)
        name = moving[0]["name"]
        page.click(f"#chips .chip:nth-child({[chip['name'] for chip in chips].index(name) + 1})")
        page.wait_for(f"{PANEL_TITLE} === {json.dumps(name)}", message="the card of a stopped agent")
        assert page.eval("document.querySelector('#panel .nowCard').lastChild.textContent").startswith("Stopped")


def test_a_replay_that_ends_before_the_outcome_reads_as_stopped_at_its_end(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "unfinished"
    write_run(project)
    state = project / ".supervisor"
    config = json.loads((state / "config.json").read_text())
    (state / "config.json").write_text(json.dumps({**config, "status": "running"}))
    with serving(project) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('statusText').textContent === 'replay · end of the recording'",
                      message="the end-of-recording status")
        assert page.eval("document.querySelectorAll('#treeInner .pulse').length") == 0
        assert page.eval("[...document.querySelectorAll('#treeInner .tag')].map((t) => t.textContent)") in ([], ["STOPPED"])
        assert "The recording ends here" in page.eval("document.getElementById('panel').innerText")


def test_the_savings_breakdown_of_an_old_run_names_each_part(browser: Browser, tmp_path: Path) -> None:
    """Before its first triage skip an old run has measured nothing yet: triage reads 0 tokens, not "not recorded"."""

    project, sample = _project("legacy-codex", tmp_path)
    breakdown = "document.getElementById('savedBreak').textContent"
    with serving(project, sample=sample, until=60) as url, opened(browser, url) as page:
        assert page.wait_for(f"{breakdown} !== '' && {breakdown}") == "distiller not recorded · NNFC off · triage 0"
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{breakdown} === 'distiller not recorded · NNFC off · triage not recorded'", message="the breakdown at the end")
