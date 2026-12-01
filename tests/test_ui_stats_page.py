"""Savings and checks on the run map's page (``supervisor/ui/static/stats.js``) in a real headless browser:
the badge in the header, the card it opens and the stats page with its Advanced tabs.

The numbers themselves are checked in ``test_ui_stats.py``; here the page must show the server's numbers, open
and close as the handoff says, and report no error (the page's Content Security Policy forbids inline styles,
so a style written into markup would be one).
"""
from __future__ import annotations

import json
from pathlib import Path

from tests.support.browser import Browser
from tests.test_ui_page import PAUSE, _dated, _project, browser, opened, serving  # noqa: F401 - browser is a fixture

STATS = "window.__belloMap.stats"
READY = f"!!({STATS}.data && {STATS}.data.recorded)"
BADGE = "document.getElementById('savedBtn').textContent"
CARD_OPEN = "document.getElementById('savedWrap').classList.contains('open')"
PAGE_OPEN = "!!document.getElementById('statsPage') && !document.getElementById('statsPage').hidden"


def _finished(page: Browser) -> dict:
    page.wait_for("document.getElementById('statusText').textContent === 'Finished'", message="the end of the run")
    page.wait_for(f"{READY} && {STATS}.data.early.fixed === 3", timeout=15, message="the numbers of the finished run")
    return json.loads(page.eval(f"JSON.stringify({STATS}.data)"))


def test_the_badge_says_what_the_run_saved_and_what_more_a_switch_would_save(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        data = _finished(page)
        got = page.eval("""(() => { const b = document.getElementById('savedBtn'), q = (s) => (b.querySelector(s) || {}).textContent || '';
            return {word: q('.nb-word'), num: q('.nb-num'), pct: q('.nb-v em'), more: q('.nb-s'), spark: !!b.querySelector('svg polyline'),
              label: b.getAttribute('aria-label'), popup: b.getAttribute('aria-haspopup'), expanded: b.getAttribute('aria-expanded'),
              inTop: !!b.closest('#top'), old: document.querySelectorAll('.savedLabel, #savedValue').length}; })()""")
        assert got["word"] == "Saved" and got["num"] == "80.9K" and got["pct"] == "−43%", got
        # the switched-off saver worth the most, since it is worth 3% of the run or more
        top = [item for item in data["potential"] if item["shown"]][0]
        assert top["id"] == "keepwarm" and got["more"] == "+19% more with a warm cache", (got, top)
        assert got["spark"] and got["inTop"] and got["old"] == 0 and got["popup"] == "dialog" and got["expanded"] == "false", got
        assert got["label"].startswith("Saved 80.9K price-weighted tokens, 43% of what the run would have used"), got
    # a run of an older Bello recorded no usage: a dash, no number
    project, sample = _project("legacy-codex", tmp_path / "old")
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"!!{STATS}.data && document.getElementById('statusText').textContent === 'Finished'", message="the old run")
        assert page.eval("document.querySelector('#savedBtn .nb-num').textContent") == "–"
        assert page.eval("document.querySelector('#savedBtn .nb-s').textContent") == "not recorded by this Bello"
        page.eval(f"{STATS}.openCard(); 0")
        assert "older Bello" in page.eval("document.querySelector('#savedCard .q-co').textContent")


