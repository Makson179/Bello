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
from tests.test_ui_page import CHROME, NEXT_FRAMES, SETTLED, _js, _project, browser, opened, serving  # noqa: F401 (a fixture)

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


# A point on the wood of a limb, in the window.
ON_LIMB = """((key) => { const g = window.__belloMap.graph, L = g.geo.tree.limbs.find((q) => q.key === key), box = g.svg.getBoundingClientRect(),
    p = L.line[Math.round((L.line.length - 1) * 0.42)]; return [box.left + p[0] * g.geo.k, box.top + g.geo.y0 + p[1] * g.geo.k]; })"""
# The limb that is lit, and the limbs whose steps and words are drawn back.
LIT = """(() => { const g = window.__belloMap.graph, t = g.geo.tree, back = new Set();
    for (const el of document.querySelectorAll('#gSvg .tFaint[data-step]')) { const n = t.byId.get(el.dataset.step); if (n && n.limb) back.add(t.limbOf.get(n.limb).key); }
    return {key: g.limbLit || '', alone: document.querySelector('.tAlone').classList.contains('on'), wood: document.querySelector('.tBack').classList.contains('tFaint'), back: [...back].sort()}; })()"""


def test_the_limb_under_the_pointer_stands_out_and_the_others_step_back(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, tree(browser, url) as page:
        page.wait_for(SETTLED, message="the finished tree")
        _scroll(page, 0)
        keys = page.eval("window.__belloMap.graph.geo.tree.limbs.filter((L) => { const v = window.__belloMap.graph; return L.key.startsWith('helper') && L.line[L.line.length - 1][0] * v.geo.k < v.scroll.clientWidth - 320; }).map((L) => L.key)")
        assert len(keys) >= 2, keys
        for key in keys[:2]:
            page.hover(*page.eval(f"{ON_LIMB}({_js(key)})"))
            page.wait_for(f"window.__belloMap.graph.limbLit === {_js(key)}", message=f"{key} is lit")
            lit = page.eval(LIT)
            assert lit["alone"] and lit["wood"], lit
            assert key not in lit["back"] and set(keys) - {key} <= set(lit["back"]), lit
        # over the ground, away from everything, all of it is as before
        page.hover(700, 860)
        page.wait_for("!window.__belloMap.graph.limbLit", message="no limb lit")
        assert page.eval(LIT) == {"key": "", "alone": False, "wood": False, "back": []}


# At every frame: the steps on the trunk that are seen though the trunk has not grown as far as they stand, and the words
# that are seen before their step.
WATCH = """(() => { const g = window.__belloMap.graph, seen = window.__early = { steps: {}, words: {} }, known = new Set(g.nodeRecs.keys());
    const shown = (rec, now) => 1 - (rec.e && rec.e.on ? rec.e.at(now) : 0);
    const look = (now) => { const { byId } = g.geo.tree, { at } = g.stage, front = g.stage.front('', now);
      for (const rec of g.nodeRecs.values()) { const n = byId.get(rec.id); if (known.has(rec.id) || !n || n.limb || n.x > at.to || shown(rec, now) < 0.1) continue;
        seen.steps[rec.id] = Math.max(seen.steps[rec.id] || 0, Math.round(n.x - n.r - front)); }
      for (const rec of g.capRecs.values()) if (rec.nrec && !known.has(rec.id) && Number(rec.g.style.opacity || 1) > 0.1 && shown(rec.nrec, now) === 0) seen.words[rec.id] = getComputedStyle(rec.g).opacity;
      requestAnimationFrame(look); };
    requestAnimationFrame(look); return 0; })()"""


def test_a_step_and_its_words_come_when_the_wood_has_grown_as_far(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, speed=30) as url, tree(browser, url) as page:
        page.eval(WATCH)
        page.wait_for("window.__belloMap.graph.story.ended", timeout=90, message="the end of the run")
        page.wait_for(SETTLED, timeout=30, message="the finished tree")
        early = page.eval("window.__early")
        assert len(early["steps"]) >= 5, early
        assert all(px <= 0 for px in early["steps"].values()) and not early["words"], early
