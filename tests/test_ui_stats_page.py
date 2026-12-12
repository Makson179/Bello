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


def _draw(page: Browser, **fields: object) -> None:
    """The open card and the badge with these fields of the answer in place (the finished run asks for no other one)."""

    page.eval(f"(() => {{ const s = {STATS}; s.data = {{...s.data, ...{json.dumps(fields)}}}; s.cardKey = ''; s.render(); }})()")


CARD = """(() => { const c = document.querySelector('#savedCard .nv-card'), t = (s, e = c) => [...e.querySelectorAll(s)].map((x) => x.textContent);
    const tile = (e) => ({name: t('.q-l', e)[0], score: (t('.q-n', e)[0] || t('.q-big', e)[0] || null), word: t('.q-word', e)[0] || null, note: t('.q-c', e)[0],
      lit: e.querySelectorAll('.q-dial path.on').length, weak: !!e.querySelector('.q-dial.weak')});
    const all = c.querySelector('.q-all');
    return {saved: t('.q-pct')[0] || null, sum: t('.q-sum')[0] || null, against: t('.q-tag')[0] || null, all: all ? tile(all) : null, open: t('.q-open > div'),
      roles: [...c.querySelectorAll('.q-roles .q-t')].map(tile), scene: t('.q-scene-t, .q-scene-s'), sprite: !!c.querySelector('.q-scene svg'), alarm: c.classList.contains('alarm')}; })()"""


