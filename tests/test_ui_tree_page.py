"""The run as a tree (the page's own view) in a real headless browser.

The page around it, its input, its motion and the helpers used here are those of tests/test_ui_page.py, whose tests open the
view in rows (``?view=rows``). Here is what only the tree has.
"""
from __future__ import annotations

import contextlib
import math
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.support.browser import Browser
from tests.test_ui_page import CHROME, GEO, NEXT_FRAMES, SETTLED, _js, _project, browser, opened, serving  # noqa: F401 (a fixture)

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
        keys = page.eval("window.__belloMap.graph.geo.tree.limbs.filter((L) => { const v = window.__belloMap.graph; return L.key.startsWith('helper') && L.line[Math.round((L.line.length - 1) * 0.42)][0] * v.geo.k < v.scroll.clientWidth - 320; }).map((L) => L.key)")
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


# What of the names of the subagents' branches is seen: the ones over a branch (they stand in for a plate out of view).
NAMES_SEEN = """[...window.__belloMap.graph.capRecs.values()].filter((r) => r.c.name && !r.g.classList.contains('tOut')).map((r) => r.c.limb).sort()"""


def test_each_subagents_branch_carries_its_name_in_the_wood(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, tree(browser, url) as page:
        page.wait_for(SETTLED, message="the finished tree")
        geo = page.eval(GEO)
        plates, loops, k = geo["plates"], {loop["id"]: loop for loop in geo["loops"]}, geo["k"]
        assert sorted(p["lines"][0] for p in plates) == sorted(f"Subagent {n + 1}" for n in range(len(loops))) and len(plates) >= 10, plates
        for p in plates:
            # on its own branch, where that has left the trunk and before it goes back
            loop = loops[p["agent"]]
            assert loop["from"] * k < p["x0"] < p["x1"] < loop["to"] * k, (p, loop)
            # no step and no other plate stands in it
            for n in geo["nodes"]:
                gap = math.hypot(max(p["x0"] - n["x"], 0, n["x"] - p["x1"]), max(p["y0"] - n["y"], 0, n["y"] - p["y1"]))
                assert gap > n["r"], (p, n)
            assert not any(q is not p and q["x0"] < p["x1"] and p["x0"] < q["x1"] and q["y0"] < p["y1"] and p["y0"] < q["y1"] for q in plates), p
        # while a plate is seen its branch has no second name; once it has gone past the edge of the ground, it has one
        _scroll(page, 0)
        first = [p["limb"] for p in plates if p["x1"] < 900]
        assert first and not set(first) & set(page.eval(NAMES_SEEN)), first
        _scroll(page, int(max(p["x1"] for p in plates if p["limb"] in first)) + 40)
        assert set(first) & set(page.eval(NAMES_SEEN)), first


def test_a_name_that_comes_later_moves_no_step(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, tree(browser, url) as page:
        page.wait_for(SETTLED, message="the finished tree")
        before = page.eval(GEO)
        agent = before["plates"][0]["agent"]
        page.eval(f"window.__belloMap.model.apply([['narr', {{agents: {{[{_js(agent)}]: {{n: 'Slug and title functions'}}}}}}]]); 0")
        page.wait_for(f"{GEO}.plates.some((p) => p.lines.length === 2)", message="what it works on, under its name")
        after = page.eval(GEO)
        plate = next(p for p in after["plates"] if p["agent"] == agent)
        assert plate["lines"][0] == before["plates"][0]["lines"][0] and plate["lines"][1].startswith("Slug and title"), plate
        assert [(n["id"], n["x"], n["y"]) for n in after["nodes"]] == [(n["id"], n["x"], n["y"]) for n in before["nodes"]]


# The px of the trunk's own pictures that are of another colour than its blue.
NOT_BLUE = """[...document.querySelectorAll('.tTrunk canvas')].reduce((n, c) => { const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
    for (let i = 0; i < d.length; i += 4) if (d[i + 3] > 60 && d[i] > d[i + 2] + 24) n++; return n; }, 0)"""


def test_the_findings_checker_goes_on_from_the_adversarys_last_step(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, tree(browser, url) as page:
        page.wait_for(SETTLED, message="the finished tree")
        limbs = {limb["role"]: limb for limb in page.eval(GEO)["limbs"]}
        red, yellow = limbs["adversary"], limbs["checker"]
        # its limb begins at that step and goes on nearly level: one way through both checks
        assert yellow["x"] == red["end"][0] and yellow["end"][0] > red["end"][0] + 100 and abs(yellow["end"][1] - red["end"][1]) < 16, (red, yellow)
        # nothing of theirs runs along the trunk on the way there
        for left in (0, 1500, 3000):
            _scroll(page, left)
            assert page.eval(NOT_BLUE) == 0, left


# The crown as it is drawn, seen from the end step: how far out (px of the tree) the last lit px lies in each direction from
# -80 to 80 degrees, and how many lit px lie in the words of the end.
CROWN = """(() => { const g = window.__belloMap.graph, t = g.geo.tree, c = document.querySelector('.tTip'), k = g.geo.k, s = c.width / c.at[2], d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
    const lit = (x, y) => { const X = Math.round((x * k - c.at[0]) * s), Y = Math.round((g.geo.y0 + y * k - c.at[1]) * s); return X >= 0 && Y >= 0 && X < c.width && Y < c.height && d[4 * (Y * c.width + X) + 3] > 90; };
    const far = []; for (let a = -80; a <= 80; a += 5) { let r = 420; while (r > 0 && !lit(t.end.x + r * Math.cos(a * Math.PI / 180), t.end.y + r * Math.sin(a * Math.PI / 180))) r -= 1; far.push(r); }
    const w = t.captions.find((q) => q.id === t.end.id); let inside = 0;
    for (let y = w.y0; y < w.y1; y += 1) for (let x = w.x0; x < w.x1; x += 1) if (lit(x, y)) inside++;
    return { far, inside, leaves: t.crown.limbs.reduce((n, L) => n + L.clumps.length, 0) }; })()"""


def test_the_crown_is_closed_all_round_and_leaves_the_words_of_the_end_free(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, tree(browser, url) as page:
        page.wait_for(SETTLED, message="the finished tree")
        _scroll(page, page.eval("(() => { const s = window.__belloMap.graph.scroll; return s.scrollWidth - s.clientWidth; })()"))
        crown = page.eval(CROWN)
        assert min(crown["far"]) > 200 and crown["inside"] == 0, crown


def test_before_the_first_step_there_is_nothing_of_the_tree(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as finished, tree(browser, finished):
        pass  # (the page's settings are the defaults now)
    with serving(project, sample=sample, until=0) as url:
        page, (base, _, frag) = browser, url.partition("#")
        page.eval("window.__belloStale = true; 0")
        page.goto(f"{base}?view=tree&holiday=off#{frag}")
        page.wait_for(f"!window.__belloStale && window.__belloMap && !!window.__belloMap.graph && !!{GEO}", message="the page")
        page.wait_for(SETTLED, message="the run that has only begun")
        assert page.eval(GEO)["nodes"] == []
        # no bit of the trunk beside the ground, no light at its end and no word of what comes next
        drawn = """[...document.querySelectorAll('.tTrunk canvas, .tTip, .tStart, .tBack canvas')].filter((c) => !c.hidden && c.width > 1)
            .some((c) => new Uint32Array(c.getContext('2d').getImageData(0, 0, c.width, c.height).data.buffer).some((v) => v >>> 24))"""
        assert page.eval(f"[{drawn}, document.querySelectorAll('.tGlow, .tNext').length]") == [False, 0]
        browser.pump()
        assert browser.errors == [], "the page reported errors"


def test_the_trunk_goes_out_softly_under_the_crown(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, tree(browser, url) as page:
        page.wait_for(SETTLED, message="the finished tree")
        _scroll(page, page.eval("(() => { const s = window.__belloMap.graph.scroll; return s.scrollWidth - s.clientWidth; })()"))
        # how solid the last px of the trunk's own pictures are, from its end to the left
        ends = page.eval("""(() => { const g = window.__belloMap.graph, k = g.geo.k, end = g.stage.at.bake * k, out = [];
            for (const c of document.querySelectorAll('.tTrunk canvas')) {
                const left = parseFloat(c.style.left), s = c.width / c.getBoundingClientRect().width, d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
                for (const back of [1, 40]) { const x = Math.round((end - back * k - left) * s); if (x < 0 || x >= c.width) continue; let most = 0; for (let y = 0; y < c.height; y++) most = Math.max(most, d[4 * (y * c.width + x) + 3]); out.push([back, most]); }
            }
            return out; })()""")
        assert dict(ends)[1] < 60 and dict(ends)[40] == 255, ends


def test_in_a_low_window_the_ground_has_one_edge(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, tree(browser, url, height=520) as page:
        page.wait_for(SETTLED, message="the finished tree")
        page.eval("window.__belloMap.graph.scroll.scrollTop = 1e6; 0")
        page.eval(NEXT_FRAMES)
        top, sky, ground = page.eval("[window.__belloMap.graph.scroll.scrollTop, document.querySelector('.tSky').getBoundingClientRect().top, document.querySelector('.tEarth').getBoundingClientRect().top]")
        assert top > 20 and abs(sky - ground) < 1, (top, sky, ground)


def test_words_are_measured_anew_when_the_fonts_have_come(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    wide = f"{GEO}.captions.map((c) => Math.round(c.x1 - c.x0))"
    with serving(project, sample=sample) as url, tree(browser, url) as page:
        page.wait_for(SETTLED, message="the finished tree")
        right = page.eval(wide)
        # as if the first drawing had been measured with another, narrower font
        page.eval("(() => { const g = window.__belloMap.graph; for (const [k, w] of g.measureCache) g.measureCache.set(k, w * 0.6); g.key = g.viewKey = ''; g.schedule(true); })(); 0")
        page.wait_for(f"JSON.stringify({wide}) !== JSON.stringify({_js(right)})", message="words of another width")
        page.eval("document.fonts.dispatchEvent(new Event('loadingdone')); 0")
        page.wait_equal(wide, right, message="the words as wide as they are")


def test_no_hole_of_a_step_shows_beyond_the_end_of_the_trunks_pictures(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    # (the trunk's last piece grows over that place later: against the winter's sky a hole that is there before it is a dark spot)
    project, sample = _project("fanout", tmp_path)
    beyond = """(() => { const g = window.__belloMap.graph, k = g.geo.k, end = g.stage.at.bake * k; let most = 0;
        for (const c of document.querySelectorAll('.tTrunk canvas')) {
            const s = c.width / c.getBoundingClientRect().width, from = Math.max(0, Math.ceil((end + 2 - parseFloat(c.style.left)) * s)); if (from >= c.width) continue;
            const d = c.getContext('2d').getImageData(from, 0, c.width - from, c.height).data; for (let i = 3; i < d.length; i += 4) most = Math.max(most, d[i]);
        }
        return [most, g.geo.tree.knots.filter((q) => q.x > g.stage.at.bake).length]; })()"""
    seen = 0
    for until in (300, 400, 1100):
        with serving(project, sample=sample, until=until) as url, tree(browser, url) as page:
            page.wait_for(SETTLED, message="the run as far as it is")
            most, near = page.eval(beyond)
            assert most == 0, (until, near)
            seen += near
    assert seen, "a step stands beyond the pictures in one of the moments"


def test_where_the_page_is_zoomed_the_pieces_of_the_trunk_overlap(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    # (at 110 % a piece does not end on a whole px of the screen: what is behind would show between two as a thin line)
    project, sample = _project("fanout", tmp_path)
    joints = """(() => { const all = [...document.querySelectorAll('.tTrunk canvas')].sort((a, b) => parseFloat(a.style.left) - parseFloat(b.style.left)), S = window.__belloMap.graph.stage, out = [];
        for (let i = 1; i < all.length; i++) {
            const a = all[i - 1], left = parseFloat(all[i].style.left), end = parseFloat(a.style.left) + parseFloat(a.style.width); if (left > S.at.bake * S.o.k) break;
            const row = Math.round((S.o.y0 - S.trunkTiles.top) * a.height / parseFloat(a.style.height));
            out.push([Math.round((end - left) * 100) / 100, a.getContext('2d').getImageData(a.width - 1, row, 1, 1).data[3]]);
        }
        return out; })()"""
    with serving(project, sample=sample) as url, tree(browser, url) as page:
        page.wait_for(SETTLED, message="the finished tree")
        whole = page.eval(joints)
        assert whole and all(more == 0 for more, _ in whole), whole
        page.call("Emulation.setDeviceMetricsOverride", width=1309, height=818, deviceScaleFactor=1.1, mobile=False)
        page.wait_for("window.__belloMap.graph.stage.o.dpr > 1.05 && " + SETTLED, message="the tree at another zoom")
        zoomed = page.eval(joints)
        assert zoomed and all(more == 1 and wood > 250 for more, wood in zoomed), zoomed


def test_the_trunks_last_piece_goes_on_from_its_pictures_without_a_line(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    # (its wood begins before its canvas does, which cuts it on a whole px: an end of its own would lie over the strands there)
    project, sample = _project("fanout", tmp_path)
    first = """(() => { const c = document.querySelector('.tTip'), S = window.__belloMap.graph.stage; if (c.hidden) return null;
        const row = Math.round((S.o.y0 - parseFloat(c.style.top)) * c.height / parseFloat(c.style.height)), d = c.getContext('2d').getImageData(0, row - 6, 1, 12).data;
        return [parseFloat(c.style.left) < S.at.bake * S.o.k, Math.min(...Array.from({length: 12}, (_, i) => d[4 * i + 3]))]; })()"""
    with serving(project, sample=sample, until=100) as url, tree(browser, url) as page:
        page.wait_for(SETTLED, message="the run as far as it is")
        assert page.eval(first) == [True, 255]
