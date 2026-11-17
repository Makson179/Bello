"""The run-map page in a real headless browser.

Each test serves a scripted run with the real engine and server, opens the
page in Chrome or Chromium over the DevTools protocol and drives it with real
mouse, wheel, touch and key events. Any JavaScript exception, unhandled
rejection, console error or CSP violation fails the test. Without an installed
Chrome, Chromium or Edge, or when it cannot start, the tests are skipped
(``BELLO_TEST_CHROME`` points at a browser explicitly).

The page draws asynchronously: every check of what it shows waits for it.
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
from tests.support import narration as NS
from tests.support.activity_story import write_run
from tests.support.browser import Browser, BrowserUnavailable, find_browser
from tests.support.scripted_runs import write

CHROME = find_browser()
pytestmark = pytest.mark.skipif(CHROME is None, reason="no Chrome, Chromium or Edge installed")

PANEL_OPEN = "!document.getElementById('panel').hidden"
PANEL_TITLE = "((document.querySelector('#panel:not([hidden]) h2') || {}).textContent || '')"
SELECTED = "window.__belloMap.tree.selected"
JUMP_SHOWN = "!document.getElementById('jumpBtn').hidden"
NEXT_FRAMES = "new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))"
# The panel keeps what it shows until the next view has loaded: mark it, then wait for the mark to go.
MARK_PANEL = "document.querySelectorAll('#panel > *').forEach((e) => { e.dataset.stale = '1'; }); 0"
PANEL_REDRAWN = "!document.querySelector('#panel > [data-stale]')"
MAP_ROLES = "[...new Set(window.__belloMap.model.view().items.map((i) => window.__belloMap.model.agentRole(i.n.a)))]"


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


def _goto(browser: Browser, url: str) -> None:
    # Until the new page has replaced the old one, every check would read the old one.
    browser.eval("window.__belloStale = true; 0")
    browser.goto(url)
    browser.wait_for("!window.__belloStale && window.__belloMap && document.querySelectorAll('#treeInner .row').length > 0",
                     timeout=15, message="the first map rows")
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


def _row(label_start: str) -> str:
    return f"#treeInner .row[aria-label^={_js(label_start)}]"


def _line_for(page: Browser, title: str) -> str:
    """The terminal line of the row with this title, scrolled into view; returns its selector."""

    node_id = page.wait_for(f"window.__belloMap.findNode({_js(title)})", message=f"the row {title!r}")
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


# --------------------------------------------------------------------------------------------- the map

@pytest.mark.parametrize("kind", ["activity-story", "legacy-codex"])
def test_the_map_draws_key_steps_and_the_terminal_lists_every_action(browser: Browser, tmp_path: Path, kind: str) -> None:
    project, sample = _project(kind, tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        # Nothing is selected, so there is no panel, no chips, no toolbar and no overview strip.
        assert page.eval(f"!({PANEL_OPEN})")
        assert page.eval("!document.querySelector('#chips, #overview, #toolbar, .overview')")
        facts = page.eval("""(() => { const m = window.__belloMap.model, v = m.view();
            const drawn = v.items.filter((i) => !['ph', 'gap', 'div'].includes(i.n.h));
            return {drawn: drawn.length, allKey: drawn.every((i) => i.n.key), rows: m.rows.filter((n) => !['ph', 'gap'].includes(n.h)).length,
                    small: m.rows.filter((n) => !n.key && !n.h).length, terminal: window.__belloMap.term.lines().filter((n) => !n.note).length,
                    triageDrawn: drawn.some((i) => m.agentRole(i.n.a) === 'triage')}; })()""")
        assert facts["allKey"] and facts["drawn"] > 5 and facts["small"] > 5, facts
        assert facts["terminal"] >= facts["rows"], "every row is a line in the terminal"
        assert not facts["triageDrawn"], "triage steps are off by default"
        # Rows are 28 px high and the time sits right after the label, not at the far edge.
        geometry = page.eval("""(() => { const row = [...document.querySelectorAll('#treeInner .row')].find((r) => r.querySelector('.pill'))
            || document.querySelector('#treeInner .row');
            const clockBox = row.querySelector('.rowClock').getBoundingClientRect(), rowBox = row.getBoundingClientRect();
            const last = [...row.querySelectorAll('.rowTitle, .rowSub, .pill')].pop().getBoundingClientRect();
            return {h: rowBox.height, gap: clockBox.left - last.right, fromEdge: rowBox.right - clockBox.right}; })()""")
        assert geometry["h"] == 28 and 0 <= geometry["gap"] <= 12 and geometry["fromEdge"] > 200, geometry

        # A row opens the details panel on the right; the close button and Escape close it again.
        rows = page.wait_for("""(() => { const labels = [...document.querySelectorAll('#treeInner .row')]
            .filter((r) => { const b = r.getBoundingClientRect(); return b.top > 60 && b.bottom < innerHeight - 220; })
            .map((r) => r.getAttribute('aria-label')); return labels.length >= 3 && labels; })()""", message="three rows in view")
        width_before = page.eval("document.getElementById('treeBox').clientWidth")
        for label in rows[:3]:
            selector = f"#treeInner .row[aria-label={_js(label)}]"
            page.eval(MARK_PANEL)
            page.click(selector)
            page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && !!document.querySelector('#panel .pmeta')", message=f"the details of {label!r}")
            page.wait_for(f"document.querySelector({_js(selector)}).classList.contains('selected')", message=f"{label!r} selected")
        panel = page.eval("(() => { const b = document.getElementById('panel').getBoundingClientRect(); return {w: b.width, right: innerWidth - b.right}; })()")
        assert 380 <= panel["w"] <= 420 and panel["right"] == 0, panel
        page.wait_for(f"document.getElementById('treeBox').clientWidth < {width_before} - 300", message="the map to make room for the panel")
        page.click("#panel .closeBtn")
        page.wait_for(f"!({PANEL_OPEN}) && {SELECTED} === '' && document.querySelectorAll('#treeInner .row.selected').length === 0",
                      message="the close button to close the panel")
        page.wait_for(f"document.getElementById('treeBox').clientWidth === {width_before}", message="the map to take the full width again")
        page.click(f"#treeInner .row[aria-label={_js(rows[0])}]")
        page.wait_for(PANEL_OPEN, message="the panel again")
        page.key("Escape")
        page.wait_for(f"!({PANEL_OPEN}) && {SELECTED} === ''", message="Escape to close the panel")

        # Arrow keys work right after a mouse click on a row: the row keeps focus when it is drawn as selected.
        first_selector = f"#treeInner .row[aria-label={_js(rows[0])}]"
        page.click(first_selector)
        first_id = page.wait_for(f"document.querySelector({_js(first_selector)}).classList.contains('selected') && {SELECTED}",
                                 message="the clicked row selected")
        order = "window.__belloMap.model.view().items.filter((i) => !['ph', 'gap'].includes(i.n.h)).map((i) => i.n.id)"
        second_id, third_id = page.eval(f"{order}.slice({order}.indexOf({_js(first_id)}) + 1).slice(0, 2)")
        page.key("ArrowDown")
        page.wait_for(f"{SELECTED} === {_js(second_id)}", message="ArrowDown after a click")
        page.wait_for("document.activeElement.classList.contains('selected')", message="focus to follow the selection")
        page.key("ArrowDown")
        page.wait_for(f"{SELECTED} === {_js(third_id)}", message="a second ArrowDown")
        page.key("ArrowUp")
        page.wait_for(f"{SELECTED} === {_js(second_id)}", message="ArrowDown, ArrowUp")
        page.key("Escape")
        page.wait_for(f"!({PANEL_OPEN})", message="Escape")

        # Lane heads open agent cards: the coder's directly, the watch lane's through a short list.
        page.click("#laneHeads .laneHead[data-group='coder']")
        page.wait_for(f"{PANEL_TITLE} === 'Coder' && !!document.querySelector('#panel .grid2')", message="the coder's card")
        page.wait_equal("[...document.querySelectorAll('#panel .btn')].map((b) => b.textContent)", ["Show its last step"],
                        message="a finished run's card leads to the agent's last step")
        page.eval(MARK_PANEL)
        page.click("#panel .btn")
        page.wait_for(f"""(() => {{ const m = window.__belloMap, last = m.model.lastNodeOf('coder');
            return !!last && m.term.selected === last && {PANEL_REDRAWN} && !!document.querySelector('#panel .pmeta'); }})()""",
                      message="Show its last step to select the coder's last step")
        page.click("#laneHeads .laneHead[data-group='watch']")
        page.wait_for("!document.getElementById('pop').hidden && document.querySelectorAll('#pop .popItem').length >= 3",
                      message="the list of supervision agents")
        name = page.eval("document.querySelector('#pop .popItem .popName').textContent")
        page.click("#pop .popItem")
        page.wait_for(f"document.getElementById('pop').hidden && {PANEL_TITLE} === {_js(name)}", message=f"the card of {name}")
        page.key("Escape")
        page.wait_for(f"!({PANEL_OPEN})", message="Escape to close the card")


SETTINGS_COOKIE = ("(() => { const c = document.cookie.split(';').map((s) => s.trim()).find((s) => s.startsWith('bello_map_settings='));"
                   " return c ? decodeURIComponent(c.slice(19)) : null; })()")
COOKIE_NOTE = ("Kept in this browser in a cookie for 127.0.0.1, so every map you open with bello ui finds them again, "
               "whatever its port. The map server ignores it.")


def test_settings_change_what_the_map_shows_and_persist_in_this_browser(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"{MAP_ROLES}.includes('subagent') && !{MAP_ROLES}.includes('triage')", message="subagents shown, triage hidden")
        page.click("#railSettings")
        page.wait_for("document.getElementById('mapScreen').hidden && !document.getElementById('settingsScreen').hidden"
                      " && document.getElementById('railSettings').getAttribute('aria-current') === 'page'", message="the Settings screen")
        names = page.eval("[...document.querySelectorAll('#settingsScreen .setName')].map((e) => e.textContent)")
        assert names == ["Model descriptions", "Supervision steps on the map", "Subagents on the map", "Triage steps on the map",
                         "Terminal", "Row density", "Time"]
        assert all(page.eval("[...document.querySelectorAll('#settingsScreen .setHint')].map((e) => e.textContent.length > 20)"))
        note = page.eval("document.querySelector('#settingsScreen .setNote').textContent")
        assert note == COOKIE_NOTE, note
        assert "127.0.0.1" in note

        page.click("#settingsScreen [data-key='subagents'] input")
        page.click("#settingsScreen [data-key='triage'] input")
        page.click("#settingsScreen [data-key='density'] input[value='comfortable']")
        page.click("#settingsScreen [data-key='time'] input[value='clock']")
        page.click("#railMap")
        page.wait_for("!document.getElementById('mapScreen').hidden && document.getElementById('settingsScreen').hidden", message="the map again")
        page.wait_for(f"!{MAP_ROLES}.includes('subagent') && {MAP_ROLES}.includes('triage')", message="subagents hidden, triage shown")
        page.wait_for("document.querySelector('#treeInner .row').getBoundingClientRect().height === 36", message="comfortable rows")
        page.wait_for("/^\\d\\d:\\d\\d:\\d\\d$/.test(document.querySelector('#treeInner .row .rowClock').textContent)", message="clock times")

        # Stored per browser: a reload keeps them.
        page.eval("window.__belloStale = true; location.reload(); 0")
        page.wait_for("!window.__belloStale && window.__belloMap && document.querySelectorAll('#treeInner .row').length > 0",
                      timeout=15, message="the reloaded page")
        page.wait_for(f"!{MAP_ROLES}.includes('subagent') && {MAP_ROLES}.includes('triage')"
                      " && document.querySelector('#treeInner .row').getBoundingClientRect().height === 36", message="the settings kept")
        stored = json.loads(page.eval(SETTINGS_COOKIE))
        assert stored == {"supervision": True, "subagents": False, "triage": True, "terminal": True, "narration": True,
                          "density": "comfortable", "time": "clock"}
        assert page.eval("localStorage.getItem('bello.runMap.settings.v1')") is None

        # Supervision off hides the watch lane, triage with it; the terminal can be hidden.
        page.click("#railSettings")
        page.click("#settingsScreen [data-key='supervision'] input")
        page.wait_for("document.querySelector(\"#settingsScreen [data-key='triage'] input\").disabled", message="triage needs supervision")
        page.click("#settingsScreen [data-key='terminal'] input")
        page.click("#settingsScreen .btn")
        page.wait_for("window.__belloMap.model.view().items.every((i) => i.n.l !== 0 || ['ph', 'gap', 'div'].includes(i.n.h))"
                      " && document.getElementById('term').hidden", message="no watch lane and no terminal")
        page.wait_for("!document.querySelector(\"#laneHeads .laneHead[data-group='watch']\")", message="no watch lane head")
        # Bad stored values fall back to the defaults.
        page.eval("document.cookie = 'bello_map_settings=' + encodeURIComponent(JSON.stringify({supervision: 'yes', density: 'huge',"
                  " terminal: false, narration: 'off', evil: '<img>'})) + '; Path=/; SameSite=Strict'; 0")
        page.eval("window.__belloStale = true; location.reload(); 0")
        page.wait_for("!window.__belloStale && window.__belloMap && document.querySelectorAll('#treeInner .row').length > 0",
                      timeout=15, message="the reloaded page")
        page.wait_equal("JSON.stringify(window.__belloMap.settings.values)",
                        json.dumps({"supervision": True, "subagents": True, "triage": False, "terminal": False,
                                    "narration": True, "density": "compact", "time": "elapsed"}, separators=(",", ":")),
                        message="known values kept, unknown ones back to the default")


def test_settings_are_found_again_by_a_map_on_another_port(browser: Browser, tmp_path: Path) -> None:
    """`bello ui` picks a new port on each start: the cookie is shared by every port on 127.0.0.1."""

    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        first_port = page.eval("location.port")
        page.click("#railSettings")
        page.click("#settingsScreen [data-key='density'] input[value='comfortable']")
        page.click("#settingsScreen [data-key='narration'] input")
        page.click("#railMap")
        page.wait_for("document.querySelector('#treeInner .row').getBoundingClientRect().height === 36", message="comfortable rows")
    with serving(project, sample=sample) as url, opened(browser, url, keep_cookies=True) as page:
        assert page.eval("location.port") != first_port
        page.wait_for("document.querySelector('#treeInner .row').getBoundingClientRect().height === 36",
                      message="the other map keeps the setting")
        assert page.eval("window.__belloMap.settings.values.narration") is False
        assert page.eval("window.__belloMap.settings.where") == "cookie"
    # An older page kept them in localStorage: they move to the cookie once.
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.eval("localStorage.setItem('bello.runMap.settings.v1', JSON.stringify({density: 'comfortable', time: 'clock'})); 0")
        page.eval("window.__belloStale = true; location.reload(); 0")
        page.wait_for("!window.__belloStale && window.__belloMap && document.querySelectorAll('#treeInner .row').length > 0",
                      timeout=15, message="the reloaded page")
        page.wait_for("document.querySelector('#treeInner .row').getBoundingClientRect().height === 36", message="kept from localStorage")
        assert json.loads(page.eval(SETTINGS_COOKIE))["time"] == "clock"


def test_without_cookies_the_settings_stay_in_local_storage_for_this_address(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    script = browser.call("Page.addScriptToEvaluateOnNewDocument", source=(
        "Object.defineProperty(Document.prototype, 'cookie', {configurable: true, get() { return ''; }, set(value) {}});"))
    try:
        with serving(project, sample=sample) as url, opened(browser, url) as page:
            page.click("#railSettings")
            port = page.eval("location.port")
            page.click("#settingsScreen [data-key='density'] input[value='comfortable']")
            page.wait_equal("document.querySelector('#settingsScreen .setNote').textContent",
                            "Kept in this browser for this address only (cookies are off). bello ui picks a new port on each start: "
                            f"start it with --port {port} to find them again.", message="the localStorage note")
            assert json.loads(page.eval("localStorage.getItem('bello.runMap.settings.v1')"))["density"] == "comfortable"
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
            page.wait_equal("document.querySelector('#settingsScreen .setNote').textContent",
                            "This browser does not keep them: they last until the page is closed.", message="the note without storage")
            page.click("#settingsScreen [data-key='density'] input[value='comfortable']")
            page.click("#railMap")
            page.wait_for("document.querySelector('#treeInner .row').getBoundingClientRect().height === 36",
                          message="the setting works for this page")
    finally:
        browser.call("Page.removeScriptToEvaluateOnNewDocument", identifier=script["identifier"])


# --------------------------------------------------------------------------------------------- the terminal

def test_a_terminal_line_selects_its_action_and_lights_up_its_key_step(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url, height=760) as page:
        # A small step of subagent 1: it is not on the map, its key step is "Subagent 1 starts".
        line = _line_for(page, "Fetch spec.example.org")
        start = page.eval("window.__belloMap.findNode('Subagent 1 starts')")
        fetch = page.eval("window.__belloMap.findNode('Fetch spec.example.org')")
        assert page.eval(f"window.__belloMap.model.view().indexOf.has({_js(fetch)})") is False
        line_text = page.eval(f"document.querySelector({_js(line)}).textContent")
        assert line_text.startswith("02:30") and "Sub 1" in line_text and "Fetch spec.example.org" in line_text
        tip = page.eval(f"document.querySelector({_js(line)}).title")
        assert tip.startswith("Subagent 1 (Survey how common Markdown renderers") and tip.endswith(": Fetch spec.example.org"), tip
        assert page.eval(f"document.querySelector({_js(line)} + ' .tlIcon svg') !== null")
        page.eval(MARK_PANEL)
        page.click(line)
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && {PANEL_TITLE} === 'Fetch spec.example.org'", message="the action's details")
        page.wait_for(f"{SELECTED} === {_js(start)} && document.querySelector({_js(_row('Subagent 1 starts'))}).classList.contains('selected')",
                      message="its key step selected on the map")
        page.wait_for(f"""(() => {{ const r = document.querySelector({_js(_row('Subagent 1 starts'))}).getBoundingClientRect(),
            b = document.getElementById('treeBox').getBoundingClientRect(); return r.top >= b.top && r.bottom <= b.bottom; }})()""",
                      message="the key step in view")
        page.wait_for(f"document.querySelector({_js(line)}).classList.contains('selected')", message="the line selected")
        assert page.eval(f"window.__belloMap.term.selected === {_js(fetch)} && {SELECTED} !== {_js(fetch)}")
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

        # Search: filters the lines, lights up matching key steps on the map; Enter selects the matches in turn.
        page.eval("document.activeElement && document.activeElement.blur(); 0")
        page.key("/")
        page.wait_for("document.activeElement && document.activeElement.id === 'termSearch'", message="/ to focus the search")
        page.type("npm test")
        page.wait_for("document.getElementById('termCount').textContent === '2 lines'"
                      " && [...document.querySelectorAll('#termInner .tl')].every((e) => e.textContent.includes('npm test'))", message="two lines")
        page.wait_equal("[...document.querySelectorAll('#treeInner .row.match')].map((r) => r.querySelector('.rowTitle').textContent)",
                        ["Run npm test", "Rerun npm test"], message="the matching key steps lit up")
        page.key("Enter")
        page.wait_for(f"document.getElementById('termCount').textContent === '1 of 2' && {PANEL_TITLE} === 'Run npm test'", message="the first match")
        page.key("Enter")
        page.wait_for(f"document.getElementById('termCount').textContent === '2 of 2' && {PANEL_TITLE} === 'Rerun npm test'", message="the second")
        page.click("#termSearch")
        page.key("Escape")
        page.wait_for("document.getElementById('termSearch').value === '' && document.querySelectorAll('#treeInner .row.match').length === 0",
                      message="Escape to clear the search")

        # Fold to the newest line and back; make it taller.
        page.click("#termToggle")
        page.wait_for("document.getElementById('term').dataset.state === 'collapsed' && getComputedStyle(document.getElementById('termNewest')).display !== 'none'"
                      " && document.getElementById('termNewest').textContent.includes('Done: accepted by completion review')",
                      message="the terminal folded to its newest line: the end of the run")
        page.click("#termNewest")
        page.wait_for("document.getElementById('term').dataset.state === 'normal'", message="the terminal back")
        normal = page.eval("document.getElementById('termBody').clientHeight")
        assert 6 * 20 <= normal <= 8 * 20, normal
        page.click("#termSize")
        page.wait_for(f"document.getElementById('term').dataset.state === 'expanded' && document.getElementById('termBody').clientHeight > {normal}",
                      message="a taller terminal")
        page.click("#termSize")


def test_the_terminal_follows_new_lines_until_the_person_scrolls_up(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, until=40, speed=1) as url, opened(browser, url) as page:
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


# --------------------------------------------------------------------------------------------- follow and jump

def test_scrolling_up_shows_jump_to_now_and_it_brings_the_live_end_back(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    # Paused mid-run with more key steps than fit; Play later lets the rest come in, three times the recorded pace.
    with serving(project, sample=sample, until=150, speed=3) as url, opened(browser, url, height=640) as page:
        box = page.rect("#treeBox")
        x, y = box["x"], box["y"]
        top = "document.getElementById('treeBox').scrollTop"
        newest_visible = """(() => { const m = window.__belloMap.model, v = m.view(), b = document.getElementById('treeBox');
            const last = v.items[v.items.length - 1]; return last.y >= b.scrollTop && last.y + last.h <= b.scrollTop + b.clientHeight; })()"""
        page.wait_for("document.getElementById('treeBox').scrollHeight > document.getElementById('treeBox').clientHeight + 200",
                      message="a map taller than its box")
        page.wait_for(f"window.__belloMap.tree.follow && {newest_visible} && !({JUMP_SHOWN})", message="following, no Jump to now")
        page.wait_still(top, message="the map to settle")

        def back_to_now() -> None:
            page.click("#jumpBtn")
            page.wait_for(f"window.__belloMap.tree.follow && !({JUMP_SHOWN})", message="Jump to now to follow again and go away")
            page.wait_for(newest_visible, message="Jump to now to show the newest step")
            page.wait_still(top, message="Jump to now to finish scrolling")

        # Mouse wheel.
        start = page.eval(top)
        page.wheel(x, y, -400)
        page.wait_for(f"!window.__belloMap.tree.follow && {JUMP_SHOWN}", message="a wheel scroll up to show Jump to now")
        page.wait_for(f"{top} < {start} - 100", message="the wheel scroll to move the view up")
        parked = page.wait_still(top, message="the wheel scroll to settle")
        assert page.eval("document.getElementById('jumpBtn').textContent") == "Jump to now"
        count = page.eval("window.__belloMap.model.view().items.length")
        page.click("#replayPlay")
        page.wait_for(f"window.__belloMap.model.view().items.length > {count}", timeout=15, message="new key steps after Play")
        page.wait_for("window.__belloMap.tree.lastCount === window.__belloMap.model.view().items.length", message="the new steps drawn")
        page.wait_for(NEXT_FRAMES)
        assert page.eval(top) == parked and page.eval(JUMP_SHOWN)
        back_to_now()

        # Keyboard on the focused map.
        page.eval("document.getElementById('treeBox').focus(); 0")
        page.key("PageUp")
        page.wait_for(JUMP_SHOWN, message="PageUp to show Jump to now")
        back_to_now()

        # Touch: a finger moving down scrolls the view up.
        page.swipe(x, box["y"] - box["h"] / 2 + 40, min(300, box["h"] - 80))
        page.wait_for(JUMP_SHOWN, message="a touch scroll up to show Jump to now")
        back_to_now()

        # Scrolling back down to the newest step by hand follows again too.
        page.wheel(x, y, -400)
        page.wait_for(JUMP_SHOWN, message="a wheel scroll up")
        page.wait_still(top, message="the scroll to settle")

        def wheeled_to_the_bottom() -> None:
            page.wheel(x, y, 600)
            page.wait_still(top, message="the wheel scroll down to settle")
            assert page.eval(f"window.__belloMap.tree.follow && !({JUMP_SHOWN})"), page.eval(f"[{top}, window.__belloMap.tree.follow]")

        page.until(wheeled_to_the_bottom, message="the wheel scroll down to the newest step")


# --------------------------------------------------------------------------------------------- the panel

def test_markdown_from_run_data_renders_as_text_never_as_html(browser: Browser, tmp_path: Path) -> None:
    """Subagent 7's result in the fanout run holds Markdown, a table and script and img tags."""

    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.eval("window.__fanoutXss = undefined; 0")
        row = _row("Result from Subagent 7")
        page.eval(f"window.__belloMap.tree.scrollToNode(window.__belloMap.findNode('Result from Subagent 7')); 0")
        page.wait_for(f"!!document.querySelector({_js(row)})", message="the result row")
        page.click(row)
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
        # The raw text is one click away, and it is text too.
        page.eval("[...document.querySelectorAll('#panel .moreBtn')].find((b) => b.textContent === 'Raw text').click(); 0")
        page.wait_for("!!document.querySelector('#panel .foldBody pre.rawText')", message="the raw text")
        raw = page.eval("[...document.querySelectorAll('#panel .foldBody pre.rawText')].map((e) => e.textContent).join('\\n')")
        assert raw.startswith("## Result") and "<script>window.__fanoutXss = 1</script>" in raw
        assert page.eval("document.querySelectorAll('#panel script, #panel img').length === 0 && window.__fanoutXss === undefined")
        assert "Bello keeps a preview" in page.eval("document.getElementById('panel').textContent")