def test_the_badge_says_what_the_run_saved_and_how_many_bugs_were_caught(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        data = _finished(page)
        got = page.eval("""(() => { const b = document.getElementById('savedBtn'), q = (s) => (b.querySelector(s) || {}).textContent || '', r = b.getBoundingClientRect(),
              top = document.getElementById('top').getBoundingClientRect();
            return {word: q('.nb-word'), num: q('.nb-num'), pct: q('.nb-v em'), under: q('.nb-s'), spark: !!b.querySelector('svg polyline'),
              label: b.getAttribute('aria-label'), popup: b.getAttribute('aria-haspopup'), expanded: b.getAttribute('aria-expanded'),
              corners: getComputedStyle(b).borderRadius, edges: [innerWidth - r.right, r.top - top.top, Math.round(top.bottom - r.bottom)]}; })()""")
        # this story's model has no list price: the numbers are tokens
        assert data["unit"] is None and got["word"] == "Saved" and got["num"] == "80.9K" and got["pct"] == "−43%" and got["under"] == "3 bugs caught", got
        assert got["spark"] and got["popup"] == "dialog" and got["expanded"] == "false", got
        assert got["label"].startswith("Saved 80.9K price-weighted tokens, 43% of what the run would have cost"), got
        # a plain rectangle in the window's corner, as tall as the header
        assert got["corners"] == "0px" and got["edges"][:2] == [0, 0] and got["edges"][2] <= 1, got
        # dollars where every model has a price
        _draw(page, unit=2e-6)
        assert page.eval("document.querySelector('#savedBtn .nb-num').textContent") == "$0.162"
        # before the first check there is no number: it is a share of very little then, and jumps
        _draw(page, ended=False, perf={**data["perf"], "checked": False, "awake": False})
        assert page.eval("['.nb-num', '.nb-s'].map((s) => document.querySelector('#savedBtn ' + s).textContent)") == ["–", "no checks yet"]
    # a run of an older Bello recorded no usage: a dash, and the card still says how the roles did
    project, sample = _project("legacy-codex", tmp_path / "old")
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        page.wait_for(f"!!{STATS}.data && document.getElementById('statusText').textContent === 'Finished'", message="the old run")
        assert page.eval("['.nb-num', '.nb-s'].map((s) => document.querySelector('#savedBtn ' + s).textContent)") == ["–", "not recorded by this Bello"]
        page.eval(f"{STATS}.openCard(); 0")
        got = page.eval(CARD)
        assert got["saved"] is None and got["all"]["score"] and len(got["roles"]) == 4, got


def test_the_header_ends_at_the_window_s_edge_at_every_width(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        _finished(page)
        for width in (1440, 1221, 1220, 1101, 1100, 1061, 1060, 841, 840, 781, 780, 641):
            page.size(width, 800)
            page.wait_for(f"innerWidth === {width}")
            got = page.eval("""(() => { const r = document.getElementById('savedBtn').getBoundingClientRect(), v = document.querySelector('#savedBtn .nb-v');
                return {shown: r.width > 0, past: r.width ? Math.round(r.right - innerWidth) : 0, cut: v.scrollWidth - v.clientWidth}; })()""")
            assert got == {"shown": width > 780, "past": 0, "cut": 0}, (width, got)


def test_the_card_covers_the_graph_s_right_side_with_what_was_saved_and_every_role_s_score(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        data = _finished(page)
        assert page.eval(CARD_OPEN) is False and page.eval("getComputedStyle(document.getElementById('savedCard')).visibility") == "hidden"
        box = page.eval("(() => { const r = document.getElementById('savedBtn').getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2, r.bottom]; })()")
        page.hover(box[0], box[1])
        page.wait_for(f"{CARD_OPEN} && getComputedStyle(document.getElementById('savedCard')).opacity === '1'"
                      " && document.getElementById('savedCard').getAnimations().length === 0", message="the card")
        place = page.eval("""(() => { const r = document.querySelector('#savedCard .nv-card').getBoundingClientRect(), g = document.getElementById('graphArea').getBoundingClientRect(),
              c = document.querySelector('#savedCard .nv-card'), hits = (x, y) => !!document.elementFromPoint(x, y).closest('#savedCard');
            const dark = (e) => getComputedStyle(e).backgroundColor.match(/\\d+/g).slice(0, 3).reduce((a, x) => a + +x, 0);
            return {width: r.width, right: innerWidth - r.right, top: Math.abs(r.top - g.top), bottom: r.bottom - g.bottom, scrolls: c.scrollHeight - c.clientHeight, inWindow: innerHeight - r.bottom,
              over: [hits(r.left + 5, r.top + 20), hits(r.right - 5, r.bottom - 20)], darker: dark(c) < dark(document.body),
              title: c.querySelector('.nv-title').textContent, asof: c.querySelector('.nv-asof').textContent, link: c.querySelector('.nv-open').textContent,
              expanded: document.getElementById('savedBtn').getAttribute('aria-expanded'), font: getComputedStyle(c.querySelector('.q-n')).fontFamily === getComputedStyle(document.body).fontFamily}; })()""")
        assert place["width"] == 560 and place["right"] == 0 and place["top"] <= 1.5 and place["over"] == [True, True] and place["darker"], place
        # it ends where the graph does, or goes on over the terminal where it says more than fits there; all of it is in the window
        assert place["bottom"] >= -1 and place["inWindow"] >= 0 and place["scrolls"] <= 1, place
        assert place["title"] == "Savings and checks" and place["asof"] == "as of 35:02 · replay" and place["link"] == "Open stats →" and place["font"], place
        assert place["expanded"] == "true"
        got = page.eval(CARD)
        assert (got["saved"], got["sum"], got["against"]) == ("−43.1%", "80.9Ktokens", "against the run without Bello"), got
        # every score is the server's: the run's on the big dial, then the roles that took part, two in a row
        assert got["all"]["name"] == "Overall performance" and got["all"]["score"] == str(data["perf"]["score"]) and got["all"]["note"] == "3 bugs caught and fixed before handoff", got
        assert [(x["name"], x["score"], x["note"]) for x in got["roles"]] == [
            ("Coder", "56", "3 missed, caught later"), ("Runtime supervisor", "89", "stepped in once"), ("Completion review", "67", "2 bugs slipped past it"),
            ("Adversary", "83", "2 of 2 claims confirmed")] and [x["score"] for x in data["perf"]["roles"]] == [56, 89, 67, 83], (got, data["perf"])
        assert [x["weak"] for x in got["roles"]] == [True, False, True, False], "a score under 70 is yellow"
        rows = page.eval("[...document.querySelectorAll('#savedCard .q-roles .q-t')].map((e) => Math.round(e.getBoundingClientRect().top))")
        assert rows[0] == rows[1] < rows[2] == rows[3]
        assert not got["alarm"] and got["open"] == []
        # the chart ends at the badge's numbers, and names the run's stretches
        chart = page.eval("[...document.querySelectorAll('#savedCard .q-chart text')].map((e) => e.textContent)")
        assert chart[-4:] == ["187K", "without savings", "107K", "used"] and chart[0] == "Coding", chart
        page.hover(box[0] - 60, box[2] + 60)
        page.wait_for(PAUSE.replace("MS", "250"))
        assert page.eval(CARD_OPEN) is True, "the pointer on the card keeps it open"
        page.hover(300, 500)
        page.wait_for(f"!{CARD_OPEN}", message="the card closed")
        # the pointer that only passes over the badge opens nothing
        page.hover(box[0], box[1])
        page.hover(300, 500)
        page.wait_for(PAUSE.replace("MS", "250"))
        assert page.eval(CARD_OPEN) is False
        # the keyboard opens it too, and Esc closes it
        page.eval(f"{STATS}.openCard(); 0")
        assert page.eval(CARD_OPEN) is True
        page.key("Escape")
        assert page.eval(CARD_OPEN) is False


def test_the_card_says_what_the_run_is_at_and_gives_no_score_nobody_checked(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    coder = {"id": "coder", "label": "Coder", "bugs": 0, "required": 6, "passed": 0, "restarts": 0, "again": 0, "denied": 0, "by": {}, "score": 91}
    reviewer = {"id": "reviewer", "label": "Completion review", "decision": "accept", "slipped": 0, "since": None, "score": None}
    adversary = {"id": "adversary", "label": "Adversary", "kept": 0, "claims": 0, "done": False, "since": 84.0, "score": None}
    perf = {"checked": True, "awake": True, "doing": "adversary", "roles": [coder, reviewer, adversary], "open": [], "fixed": 0, "score": 91}
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        data = _finished(page)
        page.eval(f"{STATS}.openCard(); 0")
        # before the first check: the mascot naps, and there is nothing else
        _draw(page, ended=False, perf={**perf, "checked": False, "awake": False, "score": None, "roles": [{**coder, "score": None}]})
        got = page.eval(CARD)
        assert got["scene"] == ["Nothing here yet, folks", "Wake me up after the first check."] and got["sprite"] and got["saved"] is None and got["all"] is None, got
        # the review accepted, the adversary is at work
        _draw(page, ended=False, perf=perf)
        got = page.eval(CARD)
        assert got["all"]["name"] == "Overall so far" and got["all"]["score"] == "91" and got["all"]["note"] == "passed the review, the adversary is testing it", got
        assert [(x["score"], x["word"], x["note"]) for x in got["roles"]] == [
            ("91", None, "nothing missed so far"), (None, "Accepted", "scored after the adversary"), (None, "Looking for bugs", "since 01:24")], got
        # bugs are open: their names, and the light turns red
        titles = ["Empty input crashes.", "A newline is accepted.", "Wide rows are cut.", "No header, no row."]
        _draw(page, ended=False, perf={**perf, "doing": "coder", "open": titles, "score": 80, "roles": [{**coder, "bugs": 4, "score": 79}]})
        got = page.eval(CARD)
        assert got["alarm"] and got["all"]["note"] == "4 bugs open, the coder is fixing them" and got["open"] == [
            "Empty input crashes", "A newline is accepted", "Wide rows are cut", "and 1 more"], got
        _draw(page, ended=True, perf={**perf, "doing": "coder", "open": titles[:1], "score": 80, "roles": [{**coder, "bugs": 1, "score": 79}]})
        assert page.eval(CARD)["all"]["note"] == "1 bug open, never fixed"
        # the supervisor caught something before any review: there is something to say, and no score yet
        _draw(page, ended=False, perf={**perf, "checked": False, "doing": "coder", "open": titles[:1], "score": None, "roles": [
            {**coder, "bugs": 1, "score": None}, {"id": "supervisor", "label": "Runtime supervisor", "stopped": 1, "passed": 3, "slipped": 0, "score": None}]})
        got = page.eval(CARD)
        assert (got["all"]["score"], got["all"]["word"]) == (None, "No score yet") and [(x["word"], x["note"]) for x in got["roles"]] == [
            ("Coding", "scored after the review"), ("Stepped in", "scored after the review")], got
        # over, and nobody checked the work: what was saved, and the mascot with its paddle
        _draw(page, ended=True, perf={**perf, "checked": False, "awake": False, "score": None, "roles": [{**coder, "score": None}]})
        got = page.eval(CARD)
        assert got["scene"] == ["No judges, no score", "Add a review to the next run."] and got["sprite"] and got["saved"] == "−43.1%" and got["all"] is None, got
        # a map server older than the page's files sends no scores: the card opens all the same
        _draw(page, perf=None, curve=None, ended=None)
        assert page.eval(CARD)["scene"] == ["An older map server is running", "Restart the run map to see the numbers."]
        assert data["perf"]["checked"]


def test_a_dial_lights_as_many_pieces_as_the_score(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        _finished(page)
        dial = f"""((score, big) => {{ const d = {STATS}.dial(score, 'Coder', big), p = [...d.querySelectorAll('path:not(.q-needle)')], n = d.querySelector('path.q-needle');
            return {{lit: p.filter((x) => x.classList.contains('on')).length, all: p.length, weak: d.classList.contains('weak'), name: d.getAttribute('aria-label'),
              tip: n ? n.getAttribute('d').split('L')[1].trim().split(' ').map(Number) : null}}; }})"""
        assert page.eval(f"{dial}(50, false)") == {"lit": 9, "all": 18, "weak": True, "name": "Coder: 50 of 100", "tip": None}
        assert page.eval(f"{dial}(70, false).weak") is False and page.eval(f"{dial}(69, false).weak") is True
        # the needle's hub is at 80, 75: 0 points left, 50 straight up, 100 right
        assert [page.eval(f"{dial}({score}, true)")["tip"] for score in (0, 50, 100)] == [[28, 75], [80, 23], [132, 75]]
        assert [page.eval(f"{dial}({score}, true)")["lit"] for score in (0, 50, 100)] == [0, 12, 24]


def test_the_graph_s_end_stays_left_of_the_open_card(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        _finished(page)
        end = """(() => { const g = window.__belloMap.graph, b = g.scroll.getBoundingClientRect();
            return {end: b.left + g.headWidth() + g.geo.contentRight - g.scroll.scrollLeft, left: g.scroll.scrollLeft, card: innerWidth - 560}; })()"""
        before = page.eval(end)
        assert before["end"] > before["card"], "this run's end is where the card opens"
        page.eval(f"{STATS}.openCard(); 0")
        page.wait_for("window.__belloMap.settled()", message="the graph, moved")
        moved = page.eval(end)
        assert moved["end"] <= moved["card"] + 1, moved
        page.eval(f"{STATS}.closeCard(); 0")
        page.wait_for("window.__belloMap.settled()", message="the graph, back")
        assert page.eval(end)["left"] == before["left"] and page.eval("window.__belloMap.graph.cover") == 0
        # a view the person moved themselves stays where it is
        page.eval("window.__belloMap.graph.setFollow(false); 0")
        still = page.eval(end)["left"]
        page.eval(f"{STATS}.openCard(); 0")
        page.wait_for("window.__belloMap.settled()")
        assert page.eval(end)["left"] == still


def test_a_click_opens_the_stats_page_and_escape_returns_to_the_run(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        data = _finished(page)
        page.click("#savedBtn")
        page.wait_for(f"{PAGE_OPEN} && document.querySelectorAll('#statsPage .chart svg').length === 2 && !!{STATS}.data.ledger"
                      " && document.getElementById('statsPage').getAnimations().length === 0", message="the stats page, come in")
        got = page.eval("""(() => { const p = document.getElementById('statsPage'), t = (s) => [...p.querySelectorAll(s)].map((e) => e.textContent);
            return {title: t('.sp-title h2')[0], asof: t('.sp-asof')[0], tabs: t('.sp-tabs button'), on: t('.sp-tabs button.on'),
              heroes: t('.hero .lit-lead'), big: t('.hero .lit-num'), under: t('.hero .lit-sub'),
              sections: t('.sec-head h3, .gl-lead, .card > h3 > span:first-child'), numbers: t('.gl-num'), findings: p.querySelectorAll('.bug').length,
              switches: t('[data-sec=savers] .saver-name'), roles: t('[data-sec=roles] .saver-name'),
              inert: document.getElementById('app').inert, focus: document.activeElement.className,
              cover: (() => { const r = p.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; })()}; })()""")
        assert got["title"] == "Savings and checks" and got["asof"] == "Build a Markdown table formatter · as of 35:02 · replay", got
        assert got["tabs"] == ["Overview", "Advanced stats"] and got["on"] == ["Overview"], got
        assert got["heroes"] == ["This run saved", "It spent", "The checks caught", "Smart Execution saved"], got
        assert got["big"][0] == "80.9K" and got["under"][0] == "−43.1% of what it would have used" and (got["big"][2], got["under"][2]) == ("3", "bugs before handoff"), got
        assert got["sections"] == ["Caught early", "You can save up to", "The checks took"], got
        # the page is the four numbers, the bugs and the two wide charts, and nothing under them
        assert page.eval("[...document.querySelector('#statsPage .sp-body').children].map((c) => c.dataset.sec || c.className)") == ["hero", "caught", "savers", "roles"]
        assert got["findings"] == 3, "a card per bug"
        assert got["switches"] == ["Review, adversary and supervisor", "Cheap triage", "Smart Execution", "Log distiller", "No Need For Context"], got
        assert got["roles"][0] == "Coder" and len(got["roles"]) == len(data["bands"]) and got["numbers"][0] == "43.1%", (got, data["bands"])
        assert page.eval("document.querySelectorAll('#statsPage .hero .lit > *').length") == 12, "a tile is the words that lead to its number, the number and one line"
        assert got["inert"] is True and got["focus"] == "back" and got["cover"] == [0, 0, 1440, 900], got
        # the two wide charts: what each saver saved and what each role spent, with the run's moments named over them
        charts = page.eval("""[...document.querySelectorAll('#statsPage svg.stack')].map((e) => ({label: e.getAttribute('aria-label'),
            title: e.querySelector('text.chartTitle').textContent, marks: [...e.querySelectorAll('text.markName')].map((x) => x.textContent),
            end: e.querySelector('text.endName').textContent, shapes: e.querySelectorAll('path').length}))""")
        assert charts[0]["label"] == ("Tokens saved over the run, by saver: Smart Execution 11.0K, Cheap triage 39.4K, Log distiller 21.7K, "
                                      "Rework avoided 8.8K. 80.9K in all."), charts
        assert charts[0]["title"] == "Tokens saved so far, by saver" and charts[0]["end"] == "80.9K saved" and charts[0]["shapes"] > 8, charts
        assert charts[0]["marks"] == ["Supervisor steps in · 17:41", "Coder says ready · 24:26", "Adversary finds 2 bugs · 27:51", "Ready again · 34:45"], charts
        assert charts[1]["label"] == "Spend over the run, stacked by role: Coder 107K." and charts[1]["end"] == "107K spent" and charts[1]["marks"] == charts[0]["marks"], charts
        # Advanced: four tabs
        page.click("#statsPage .sp-tabs button[data-tab='advanced']")
        assert page.eval("[...document.querySelectorAll('#statsPage .adv-nav button')].map((b) => b.textContent)") == [
            "Savers", "Rework math", "Request ledger", "Method and data"]
        seen = {}
        for key in ("mech", "rework", "ledger", "method"):
            page.click(f"#statsPage .adv-nav button[data-adv='{key}']")
            seen[key] = page.eval("[...document.querySelectorAll('#statsPage .card > h3 > span:first-child')].map((e) => e.textContent)")
        assert seen["mech"] == ["Smart Execution · long waits held", "Cheap triage", "Log distiller · on", "No Need For Context · on", "Cheaper models"], seen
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


def test_a_bug_is_a_card_and_the_row_of_cards_scrolls_once_they_are_many(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    look = """(() => { const p = document.getElementById('statsPage'), t = p.querySelector('.bug-track'), box = t.getBoundingClientRect();
        const sides = [...t.children].map((c) => c.getBoundingClientRect());
        return {n: sides.length, rows: new Set(sides.map((r) => Math.round(r.top))).size, whole: sides.filter((r) => r.left >= box.left - 1 && r.right <= box.right + 1).length,
          arrows: p.querySelectorAll('.bug-nav button').length, two: t.classList.contains('two'), drag: t.classList.contains('drag'),
          fits: t.scrollWidth <= t.clientWidth + 1, sub: p.querySelector('.sec-sub').textContent}; })()"""
    card = ("((i) => [...document.querySelectorAll('#statsPage .bug')[i].querySelectorAll('.bug-id, .bug-by, .bug-at, h4, .bug-point .k, .bug-point .t, "
            ".bug-state, .bug-later')].map((e) => e.textContent))")

    def show(page: Browser, n: int) -> dict:
        # n bugs: the story's own, repeated, each with the points of a checker's report; the second is still being fixed
        page.eval(f"""(() => {{ const s = {STATS}, own = s.data.early.rows.filter((r) => r.kind !== 'false');
            const rows = Array.from({{length: {n}}}, (_, i) => ({{...own[i % own.length], id: 'F' + (i + 1), outcome: i === 1 ? 'fixing' : 'fixed',
              points: [['Cause', 'the regex ends with $.'], ['Probe', 'parse(x)'], ['Observed', 'it returned True.'], ['Why it matters', 'a bad row is stored.']]}}));
            s.data = {{...s.data, early: {{...s.data.early, rows, caught: {n}}}}}; s.renderPage(true); }})()""")
        return page.eval(look)

    with serving(project, sample=sample) as url, opened(browser, url) as page:
        _finished(page)
        page.eval(f"{STATS}.openPage(); 0")
        page.wait_for(f"{PAGE_OPEN} && document.querySelectorAll('#statsPage .bug').length === 3 && !!{STATS}.data.ledger && !{STATS}.loading", message="the cards")
        got = page.eval(look)
        # the story's three bugs share one row: nothing to scroll, so no arrows
        assert (got["n"], got["rows"], got["whole"], got["arrows"], got["two"], got["drag"], got["fits"]) == (3, 1, 3, 0, False, False, True), got
        assert got["sub"] == "3 bugs found before handoff · all fixed", got
        # the supervisor's catch says what it told the coder; this story's checker wrote no points under its findings
        assert page.eval(card + "(0)") == ["C1", "Runtime supervisor", "17:41", "The same test failure came back after edits; point the coder at the two failing cases",
                                            "Look at the two failing cases and the row-padding code, fix them, then rerun only the formatter tests.", "Fixed 19:36"]
        assert page.eval(card + "(1)")[-2:] == ["Fixed 34:45", "≈ 8.8K avoided"]
        assert page.eval(card + "(2)")[-2:] == ["Fixed 34:45", "one restart with F1"], "the findings of one report share one cold restart"
        # a finding with the points of its report says what causes it, what was seen and why it matters
        got = show(page, 2)
        assert got["sub"] == "2 bugs found before handoff · 1 fixed, 1 being fixed" and (got["n"], got["rows"], got["arrows"]) == (2, 1, 0), got
        assert page.eval(card + "(1)") == ["F2", "Adversary", "27:51", "Header-only input prints no separator row", "Cause", "The regex ends with $.", "Seen", "It returned True.",
                                            "Risk", "A bad row is stored.", "Being fixed", "≈ 8.8K avoided"]
        # four to six stand in one row, three of them whole in the window, and the arrows scroll it
        got = show(page, 5)
        assert (got["n"], got["rows"], got["whole"], got["arrows"], got["two"], got["drag"], got["fits"]) == (5, 1, 3, 2, False, True, False), got
        page.click("#statsPage .bug-nav button[aria-label='Next bugs']")
        page.wait_for("document.querySelector('#statsPage .bug-track').scrollLeft > 100", message="the row of cards, scrolled")
        # the page is drawn again as the run goes: the row stays where it was scrolled to
        page.eval(f"{STATS}.renderPage(true); 0")
        assert page.eval("document.querySelector('#statsPage .bug-track').scrollLeft") > 100
        # from seven on the cards are smaller and stand in two rows
        got = show(page, 10)
        assert (got["n"], got["rows"], got["arrows"], got["two"], got["drag"], got["fits"]) == (10, 2, 2, True, True, False), got
        assert got["sub"] == "10 bugs found before handoff · 9 fixed, 1 being fixed", got
        # and with nothing found there is no row at all
        page.eval(f"(() => {{ const s = {STATS}; s.data = {{...s.data, early: {{...s.data.early, rows: [], caught: 0, falseFiltered: 1}}}}; s.renderPage(true); }})()")
        assert page.eval("[document.querySelectorAll('#statsPage .bug-track').length, document.querySelector('#statsPage .sec-sub').textContent]") == [
            0, "The checks have found nothing so far · 1 false alarm filtered"]


def test_dollars_and_the_cheaper_models_are_the_same_on_the_card_and_the_page(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    row = "([...document.querySelectorAll('#statsPage .saver')].find((r) => /Cheaper models|Efficient Budget/.test(r.textContent)) || {}).textContent || ''"
    advanced = "[...document.querySelectorAll('#statsPage .card')].find((c) => c.querySelector('h3').textContent.startsWith('Cheaper models')).textContent"
    with serving(project, sample=sample) as url, opened(browser, url) as page:
        data = _finished(page)
        assert data["mix"]["shown"] is False and data["mix"]["unpriced"] == ["gpt-5.6"], data["mix"]
        rows = [{"label": "Coder", "model": "claude-sonnet-5-5", "n": 7, "usd": 0.3, "refUsd": 0.3},
                {"label": "Cheap triage", "model": "claude-haiku-5-5", "n": 3, "usd": 0.053, "refUsd": 0.148}]
        mix = {**data["mix"], "shown": True, "pct": 0.212, "usd": 0.353, "refUsd": 0.448, "ref": "claude-sonnet-5-5", "rows": rows, "unpriced": [], "models": 2}
        saved = {**data["saved"], "weighted": 86250, "baseline": 262650, "pct": 0.3284,
                 "sources": [{"id": "models", "label": "Cheaper models", "v": 8550, "kind": "derived"}, {"id": "triage", "label": "Cheap triage", "v": 77700, "kind": "derived"}]}
        fields = {"unit": 2e-6, "mix": mix, "saved": saved, "spent": {**data["spent"], "weighted": 176400}}
        page.eval(f"{STATS}.openCard(); 0")
        _draw(page, **fields)
        got = page.eval(CARD)
        assert (got["saved"], got["sum"], got["against"]) == ("−32.8%", "$0.172API", "against all on Sonnet 5.5"), got
        assert page.eval("[...document.querySelectorAll('#savedCard .q-chart text')].slice(-4).map((e) => e.textContent)") == ["$0.525", "without savings", "$0.353", "paid"]
        page.eval(f"{STATS}.openPage(); 0")
        page.wait_for(f"{PAGE_OPEN} && !!{STATS}.data.ledger && !{STATS}.loading", message="the stats page with its ledger")
        assert page.eval(row) == "", "this story's own model has no price"
        _draw(page, **fields)
        page.eval(f"{STATS}.renderPage(true); 0")
        assert page.eval("[...document.querySelectorAll('#statsPage .hero .lit-num, #statsPage .hero .lit-sub')].slice(0, 4).map((e) => e.textContent)") == [
            "$0.172", "−32.8% of what it would have cost", "$0.353", "at API list prices"]
        assert "with every role on Sonnet 5.5" in page.eval("document.querySelector('#statsPage .hero .lit').title")
        # the two wide charts count in dollars too, and the cheaper models are a band of the savers' one
        assert page.eval("[...document.querySelectorAll('#statsPage .gl-sub')].map((e) => e.textContent)") == [
            "with every saver switched on · $0.172 of the $0.525 this run would have cost", "of the $0.353 this run spent · the price of the 3 bugs caught before handoff"]
        assert page.eval("document.querySelector('#statsPage [data-sec=savers] svg.stack').getAttribute('aria-label')") == \
            "Saved over the run, by saver: Cheaper models $0.017, Cheap triage $0.155. $0.172 in all."
        assert page.eval(row).startswith("Cheaper models") and "$0.017" in page.eval(row), page.eval(row)
        # the Efficient Budget shows its benchmark, and says that it was not measured on this run
        _draw(page, mix={**mix, "budget": True})
        page.eval(f"{STATS}.renderPage(true); 0")
        assert "66.3% in tests" in page.eval(row) and "not on this run" in page.eval(row)
        assert page.eval("document.querySelector('#statsPage .saver a').href").endswith("#efficient-budget-less-usage-at-the-same-quality")
        _draw(page, mix=mix)
        page.click("#statsPage .sp-tabs button[data-tab='advanced']")
        text = page.eval(advanced)
        assert "Cheap triageHaiku 5.53$0.053$0.148" in text and "Total$0.353$0.448" in text and "21.2% cheaper" in text, text
        _draw(page, mix={**mix, "shown": False, "rows": [], "unpriced": ["gpt-5.6"]})
        page.eval(f"{STATS}.renderPage(true); 0")
        assert "no list price for gpt-5.6" in page.eval(advanced)


def test_the_numbers_follow_a_replay_and_the_open_card_with_them(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with _dated(browser, 12, 20), serving(project, sample=sample, until=600, speed=0.02) as url, opened(browser, url, holiday=True) as page:
        page.wait_for(READY, timeout=15, message="the first numbers")
        early = page.eval(f"{STATS}.data.now")
        assert 590 <= early <= 700, early
        page.eval(f"{STATS}.openCard(); 0")
        assert page.eval("document.querySelector('#savedCard .nv-asof').textContent").endswith(" · replay")
        # in the New Year mood the header keeps a strip for its icicles: the card begins under it, and stays in the window
        page.wait_for("document.getElementById('savedCard').getAnimations().length === 0", message="the card, come in")
        place = page.eval("(() => { const r = document.querySelector('#savedCard .nv-card').getBoundingClientRect(); return [r.top - document.getElementById('top').getBoundingClientRect().bottom, innerHeight - r.bottom, document.getElementById('savedBtn').getBoundingClientRect().bottom - r.top]; })()")
        assert -1.5 <= place[0] <= 1.5 and place[1] >= 0 and place[2] >= 0, (place, "the badge reaches down to its card")
        page.eval("fetch('/api/replay', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Bello-CSRF': '1'}, body: JSON.stringify({action: 'speed', value: 1000})}); 0")
        page.eval("fetch('/api/replay', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Bello-CSRF': '1'}, body: JSON.stringify({action: 'play'})}); 0")
        page.wait_for(f"{STATS}.data.now >= 2000 && {STATS}.data.early.fixed === 3", timeout=30, message="the numbers at the end of the replay")
        assert page.eval("document.querySelector('#savedCard .q-sum').textContent") == "80.9Ktokens", "the open card follows the run"
