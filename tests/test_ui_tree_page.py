"""The run as a tree (the page's own view) in a real headless browser.

The page around it, its input, its motion and the helpers used here are those of tests/test_ui_page.py, whose tests open the
view in rows (``?view=rows``). Here is what only the tree has.
"""
from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.support.browser import Browser
from tests.test_ui_page import CHROME, NEXT_FRAMES, _project, browser, opened, serving  # noqa: F401 (a fixture)

pytestmark = pytest.mark.skipif(CHROME is None, reason="no Chrome, Chromium or Edge installed")

# Whether what the light canvas shows lies on wood: the px of it that are lit, and how many of them have none within 6 px.
SPARKS = """(() => { const c = document.querySelector('.tStick .tLight'), L = c.getBoundingClientRect(), all = document.createElement('canvas');
    if (!L.width || !c.width) return [0, 0];
    all.width = Math.ceil(L.width); all.height = Math.ceil(L.height);
    const wood = all.getContext('2d'), scale = c.width / L.width, lit = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
    for (const k of document.querySelectorAll('.tBack canvas, .tTrunk canvas, .tGrow, .tTip, .tStart, .tVeil')) {
      const b = k.getBoundingClientRect(); if (k.width && b.width) wood.drawImage(k, b.left - L.left, b.top - L.top, b.width, b.height); }
    const under = wood.getImageData(0, 0, all.width, all.height).data;
    const near = (x, y) => { for (let i = -6; i <= 6; i += 2) for (let j = -6; j <= 6; j += 2) { const a = x + i, b = y + j;
      if (a >= 0 && b >= 0 && a < all.width && b < all.height && under[4 * (b * all.width + a) + 3] > 60) return true; } return false; };
    let on = 0, beside = 0;
    for (let y = 0; y < c.height; y += 2) for (let x = 0; x < c.width; x += 2)
      if (lit[4 * (y * c.width + x) + 3] > 160) { if (near(Math.round(x / scale), Math.round(y / scale))) on++; else beside++; }
    return [on, beside]; })()"""


@contextlib.contextmanager
def tree(browser: Browser, url: str, **options: int) -> Iterator[Browser]:
    """The page as it opens by itself. (``opened`` adds the view in rows to a link that names no view.)"""

    base, _, frag = url.partition("#")
    with opened(browser, base + "?view=tree" + ("#" + frag if frag else ""), **options) as page:
        assert page.eval("document.body.classList.contains('tree')"), "the run is drawn as a tree"
        yield page


def _scroll(page: Browser, left: int) -> None:
    page.eval(f"(() => {{ const g = window.__belloMap.graph; g.setFollow(false); g.scroll.scrollLeft = {left}; }})(); 0")
    page.wait_for(NEXT_FRAMES)
    assert abs(page.eval("window.__belloMap.graph.scroll.scrollLeft") - left) <= 1, "the tree is wide enough to go there"


def test_the_light_runs_on_the_wood_wherever_the_tree_is_scrolled_to(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, speed=10) as url, tree(browser, url, width=1000) as page:
        page.wait_for("window.__belloMap.graph.geo.svgW > 1500 + window.__belloMap.graph.scroll.clientWidth", timeout=60, message="a tree wider than the window")
        for left in (0, 200, 1500):
            _scroll(page, left)
            # the light's canvas begins where the ground ends, at every place
            edge, light = page.eval("[document.querySelector('.gHeads').getBoundingClientRect().right, document.querySelector('.tStick .tLight').getBoundingClientRect().left]")
            assert abs(light - edge) <= 1, (left, light, edge)
            # (a spark sets out now and then: wait for one, then follow it)
            page.wait_for(f"(() => {{ const [on, beside] = {SPARKS}; return on + beside > 0; }})()", message=f"light on its way at {left}")
            looks = []
            for _ in range(12):
                looks.append(page.eval(SPARKS))
                page.wait_for(NEXT_FRAMES)
            assert sum(on for on, _ in looks) > 0 and all(beside == 0 for _, beside in looks), (left, looks)