def test_the_card_opens_under_the_badge_with_four_squares_and_the_callout(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        _finished(page)
        assert page.eval(CARD_OPEN) is False and page.eval("getComputedStyle(document.getElementById('savedCard')).visibility") == "hidden"
        # hovering the badge opens the card; the pointer reaches the card over the bridge under the badge
        box = page.eval("(() => { const r = document.getElementById('savedBtn').getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2, r.bottom]; })()")
        page.hover(box[0], box[1])
        page.wait_for(f"{CARD_OPEN} && getComputedStyle(document.getElementById('savedCard')).opacity === '1'", message="the card")
        got = page.eval("""(() => { const c = document.getElementById('savedCard'), r = c.querySelector('.nv-card').getBoundingClientRect(),
              b = document.getElementById('savedBtn').getBoundingClientRect(), t = (s) => [...c.querySelectorAll(s)].map((e) => e.textContent);
            return {width: r.width, right: Math.abs(r.right - document.getElementById('savedWrap').getBoundingClientRect().right), below: r.top - b.bottom,
              title: t('.nv-title')[0], asof: t('.nv-asof')[0], open: t('.nv-open')[0], squares: t('.q-l > span:first-child'), tag: t('.q-tag')[0],
              big: t('.q-big'), frac: t('.q-frac .mono'), segs: [...c.querySelectorAll('.q-segs i')].map((e) => e.className),
              who: t('.q-who > div').map((x) => x.replace(/\\s+/g, ' ')), dots: c.querySelectorAll('.q-strip circle').length,
              stack: [...c.querySelectorAll('.q-stack b')].map((e) => e.className), legend: t('.q-leg span'),
              co: (c.querySelector('.q-co-t b') || {}).textContent, plus: t('.q-co-v > span')[0], cmd: t('.q-co-v code')[0],
              expanded: document.getElementById('savedBtn').getAttribute('aria-expanded'), festive: c.querySelectorAll('.nv-snow, .cardGarland svg').length}; })()""")
        assert got["width"] == 500 and got["right"] < 1 and 0 < got["below"] < 30, got
        assert got["title"] == "Savings and checks" and got["asof"] == "as of 35:02 · replay" and got["open"] == "Open stats →", got
        assert got["squares"] == ["Saved", "Time saved", "Bugs found", "Who caught them"] and got["tag"] == "before handoff", got
        assert got["big"] == ["80.9K", "−1m 00s"] and got["frac"] == ["3", "3"] and got["segs"] == ["f", "f", "f"], got
        assert got["dots"] == 3 and got["who"] == ["1Runtime supervisormid-run, while coding", "2Adversaryafter the work was declared ready"], got
        # what was saved: the savers that are on, and the estimate hatched
        assert got["legend"] == ["Smart Exec.", "Triage", "Distiller", "Rework ≈"] and got["stack"] == ["", "", "", "hatch"], got
        assert got["co"] == "Switch on Keep coder cache warm while it waits" and got["plus"] == "+19%" and got["cmd"] == "proposed mode", got
        assert got["expanded"] == "true" and got["festive"] == 0, "without the New Year mood: no snow, no garland"
        page.hover(box[0] - 60, box[2] + 60)
        page.wait_for(PAUSE.replace("MS", "250"))
        assert page.eval(CARD_OPEN) is True, "the pointer on the card keeps it open"
        page.hover(300, 500)
        page.wait_for(f"!{CARD_OPEN}", message="the card closed")
        # the keyboard opens it too, and Esc closes it
        page.eval(f"{STATS}.openCard(); 0")
        assert page.eval(CARD_OPEN) is True
        page.key("Escape")
        assert page.eval(CARD_OPEN) is False


def test_a_click_opens_the_stats_page_and_escape_returns_to_the_run(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        _finished(page)
        page.click("#savedBtn")
        page.wait_for(f"{PAGE_OPEN} && document.querySelectorAll('#statsPage .chart svg').length === 3 && !!{STATS}.data.ledger"
                      " && document.getElementById('statsPage').getAnimations().length === 0", message="the stats page, come in")
        got = page.eval("""(() => { const p = document.getElementById('statsPage'), t = (s) => [...p.querySelectorAll(s)].map((e) => e.textContent);
            return {title: t('.sp-title h2')[0], asof: t('.sp-asof')[0], tabs: t('.sp-tabs button'), on: t('.sp-tabs button.on'),
              heroes: t('.hero h3 > span:first-child'), big: t('.hero .big').map((x) => x.replace(/\\s+/g, ' ')),
              sections: t('.sp-body > div:not(.hero) > .card > h3 > span:first-child'), findings: p.querySelectorAll('.sp-body table.t')[0].rows.length,
              switches: t('.switch-row .nm b'), inert: document.getElementById('app').inert, focus: document.activeElement.className,
              cover: (() => { const r = p.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; })()}; })()""")
        assert got["title"] == "Savings and checks" and got["asof"] == "Build a Markdown table formatter · as of 35:02 · replay", got
        assert got["tabs"] == ["Overview", "Advanced stats"] and got["on"] == ["Overview"], got
        assert got["heroes"] == ["Saved", "Spent", "Caught early", "Time"] and got["big"][0] == "80.9K−43.1%" and got["big"][2] == "3bugs", got
        assert got["sections"] == ["Usage over the run", "Where the savings come from", "Caught early", "Savers and switches", "Spend by role", "Cache"], got
        assert got["findings"] == 4, "a row per finding under the head"
        assert got["switches"] == ["Smart Execution", "Cheap triage", "Completion review, adversary and supervisor", "Log distiller",
                                   "No Need For Context", "Keep coder cache warm while it waits"], got
        assert got["inert"] is True and got["focus"] == "back" and got["cover"] == [0, 0, 1440, 900], got
        # Advanced: four tabs
        page.click("#statsPage .sp-tabs button[data-tab='advanced']")
        assert page.eval("[...document.querySelectorAll('#statsPage .adv-nav button')].map((b) => b.textContent)") == [
            "Savers", "Rework math", "Request ledger", "Method and data"]
        seen = {}
        for key in ("mech", "rework", "ledger", "method"):
            page.click(f"#statsPage .adv-nav button[data-adv='{key}']")
            seen[key] = page.eval("[...document.querySelectorAll('#statsPage .card > h3 > span:first-child')].map((e) => e.textContent)")
        assert seen["mech"] == ["Smart Execution · long waits held", "Cheap triage", "Log distiller · on", "No Need For Context · on"], seen
        assert seen["rework"] == ["Rework avoided, finding by finding"] and seen["ledger"] == ["Request ledger · last 5"], seen
        assert seen["method"] == ["How each number is counted", "Where the data comes from", "Left out on purpose"], seen
        # The ledger's output: this story's coder is Codex, which names the output of each request. Where the engine
        # reports output once per turn (Claude Code), a request shows a dash, never a zero nobody recorded, and the
        # turn's last request the whole turn's output, marked; a note under the table says so.
        page.click("#statsPage .adv-nav button[data-adv='ledger']")
        cells = "[...document.querySelectorAll('#statsPage table.t tr')].slice(1).map((r) => r.cells[6].textContent)"
        assert page.eval(cells) == ["600"] * 5 and page.eval("document.querySelectorAll('#statsPage .card > .note').length") == 0
        page.eval(f"""(() => {{ const s = {STATS};
            s.data = {{...s.data, ledger: s.data.ledger.map((r, i) => i === 0 ? {{...r, out: 1800, outOf: 'turn'}} : i < 3 ? {{...r, out: null}} : r)}};
            s.renderPage(true); }})()""")
        assert page.eval(cells) == ["turn 1.8K", "—", "—", "600", "600"]
        assert "once per turn" in page.eval("document.querySelector('#statsPage .card > .note').textContent")
        # Esc returns to the run, and the badge has the focus again
        page.key("Escape")
        assert page.eval(PAGE_OPEN) is False and page.eval("document.getElementById('app').inert") is False
        assert page.eval("document.activeElement.id") == "savedBtn"
        # a click on the card opens the page as well
        page.eval(f"{STATS}.openCard(); 0")
        page.click("#savedCard .nv-card")
        page.wait_for(PAGE_OPEN, message="the page from the card")
        page.click("#statsPage .back")
        assert page.eval(PAGE_OPEN) is False
        # the page opened while numbers asked for the badge are on their way gets its ledger as soon as they come,
        # not at the page's next refresh
        page.eval(f"(() => {{ const s = {STATS}; s.data = {{...s.data, ledger: undefined}}; s.load(); s.openPage(); }})()")
        page.wait_for(f"!!{STATS}.data.ledger && document.querySelectorAll('#statsPage table.t tr').length === 6", timeout=3,
                      message="the ledger of a page opened during the badge's request")


def test_the_numbers_follow_a_replay_and_the_card_wears_the_new_year_mood(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with _dated(browser, 12, 20), serving(project, sample=sample, until=600, speed=0.02) as url, opened(browser, url, holiday=True) as page:
        page.wait_for(READY, timeout=15, message="the first numbers")
        early = page.eval(f"{STATS}.data.now")
        assert 590 <= early <= 700, early
        page.eval(f"{STATS}.openCard(); 0")
        assert page.eval("document.querySelector('#savedCard .nv-asof').textContent").endswith(" · replay")
        # in the New Year mood the card has its snow and a garland along its top edge, drawn once
        assert page.eval("[document.querySelectorAll('#savedCard .nv-snow i').length, document.querySelectorAll('#savedCard .cardGarland .bulb').length > 5]") == [22, True]
        page.eval("window.__savedGarland = document.querySelector('#savedCard .cardGarland svg'); 0")
        page.eval("fetch('/api/replay', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Bello-CSRF': '1'}, body: JSON.stringify({action: 'speed', value: 1000})}); 0")
        page.eval("fetch('/api/replay', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Bello-CSRF': '1'}, body: JSON.stringify({action: 'play'})}); 0")
        page.wait_for(f"{STATS}.data.now >= 2000 && {STATS}.data.early.fixed === 3", timeout=30, message="the numbers at the end of the replay")
        assert page.eval("document.querySelector('#savedCard .q-big').textContent") == "80.9K", "the open card follows the run"
        assert page.eval("window.__savedGarland === document.querySelector('#savedCard .cardGarland svg')"), "the garland is not drawn again"
