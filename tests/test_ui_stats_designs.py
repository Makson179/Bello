"""The design proposals for the savings screens (``stats.js`` ``makeStats``): ``?stats=a``, ``?stats=b`` and
``?stats=c`` each draw the header badge, its card and the stats page from the same /api/stats answer. Without the
parameter, or with any other value, the page is the one ``test_ui_stats_page.py`` checks, unchanged.

Made-up data only: the activity story of ``tests/support``.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.support.browser import Browser
from tests.test_ui_page import _project, browser, opened, serving  # noqa: F401 - browser is a fixture
from tests.test_ui_stats_page import CARD_OPEN, PAGE_OPEN, READY, STATS, _finished

DESIGNS = ["a", "b", "c"]  # the concepts this tree has
WRAP = "document.getElementById('savedWrap')"
WIDTH = f"{WRAP}.getBoundingClientRect().width"
# the page's own number formats (charts.js), so the checks read the numbers as the page writes them
FMT = "import('/static/charts.js').then((m) => ({fn}))"


def _with(url: str, query: str) -> str:
    base, _, frag = url.partition("#")
    return base + ("&" if "?" in base else "?") + query + ("#" + frag if frag else "")


def _text(page: Browser, selector: str) -> str:
    return page.eval(f"(document.querySelector({json.dumps(selector)}) || {{}}).textContent || ''")


def test_without_the_parameter_or_with_an_unknown_one_the_page_is_unchanged(browser: Browser, tmp_path: Path) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url:
        for query in ("", "stats=zz"):
            with opened(browser, _with(url, query) if query else url) as page:
                _finished(page)
                got = page.eval(f"""(() => ({{cls: {WRAP}.className, word: (document.querySelector('#savedBtn .nb-word') || {{}}).textContent,
                    width: {WIDTH}, designs: document.querySelectorAll('.sx').length}}))()""")
                assert got["cls"] == "savedWrap" and got["word"] == "Saved" and got["designs"] == 0, (query, got)
                page.eval(f"{STATS}.openCard(); 0")
                assert page.eval("document.querySelectorAll('#savedCard .q-grid .q-t').length") == 4, query


@pytest.mark.parametrize("design", DESIGNS)
def test_each_concept_opens_and_shows_the_ledgers_numbers(browser: Browser, tmp_path: Path, design: str) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample) as url:
        with opened(browser, url) as page:
            _finished(page)
            plain_width = page.eval(WIDTH)
        with opened(browser, _with(url, "stats=" + design)) as page:
            _finished(page)
            fmt = page.eval(FMT.format(fn=f"""(() => {{ const d = {STATS}.data; return {{saved: m.fmtTok(d.saved.weighted),
                spent: m.fmtTok(d.spent.weighted), baseline: m.fmtTok(d.saved.baseline)}}; }})()"""))
            # the badge: the concept's own, as wide as the plain one (the header never moves), with what was saved
            assert design in page.eval(f"{WRAP}.className").split("sx-")[-1], "the concept marks its badge"
            assert abs(page.eval(WIDTH) - plain_width) < 0.5, (page.eval(WIDTH), plain_width)
            assert fmt["saved"] in _text(page, "#savedBtn"), (fmt, _text(page, "#savedBtn"))
            # the card: what was saved, and every number says what kind of number it is
            page.eval(f"{STATS}.openCard(); 0")
            page.wait_for(CARD_OPEN, message="the card")
            card = _text(page, "#savedCard")
            assert fmt["saved"] in card, card
            assert page.eval("document.querySelectorAll('#savedCard [data-ev]').length") > 0, "evidence marks on the card"
            # the page: what was saved, spent and would have been spent, with measured, derived and estimated numbers
            page.eval(f"{STATS}.closeCard(); 0")
            page.click("#savedBtn")
            page.wait_for(f"{PAGE_OPEN} && !!{STATS}.data.ledger", message="the stats page")
            # (the request ledger comes with the page's own request, not with the badge's)
            ledger = page.eval(FMT.format(fn=f"{STATS}.data.ledger.map((r) => m.fmtTok(r.weighted))"))
            assert design in page.eval("document.getElementById('statsPage').className").split("sx-")[-1]
            overview = _text(page, "#statsPage")
            for key in ("saved", "spent", "baseline"):
                assert fmt[key] in overview, (key, fmt[key])
            kinds = page.eval("[...new Set([...document.querySelectorAll('#statsPage [data-ev]')].map((e) => e.dataset.ev))].sort()")
            assert kinds == ["d", "e", "m"], kinds
            # Advanced: the four tabs, and the request ledger with one row per request
            page.click("#statsPage [data-tab='advanced']")
            for key in ("mech", "rework", "ledger", "method"):
                page.click(f"#statsPage [data-adv='{key}']")
                page.wait_for(f"!!document.querySelector('#statsPage [data-adv=\"{key}\"][aria-selected=\"true\"], #statsPage [data-adv=\"{key}\"].on')",
                              message=f"the {key} tab")
                if key == "ledger":
                    rows = page.eval("[...document.querySelectorAll('#statsPage table tr')].filter((r) => r.querySelector('td')).map((r) => r.textContent)")
                    assert len(rows) == len(ledger) > 0, (rows, ledger)
                    assert all(value in row for value, row in zip(ledger, rows)), (ledger, rows)
            page.key("Escape")
            assert page.eval(PAGE_OPEN) is False and page.eval("document.activeElement.id") == "savedBtn"


@pytest.mark.parametrize("design", DESIGNS)
def test_each_concept_reads_clearly_before_anything_is_saved(browser: Browser, tmp_path: Path, design: str) -> None:
    project, sample = _project("activity-story", tmp_path)
    with serving(project, sample=sample, until=40, speed=0) as url, opened(browser, _with(url, "stats=" + design)) as page:
        page.wait_for(READY, timeout=15, message="the first numbers")
        page.eval(f"{STATS}.openCard(); 0")
        page.wait_for(CARD_OPEN, message="the card")
        shown = [_text(page, "#savedBtn"), _text(page, "#savedCard")]
        page.eval(f"{STATS}.closeCard(); 0")
        page.click("#savedBtn")
        page.wait_for(PAGE_OPEN, message="the stats page")
        shown.append(_text(page, "#statsPage"))
        page.click("#statsPage [data-tab='advanced']")
        for key in ("mech", "rework", "ledger", "method"):
            page.click(f"#statsPage [data-adv='{key}']")
            shown.append(_text(page, "#statsPage"))
        for text in shown:
            assert text.strip() and not any(bad in text for bad in ("NaN", "undefined", "Infinity", "−0", "-0%", "null")), text