def test_long_texts_start_folded_behind_show_more(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.click(_row("Task: build a Markdown table formatter"))
        page.wait_for("!!document.querySelector('#panel .fold')", message="the task's details")
        page.eval("""(() => { const body = document.querySelector('#panel .foldBody');
            const p = body.firstElementChild; for (let i = 0; i < 40; i++) body.appendChild(p.cloneNode(true)); })(); 0""")
        # Folding is decided when the panel is drawn: draw the same step again with the longer text.
        page.eval("window.__belloMap.panel.mount(document.querySelector('#panel > .stack')); 0")
        page.wait_for("(() => { const b = document.querySelector('#panel .moreBtn'); return b && !b.hidden && b.textContent === 'Show more'; })()",
                      message="Show more on a long text")
        folded = page.eval("document.querySelector('#panel .foldBody').clientHeight")
        assert folded <= 300
        page.click("#panel .moreBtn")
        page.wait_for(f"document.querySelector('#panel .foldBody').clientHeight > {folded}"
                      " && document.querySelector('#panel .moreBtn').textContent === 'Show less'", message="the whole text")


def test_the_panel_opens_full_screen_on_a_phone(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url, width=390, height=844) as page:
        page.wait_for("document.documentElement.scrollWidth <= innerWidth", message="no sideways scroll on a phone")
        rail = page.eval("(() => { const b = document.getElementById('rail').getBoundingClientRect(); return {top: b.top, h: b.height, w: b.width}; })()")
        assert rail["top"] >= 844 - 60 and rail["w"] == 390, "the left column is a bottom bar on a phone"
        label = page.wait_for("""(() => { const b = document.getElementById('treeBox').getBoundingClientRect();
            const row = [...document.querySelectorAll('#treeInner .row')].find((r) => { const x = r.getBoundingClientRect();
                return x.top > b.top + 40 && x.bottom < b.bottom - 10; }); return row && row.getAttribute('aria-label'); })()""",
                              message="a row in view")
        page.click(f"#treeInner .row[aria-label={_js(label)}]")
        page.wait_for(f"{PANEL_OPEN} && !!document.querySelector('#panel h2')", message="the panel")
        box = page.eval("(() => { const b = document.getElementById('panel').getBoundingClientRect(); return [b.left, b.top, b.width, b.height]; })()")
        assert box == [0, 0, 390, 844], box
        assert page.eval("document.documentElement.scrollWidth <= innerWidth")
        page.click("#panel .closeBtn")
        page.wait_for(f"!({PANEL_OPEN})", message="the close button on a phone")


def test_the_legend_opens_on_demand_and_closes_three_ways(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        legend = "!document.getElementById('legend').hidden"
        assert not page.eval(legend), "the legend is never shown by default"
        page.click("#railHelp")
        page.wait_for(f"{legend} && document.getElementById('railHelp').getAttribute('aria-expanded') === 'true'", message="the legend")
        assert "How to read the map" in page.eval("document.getElementById('legend').textContent")
        page.click("#railHelp")
        page.wait_for(f"!{legend}", message="? again to close it")
        page.eval("document.activeElement && document.activeElement.blur(); 0")
        page.key("?")
        page.wait_for(legend, message="the ? key to open it")
        page.key("Escape")
        page.wait_for(f"!{legend}", message="Escape to close it")
        page.click("#railHelp")
        page.wait_for(legend, message="the legend again")
        box = page.rect("#treeBox")
        page.click_at(box["x"] + 300, box["y"])
        page.wait_for(f"!{legend}", message="a click outside to close it")


# --------------------------------------------------------------------------------------------- run states

def test_a_run_whose_controller_is_gone_reads_as_stopped(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "stopped"
    write_run(project)
    state = project / ".supervisor"
    config = json.loads((state / "config.json").read_text())
    (state / "config.json").write_text(_js({**config, "status": "running"}))
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    lines = (state / "activity.jsonl").read_text().splitlines(keepends=True)
    meta = json.loads(lines[0])
    assert meta["kind"] == "run.meta"
    (state / "activity.jsonl").write_text(_js({**meta, "pid": gone.pid}) + "\n" + "".join(lines[1:]))
    with serving(project, live=True) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('statusText').textContent === 'stopped'", message="the stopped status")

        def drawn_as_stopped() -> None:
            assert page.eval("document.getElementById('nowBtn').hidden"), "no Now summary for a stopped run"
            assert page.eval("document.querySelectorAll('#treeInner .pulse').length") == 0
            assert page.eval("[...document.querySelectorAll('#treeInner .tag')].map((t) => t.textContent)") in ([], ["STOPPED"])
            assert page.eval("document.getElementById('jumpBtn').hidden")
            assert "Stopped: the controller of this run is not running" in page.eval("window.__belloMap.term.lines().map((l) => l.note || '').join(' ')")

        page.until(drawn_as_stopped, message="the header, the map and the terminal drawn as stopped")
        page.click("#laneHeads .laneHead[data-group='coder']")
        page.wait_for(f"{PANEL_TITLE} === 'Coder' && document.querySelector('#panel .nowCardText').textContent.startsWith('Stopped')",
                      message="the coder's card says stopped")


def test_a_replay_that_ends_before_the_outcome_reads_as_stopped_at_its_end(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "unfinished"
    write_run(project)
    state = project / ".supervisor"
    config = json.loads((state / "config.json").read_text())
    (state / "config.json").write_text(_js({**config, "status": "running"}))
    with serving(project) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('statusText').textContent === 'recording ends'", message="the end-of-recording status")

        def drawn_as_ended() -> None:
            assert page.eval("document.querySelectorAll('#treeInner .pulse').length") == 0
            assert page.eval("[...document.querySelectorAll('#treeInner .tag')].map((t) => t.textContent)") in ([], ["STOPPED"])
            assert "The recording ends here" in page.eval("window.__belloMap.term.lines().map((l) => l.note || '').join(' ')")

        page.until(drawn_as_ended, message="the map and the terminal drawn as ended")


def test_tokens_saved_show_only_when_something_was_recorded(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("legacy-codex", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('savedBtn').hidden && document.getElementById('statusText').textContent.startsWith('finished in')",
                      message="no tokens saved on an old run that recorded none")
        notes = page.eval("window.__belloMap.term.lines().filter((l) => l.note).map((l) => l.note)")
        assert len(notes) == 1 and notes[0].startswith("Older Bello: partial data"), notes
        assert page.eval("!document.querySelector('.top .badge')"), "the header keeps no badges"
    project, sample = _project("activity-story", tmp_path / "story")
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for("!document.getElementById('savedBtn').hidden && document.getElementById('savedBtn').textContent === '82.8k tokens saved'",
                      message="the tokens saved")
        page.click("#savedBtn")
        page.wait_for(f"{PANEL_TITLE} === '82,780 tokens'", message="the breakdown")
        parts = page.eval("[...document.querySelectorAll('#panel .h3')].map((h) => h.textContent)")
        assert parts == ["Log distiller", "No Need For Context", "Cheap triage"]


# --------------------------------------------------------------------------------------------- regressions from the QA pass

def test_the_now_popover_stays_usable_while_the_run_moves(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, until=20, speed=1) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('statusText').textContent === 'paused'", message="a paused replay reads as paused")
        assert page.eval("document.querySelectorAll('#treeInner .pulse').length") == 0, "nothing pulses while paused"
        page.wait_for("document.getElementById('nowBtn').textContent.startsWith('Now: Coder')", message="the Now summary")
        assert ":" not in page.eval("document.getElementById('nowBtn').textContent").removeprefix("Now:"), "no quoted message"
        page.click("#replayPlay")
        page.wait_for("document.getElementById('statusText').textContent === 'running'", message="playing")
        page.click("#nowBtn")
        page.wait_for("!document.getElementById('pop').hidden && document.querySelectorAll('#pop .popItem').length > 0", message="the popover")
        page.eval("document.querySelector('#pop .popItem').dataset.probe = '1'; 0")
        page.wait_for("new Promise((done) => setTimeout(() => done(true), 1500))")
        stable = page.eval("""(() => { const item = document.querySelector('#pop .popItem[data-probe]');
            return {kept: !!item, focused: !!item && document.activeElement === item}; })()""")
        # The busy list can change while the run moves; when it did not, the very same buttons are still there.
        if stable["kept"]:
            assert stable["focused"], "the keyboard focus stays on the item"
        name = page.eval("document.querySelector('#pop .popItem .popName').textContent.replace(' · ', '')")
        page.click("#pop .popItem")
        page.wait_for(f"document.getElementById('pop').hidden && {PANEL_TITLE} === {_js(name)}", message="the agent's card from the popover")


def test_a_replay_restart_drops_the_selection_and_follows_again(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for("document.getElementById('statusText').textContent.startsWith('finished in')", message="the end")
        page.click(_row("Run npm test"))
        page.wait_for(PANEL_OPEN, message="a step selected")
        page.eval("window.__belloStaleRows = window.__belloMap.model.epoch; 0")
        page.eval("document.querySelector('#replayBar [data-action=\"restart\"]').click(); 0")
        page.wait_for("window.__belloMap.model.epoch !== window.__belloStaleRows", message="a new epoch after the restart")
        page.wait_for(f"!({PANEL_OPEN}) && {SELECTED} === '' && window.__belloMap.tree.follow", message="no stale selection, following")


def test_hidden_triage_stands_where_its_trigger_stands(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=13 * 60 + 35) as url, opened(browser, url) as page:
        # Triage is checking (hidden by default): no ring or tag of it lands on another agent's row.
        page.wait_for("window.__belloMap.model.now.triage !== undefined", message="triage checking")
        assert "TRIAGE" not in page.eval("[...document.querySelectorAll('#treeInner .tag')].map((t) => t.textContent)")
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        line = _line_for(page, "Triage: tests failed, no wake")
        page.click(line)
        npm = page.eval("window.__belloMap.findNode('Run npm test')")
        page.wait_for(f"{SELECTED} === {_js(npm)}", message="the triage line lights up the test run that triggered it")


def test_the_findings_checker_has_its_own_small_diamond_under_the_adversarys(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    # While the checker works (the story's 27:51-28:06), the map says so, and its marker is on the watch lane.
    with serving(project, sample=sample, until=27 * 60 + 58) as url, opened(browser, url) as page:
        page.wait_for("window.__belloMap.model.now.checker !== undefined", message="the checker checking")
        facts = page.eval("""(() => { const m = window.__belloMap.model, items = m.view().items;
            const at = (title) => items.findIndex((i) => m.title(i.n) === title);
            return {adversary: at('Adversary: report ready'), checker: at("Checking the adversary's report"),
                    tags: [...document.querySelectorAll('#treeInner .tag')].map((t) => t.textContent)}; })()""")
        assert facts["checker"] == facts["adversary"] + 1, facts
        assert "CHECKER" in facts["tags"], facts
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.eval("window.__belloMap.tree.scrollToNode(window.__belloMap.findNode('Findings checked')); 0")
        page.wait_for("!!document.querySelector('#treeInner .row[aria-label^=\"Findings checked: 2 findings kept\"]')",
                      message="the checker's row")
        # The join line is solid, in the adversary's color; the arrow to the coder starts at the checker.
        joins = page.eval("""[...document.querySelectorAll('#treeInner svg path')]
            .filter((p) => p.getAttribute('stroke') === '#FF7A8C').map((p) => p.getAttribute('stroke-dasharray'))""")
        assert "none" in joins and "5 5" in joins, joins
        page.click("#laneHeads .laneHead[data-group='watch']")
        page.wait_for("!document.getElementById('pop').hidden", message="the watch lane's agents")
        assert "Findings checker" in page.eval("document.getElementById('pop').textContent")


def test_search_results_follow_new_lines(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, until=30, speed=10) as url, opened(browser, url) as page:
        page.click("#termSearch")
        page.type("unittest")
        page.wait_for("/^\\d+ lines?$/.test(document.getElementById('termCount').textContent)", message="a count")
        before = int(page.eval("parseInt(document.getElementById('termCount').textContent, 10)"))
        page.click("#replayPlay")
        page.wait_for(f"parseInt(document.getElementById('termCount').textContent, 10) > {before}", timeout=20, message="the count to grow")
        page.wait_for("""(() => { const m = window.__belloMap; const hits = m.model.view().items.filter((i) => i.n.key && m.model.searchText(i.n).includes('unittest'));
            return hits.every((i) => m.tree.matches.has(i.n.id)); })()""", message="new matching key steps lit up")


def test_a_controller_that_dies_while_the_page_is_open_reads_as_stopped(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "dies"
    write_run(project)
    state = project / ".supervisor"
    config = json.loads((state / "config.json").read_text())
    (state / "config.json").write_text(json.dumps({**config, "status": "running"}))
    alive = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        lines = (state / "activity.jsonl").read_text().splitlines(keepends=True)
        meta = json.loads(lines[0])
        (state / "activity.jsonl").write_text(json.dumps({**meta, "pid": alive.pid}) + "\n" + "".join(lines[1:]))
        with serving(project, live=True) as url, opened(browser, url) as page:
            page.wait_for("document.getElementById('statusText').textContent === 'running'", message="a live run")
            alive.kill()
            alive.wait()
            page.wait_for("document.getElementById('statusText').textContent === 'stopped'", timeout=15, message="stopped once the controller is gone")
            page.wait_for("window.__belloMap.term.lines().some((l) => (l.note || '').startsWith('Stopped:'))", message="the terminal's stop note")
            page.wait_for("document.querySelectorAll('#treeInner .pulse').length === 0", message="no pulsing")
    finally:
        if alive.poll() is None:
            alive.kill()


def test_rows_and_lines_are_one_tab_stop_each_and_keep_the_keyboard(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url, height=700) as page:
        assert page.eval("document.querySelectorAll('#treeInner .row[tabindex=\"0\"]').length") == 1
        first = page.eval("document.querySelector('#treeInner .row[tabindex=\"0\"]').dataset.id")
        page.eval("document.querySelector('#treeInner .row[tabindex=\"0\"]').focus(); 0")
        page.key("ArrowUp")
        page.wait_for(f"document.activeElement.classList.contains('row') && document.activeElement.dataset.id !== {_js(first)}", message="ArrowUp moves to the row above")
        assert not page.eval(PANEL_OPEN), "moving the focus selects nothing"
        page.key("Enter")
        page.wait_for(PANEL_OPEN, message="Enter opens the focused row")
        page.key("Escape")
        page.wait_for(f"!({PANEL_OPEN}) && document.activeElement.classList.contains('row')", message="the focus back on the row")
        # A terminal line keeps the keyboard even when it scrolls out of the drawn range.
        assert page.eval("document.querySelectorAll('#termInner .tl[tabindex=\"0\"]').length") == 1
        page.eval("document.querySelector('#termInner .tl[tabindex=\"0\"]').focus(); 0")
        for _ in range(6):
            page.key("PageUp")
        page.wait_for(NEXT_FRAMES)
        page.key("ArrowUp")
        page.wait_for("document.activeElement.classList.contains('tl')", message="the focus still on a terminal line")


def test_the_panel_takes_the_focus_on_a_phone_and_leaves_the_terminal_free_on_a_narrow_screen(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url, width=390, height=844) as page:
        page.eval("window.__belloMap.select('node', window.__belloMap.findNode('Run npm test'), {from: 'term'}); 0")
        page.wait_for(f"{PANEL_OPEN} && document.getElementById('panel').contains(document.activeElement)", message="the focus in the panel")
        assert page.eval("document.querySelector('#work > .mapCol').inert && document.getElementById('rail').inert")
        page.key("Escape")
        page.wait_for(f"!({PANEL_OPEN}) && !document.querySelector('#work > .mapCol').inert", message="everything usable again")
    with serving(project, sample=sample) as url, opened(browser, url, width=1024, height=768) as page:
        page.click(_row("Run npm test"))
        page.wait_for(PANEL_OPEN, message="the panel over the map")
        boxes = page.eval("""(() => { const p = document.getElementById('panel').getBoundingClientRect(), t = document.getElementById('term').getBoundingClientRect();
            const s = document.getElementById('termSearch').getBoundingClientRect(); return {panelBottom: p.bottom, termTop: t.top, searchLeft: s.left, panelLeft: p.left}; })()""")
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
    keys = _describe_story(project, sample=sample)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.eval("window.__narrXss = undefined; 0")
        page.wait_equal("document.getElementById('taskTitle').textContent", "Markdown table formatter", message="the short task title")
        assert page.eval("document.getElementById('taskTitle').title") == (
            "The task and this run's settings: Build a Markdown table formatter")
        assert page.eval("document.title") == "Markdown table formatter · Bello run map"
        # Map rows: the described key step, a title that names a subagent, and a dropped description.
        page.wait_for(f"!!document.querySelector({_js(_row('First test run fails two checks'))})", message="the described row")
        for title in ("Width rules starts", "Renderer survey starts", "Result from Width rules", "Renderer survey comes back",
                      "Spawn 2 subagents"):
            page.eval(f"window.__belloMap.tree.scrollToNode(window.__belloMap.findNode({_js(title)})); 0")
            page.wait_for(f"!!document.querySelector({_js(_row(title))})", message=f"the row {title!r}")
        assert page.eval("[...document.querySelectorAll('#treeInner .rowTitle')].every((e) => !/Subagent \\d/.test(e.textContent))")
        # The terminal: the key step's line shows the description's title, a small action keeps Bello's.
        line = _line_for(page, "First test run fails two checks")
        assert "First test run fails two checks" in page.eval(f"document.querySelector({_js(line)}).textContent")
        fetch = _line_for(page, "Fetch spec.example.org")
        text = page.eval(f"document.querySelector({_js(fetch)}).textContent")
        assert "Fetch spec.example.org" in text and "Spec page fetched" not in text and "Sub 1" in text, text
        assert page.eval(f"document.querySelector({_js(fetch)}).title").startswith("Renderer survey (Sub 1) (Survey how common")
        # The panel: the summary first, who wrote it and Bello's title; HTML in it is text.
        page.eval(MARK_PANEL)
        page.click(_row("First test run fails two checks"))
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && {PANEL_TITLE} === 'First test run fails two checks'", message="the panel")
        facts = page.eval("""(() => ({summary: document.querySelector('#panel .nsum').textContent,
            note: document.querySelector('#panel .nnote').textContent,
            order: [...document.querySelector('#panel .stack').children].map((e) => e.className).slice(0, 4),
            bad: document.querySelectorAll('#panel img, #panel script, #panel [onerror]').length,
            command: !!document.querySelector('#panel .jobCmd')}))()""")
        assert facts["summary"].startswith("The coder ran npm test.") and '<img src=x onerror="window.__narrXss = 1">' in facts["summary"]
        assert facts["note"] == "Described by claude-haiku-5-5 · Bello's title: Run npm test"
        assert facts["order"][:3] == ["panelHead", "ptitle", "narr"], facts["order"]
        assert facts["bad"] == 0 and facts["command"] and page.eval("window.__narrXss === undefined")
        # The agent card: the new name with Bello's short tag beside it.
        page.eval(f"window.__belloMap.select('agent', {_js(NS.agents(project, sample=sample)['Subagent 1'])}, {{from: 'panel'}}); 0")
        page.wait_for(f"{PANEL_TITLE} === 'Renderer surveySub 1'", message="the agent card")
        assert page.eval("document.querySelector('#panel h2').getAttribute('aria-label')") == "Renderer survey (Sub 1)"
        assert page.eval("document.querySelector('#panel .nnote').textContent") == "Named by claude-haiku-5-5 · Bello calls it Subagent 1"
        page.eval("window.__belloMap.closePanel(); 0")
        # Settings: the line about this run's descriptions, then the setting turns them off everywhere.
        page.click("#railSettings")
        page.wait_equal("document.getElementById('setNarr').textContent",
                        "This run has descriptions from claude-haiku-5-5 (2 steps and 2 subagent names).",
                        message="the descriptions line")
        page.click("#settingsScreen [data-key='narration'] input")
        page.click("#railMap")
        page.wait_equal("document.getElementById('taskTitle').textContent", "Build a Markdown table formatter", message="Bello's task title")
        page.eval(f"window.__belloMap.tree.scrollToNode(window.__belloMap.findNode('Run npm test')); 0")
        page.wait_for(f"!!document.querySelector({_js(_row('Run npm test'))})", message="Bello's own title again")
        page.eval(f"window.__belloMap.tree.scrollToNode(window.__belloMap.findNode('Subagent 2 starts')); 0")
        page.wait_for(f"!!document.querySelector({_js(_row('Subagent 2 starts'))})", message="Bello's subagent names again")
        page.eval(MARK_PANEL)
        page.click(_row("Run npm test"))
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && {PANEL_TITLE} === 'Run npm test'", message="the panel without a description")
        assert page.eval("document.querySelector('#panel .nsum') === null && document.querySelector('#panel .nnote') === null")


def test_a_description_that_arrives_live_changes_only_the_title_text(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "live"
    write_run(project)
    keys = NS.keys(project)
    with serving(project, live=True) as url, opened(browser, url) as page:
        page.click("#railSettings")
        page.wait_equal("document.getElementById('setNarr').textContent",
                        "This run has no descriptions. To add them to a finished run: bello describe <project folder>. "
                        "A run started with --ui describes itself as it goes.", message="no descriptions yet")
        page.click("#railMap")
        page.eval(f"window.__belloMap.tree.scrollToNode(window.__belloMap.findNode('Run npm test')); 0")
        page.wait_for(f"!!document.querySelector({_js(_row('Run npm test'))})", message="the row")
        page.eval(MARK_PANEL)
        page.click(_row("Run npm test"))
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && {PANEL_TITLE} === 'Run npm test'", message="the panel")
        page.eval("document.querySelector('#panel .jobCmd').dataset.kept = '1'; 0")
        geometry = """(() => [...document.querySelectorAll('#treeInner .row, #termInner .tl')].map((e) => {
            const r = e.getBoundingClientRect(); return [e.dataset.id, Math.round(r.top), Math.round(r.height), Math.round(r.width)]; })
            .sort((a, b) => (a[0] < b[0] ? -1 : 1)))()"""
        before = page.eval(geometry)
        command_top = "Math.round(document.querySelector('#panel .jobCmd').getBoundingClientRect().top)"
        top = page.eval(command_top)
        NS.write(project, NS.record(steps=[{"key": keys["Run npm test"]["key"], "title": "First test run fails two checks",
                                            "summary": "The coder ran npm test. Two of eight checks failed."}],
                                    task="Markdown table formatter"))
        page.wait_for(f"!!document.querySelector({_js(_row('First test run fails two checks'))})", timeout=10, message="the new title")
        page.wait_for(f"{PANEL_TITLE} === 'First test run fails two checks'", message="the open panel's title")
        page.wait_for(NEXT_FRAMES)
        assert page.eval(geometry) == before, "rows and lines keep their place and size"
        assert page.eval("document.querySelector('#panel .jobCmd').dataset.kept === '1'"), "the panel was patched, not redrawn"
        assert page.eval(command_top) == top and page.eval("document.querySelector('#panel .nsum') === null"), \
            "nothing in the open panel moves: the summary waits for the next time the step opens"
        assert page.eval("document.getElementById('taskTitle').textContent") == "Markdown table formatter"
        # Opened again, the step starts with its summary.
        page.eval("window.__belloMap.closePanel(); 0")
        page.eval(MARK_PANEL)
        page.click(_row("First test run fails two checks"))
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && !!document.querySelector('#panel .nsum')", message="the summary")


def test_described_review_steps_keep_their_verdict_and_the_terminal_keeps_the_keyboard(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "verdict"
    write_run(project)
    keys = NS.keys(project)
    NS.write(project, NS.record(steps=[{"key": keys["Completion review: accept, attempt 1"]["key"],
                                        "title": "Reviewer checks the finished formatter", "summary": "It looked at the work."}]))
    with serving(project, live=True) as url, opened(browser, url) as page:
        row = _row("Reviewer checks the finished formatter")
        page.eval(f"window.__belloMap.tree.scrollToNode(window.__belloMap.findNode('Reviewer checks the finished formatter')); 0")
        page.wait_for(f"!!document.querySelector({_js(row)})", message="the described review")
        assert "accept" in page.eval(f"[...document.querySelectorAll({_js(row + ' .pill')})].map((e) => e.textContent).join(' ')"), \
            "the verdict pill stays: the model's title does not repeat it"
        line = _line_for(page, "Rerun npm test")
        page.eval(f"document.querySelector({_js(line)}).focus(); 0")
        NS.write(project, NS.record(steps=[{"key": keys["Declare ready"]["key"], "title": "Coder says the formatter is done",
                                            "summary": "The coder declared the task ready."}]))
        page.wait_for("window.__belloMap.model.title(window.__belloMap.model.byId.get("
                      f"{_js(keys['Declare ready']['node'])})) === 'Coder says the formatter is done'", message="the new description")
        page.wait_for(NEXT_FRAMES)
        assert page.eval(f"document.activeElement === document.querySelector({_js(line)})"), "the focused line keeps the focus"


def test_names_that_arrive_while_a_step_is_open_change_its_text_in_place(browser: Browser, tmp_path: Path) -> None:
    project = tmp_path / "names"
    write_run(project)
    subs = NS.agents(project)
    with serving(project, live=True) as url, opened(browser, url) as page:
        page.eval(f"window.__belloMap.tree.scrollToNode(window.__belloMap.findNode('Result from Subagent 2')); 0")
        page.wait_for(f"!!document.querySelector({_js(_row('Result from Subagent 2'))})", message="the row")
        page.eval(MARK_PANEL)
        page.click(_row("Result from Subagent 2"))
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && {PANEL_TITLE} === 'Result from Subagent 2'", message="the panel")
        page.eval("document.querySelector('#panel .stack').dataset.kept = '1'; 0")
        NS.write(project, NS.record(agents=[{"key": subs["Subagent 2"], "name": "Width rules"}]))
        page.wait_for(f"{PANEL_TITLE} === 'Result from Width rules'", message="the new name in the open panel")
        text = page.eval("document.getElementById('panel').textContent")
        assert "The result of Width rules arrived." in text and "Subagent 2" not in text.replace("Bello calls it Subagent 2", "")
        assert page.eval("document.querySelector('#panel .stack').dataset.kept === '1'"), "patched in place"
        # The setting turns them off again, also in the open panel.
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
        page.wait_for("window.__belloMap.tree.matches.size === 1", message="its key step lit up on the map")


def test_two_maps_open_at_once_keep_each_others_settings(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        result = page.wait_for("""import('/static/settings.js').then(({ Settings }) => {
            const a = new Settings(), b = new Settings();   // two pages, each with its own copy
            a.set('narration', false);
            b.set('density', 'comfortable');
            return JSON.stringify(new Settings().values); })""", message="two pages' settings")
        values = json.loads(result)
        assert values["narration"] is False and values["density"] == "comfortable"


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
        page.click(_row("Spawn 2 subagents"))
        page.wait_for(f"{PANEL_OPEN} && {PANEL_REDRAWN} && !!document.querySelector('#panel .cardLabel')", message="the spawn panel")
        page.wait_for(NEXT_FRAMES)
        assert page.eval("(() => { const p = document.getElementById('panel'); return p.scrollWidth <= p.clientWidth + 1; })()"), \
            "nothing widens the panel"
        assert page.eval("[...document.querySelectorAll('#panel .ptag')].every((t) => t.getBoundingClientRect().height < 24)"), \
            "the Sub N tags stay on one line"
