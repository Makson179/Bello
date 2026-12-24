"""The winter of the tree view: the New Year mood in its season (treewinter.js), in a real headless browser."""
from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.support.browser import Browser
from tests.test_ui_page import CHROME, NEXT_FRAMES, SETTLED, _dated, _project, browser, serving  # noqa: F401 (a fixture)
from tests.test_ui_tree_page import _scroll, tree

pytestmark = pytest.mark.skipif(CHROME is None, reason="no Chrome, Chromium or Edge installed")

WINTER = "window.__belloMap.graph.stage.winter"
# What only the winter has on the page.
SNOW_THINGS = "document.querySelectorAll('.tLights, .tSnow, .tAir').length"
# The switches in the settings, once they are open, and the one of the New Year mood.
SWITCHES = "((document.querySelector('[role=switch]') || document.getElementById('railSettings').click()), [...document.querySelectorAll('[role=switch]')])"
MOOD = "(e) => /New Year/.test((e.getAttribute('aria-label') || '') + (e.closest('label, li, div') || e).textContent)"
# The sky, the ground and the wood as they are drawn: a number for each canvas in view. (Which ones there are beside the
# view, and in which order, depends on the way there.)
PICTURE = """[...document.querySelectorAll('.tSky, .tBack canvas, .tTrunk canvas, .tTip, .tStart, .tVeil, .tEarth')].filter((c) => {
    const b = c.getBoundingClientRect(); return c.width > 1 && b.right > 0 && b.left < innerWidth; }).map((c) => {
    const d = new Uint32Array(c.getContext('2d').getImageData(0, 0, c.width, c.height).data.buffer); let h = 0;
    for (let i = 0; i < d.length; i++) h = (Math.imul(h, 31) + d[i]) | 0;
    return [c.parentNode.className, c.className, c.style.left, c.width, c.height, h].join(' '); }).sort()"""


@contextlib.contextmanager
def winter(browser: Browser, url: str, **options: int) -> Iterator[Browser]:  # noqa: F811
    """The tree on a day in the season, as the page opens it by itself then."""

    with _dated(browser, 12, 20), tree(browser, url, holiday=None, **options) as page:
        assert page.eval(f"!!{WINTER}"), "it is winter"
        yield page


def test_the_season_brings_the_winter_and_one_switch_takes_it_away(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url:
        # out of the season: none of it, and no switch for it
        with tree(browser, url, holiday=None) as page:
            page.wait_for(SETTLED, message="the finished tree")
            plain = page.eval(PICTURE)
            assert page.eval(f"[!!{WINTER}, {SNOW_THINGS}, !!window.__belloMap.mascot().R.hat]") == [False, 0, False]
            assert page.eval(f"[{SWITCHES}.length > 1, {SWITCHES}.some({MOOD})]") == [True, False]
        with winter(browser, url) as page:
            page.wait_for(SETTLED, message="the finished tree")
            assert page.eval(f"[{SNOW_THINGS}, !!window.__belloMap.mascot().R.hat]") == [4, True]
            assert page.eval(PICTURE) != plain
            # the switch: the tree is as it is without winter, to the px, and stays so
            page.eval(f"{SWITCHES}.find({MOOD}).click(); 0")
            page.wait_for(f"!{WINTER} && {SETTLED}", message="the tree without winter")
            assert page.eval(f"[{SNOW_THINGS}, !!window.__belloMap.mascot().R.hat]") == [0, False]
            assert page.eval(PICTURE) == plain
        with _dated(browser, 12, 20), tree(browser, url, holiday=None) as page:
            assert not page.eval(f"!!{WINTER}"), "it is still off when the page opens again"


# Of the snow that is in view: how many px of it lie in the words, how much of the trunk has some, and how much of the wood
# over each plate.
LIES = """(() => { const g = window.__belloMap.graph, S = g.stage, { k, y0, left, view } = S.o, covers = [...S.winter.covers.values()].filter((c) => c.canvas), T = S.tree;
    const words = g.geo.captions.filter((c) => !c.name).map((c) => [c.lines.join(' '), c.x0 + 2, c.y0 + 2, c.x1 - 2, c.y1 - 2]), over = {};
    for (const c of covers) { const [x, y, w, h] = c.at, W = c.canvas.width, H = c.canvas.height, s = W / w, D = c.canvas.getContext('2d').getImageData(0, 0, W, H).data;
      for (const [name, x0, y0, x1, y1] of words) for (let Y = Math.max(0, Math.ceil((y0 - y) * s)); Y < Math.min(H, (y1 - y) * s); Y++) for (let X = Math.max(0, Math.ceil((x0 - x) * s)); X < Math.min(W, (x1 - x) * s); X++)
        if (D[4 * (Y * W + X) + 3] > 40) over[name] = (over[name] || 0) + 1; }
    const deep = (key, x) => Math.max(0, ...covers.filter((c) => c.key === key).flatMap((c) => c.piles).map((q) => { const i = Math.round(x) - q.x0; return i >= 0 && i < q.n && (!q.own || q.own[i] === 1) ? q.h[i] : 0; }));
    const share = (key, from, to) => { let n = 0, all = 0; for (let x = Math.ceil(from); x < to; x += 2) { all++; if (deep(key, x) > 0.4) n++; } return n / all; };
    const a = Math.max(120, left / k + 20), b = Math.min((left + view) / k, T.crown.x0) - 20, plates = {};
    for (const L of T.limbs) if (L.plate && L.plate.x0 * k > left + 60 && L.plate.x1 * k < left + view - 60) plates[L.plate.lines[0]] = share(L.key, L.plate.x0 - 14, L.plate.x1 + 14);
    return { over, trunk: b > a + 200 ? share(' ', a, b) : null, plates, crown: covers.filter((c) => c.key === ' crown').length }; })()"""


def test_snow_lies_on_the_wood_and_never_on_words(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, winter(browser, url) as page:
        page.wait_for(SETTLED, message="the finished tree")
        # its canvases lie under the steps and their words
        assert page.eval("!!(document.querySelector('.tSnow').compareDocumentPosition(document.getElementById('gSvg')) & Node.DOCUMENT_POSITION_FOLLOWING)")
        end = page.eval("(() => { const s = window.__belloMap.graph.scroll; return s.scrollWidth - s.clientWidth; })()")
        trunk, plates, crown = [], {}, 0
        for left in range(0, end + 900, 900):
            _scroll(page, min(left, end))
            page.wait_for(SETTLED, message="that part of the tree")
            got = page.eval(LIES)
            assert got["over"] == {}, (left, got)
            trunk += [got["trunk"]] if got["trunk"] is not None else []
            plates.update(got["plates"])
            crown = max(crown, got["crown"])
        # the trunk lies flat: snow nearly everywhere; it goes over a plate in one piece; and there is some in the crown
        assert trunk and min(trunk) > 0.7 and crown > 0, (trunk, crown)
        assert len(plates) >= 6 and min(plates.values()) > 0.95, plates


# In every second frame: how many px columns of snow there are in view, how many of them with no wood under them, and
# whether the snow of the crown made all of the crown's wood at once while it grows.
AHEAD = """(() => { const S = window.__belloMap.graph.stage, W = document.createElement('canvas'), T = document.createElement('canvas'), seen = window.__ahead = { looks: 0, columns: 0, bare: 0, grew: 0, forced: 0 }, P = Object.getPrototypeOf(S), of = P.crownOf;
    P.crownOf = function () { if (this.at.work && this.at.crownGrow) seen.forced++; return of.call(this); };
    let i = 0;
    const look = () => { const o = S.o, w = S.winter, left = Math.floor(o.left), n = Math.ceil(Math.max(o.view, o.height));
      W.width = W.height = n; const c = W.getContext('2d', { willReadFrequently: true }); S.copy(c, left, 0, n); const wood = c.getImageData(0, 0, n, n).data; seen.looks++; if (w.growing) seen.grew++;
      for (const q of w.covers.values()) { if (!q.canvas || !q.at) continue; const [x, y, cw, ch] = q.at; if (x + cw < left || x > left + o.view) continue;
        T.width = cw; T.height = ch; const t = T.getContext('2d', { willReadFrequently: true }); t.drawImage(q.canvas, 0, 0, cw, ch); const D = t.getImageData(0, 0, cw, ch).data;
        for (let X = 0; X < cw; X += 3) { const sx = x + X - left; if (sx < 74 || sx >= n - 2) continue;
          for (let Y = 1; Y <= ch; Y++) { const lit = (r) => r < ch && D[4 * (r * cw + X) + 3] > 110 && D[4 * (r * cw + X)] + D[4 * (r * cw + X) + 1] + D[4 * (r * cw + X) + 2] > 260;
            if (!lit(Y - 1) || lit(Y)) continue;
            let has = false; for (let b = -2; b <= 6 && !has; b++) for (const a of [-1, 0, 1]) { const u = y + Y + b, v = sx + a; if (u >= 0 && u < n && wood[4 * (u * n + v) + 3] > 40) has = true; }
            seen.columns++; if (!has) seen.bare++; } } } };
    const loop = () => { if (S.winter && i++ % 2 === 0) look(); requestAnimationFrame(loop); }; requestAnimationFrame(loop); return 0; })()"""


# The pieces of snow that lie otherwise than they would if they were worked out now: how many px, and where.
STALE = """(() => { const S = window.__belloMap.graph.stage, w = S.winter, out = [];
    const tops = (piles, x0, x1) => { const at = new Map(); for (const q of piles) for (let i = 0; i < q.n; i++) { const x = q.x0 + i; if (x >= x0 && x <= x1 && q.h[i] > 0.5 && !(q.own && q.own[i] !== 1)) at.set(x, Math.min(at.has(x) ? at.get(x) : Infinity, q.y[i] - q.h[i])); } return at; };
    for (const c of w.covers.values()) { if (c.key === ' crown') continue; const [x0, x1] = S.tileSpan(c.i), is = tops(c.piles, x0, x1), should = tops(w.piles(c.key, x0, x1, performance.now()), x0, x1);
      let most = Math.abs(is.size - should.size) > 3 ? 99 : 0; for (const [x, y] of should) if (is.has(x)) most = Math.max(most, Math.abs(is.get(x) - y)); if (most > 0.5) out.push([c.id, most, is.size, should.size]); }
    return out; })()"""


@pytest.mark.parametrize("speed", [50, 100])
def test_the_snow_comes_with_the_wood_and_never_before_it(browser: Browser, tmp_path: Path, speed: int) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, speed=speed) as url, winter(browser, url) as page:
        page.eval(AHEAD)
        page.wait_for("window.__belloMap.graph.story.ended", timeout=90, message="the end of the run")
        page.wait_for(SETTLED, timeout=30, message="the finished tree")
        seen = page.eval("window.__ahead")
        assert seen["grew"] > 20 and seen["columns"] > 5000, seen
        assert seen["bare"] < seen["columns"] / 500 and seen["forced"] == 0, seen
        # and all of it is there in the end
        assert page.eval(f"[...{WINTER}.covers.values()].every((c) => !c.part) && {WINTER}.todo.size === 0")
        assert page.eval(STALE) == []


def test_a_limb_that_grows_out_of_view_gets_all_of_its_snow_and_the_page_comes_to_rest(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample, speed=100) as url, winter(browser, url) as page:
        # somebody looks at the beginning of the run just when its first check comes out of the trunk
        page.wait_for(f"""new Promise((done) => {{ const g = window.__belloMap.graph, look = () => {{
            const front = {WINTER}.fronts.get('completion:1'); if (!front || !front.g) {{ requestAnimationFrame(look); return; }}
            g.setFollow(false); g.scroll.scrollLeft = 0; done(true); }}; look(); }})""", timeout=60, message="the first check")
        page.wait_for(SETTLED, timeout=20, message="a page at rest")
        assert page.eval(f"[...{WINTER}.fronts.values()].every((f) => !f.g)")


DRAWN = f"[{WINTER}.air.painted, {WINTER}.lights.painted]"


def test_with_less_motion_or_in_a_hidden_tab_the_winter_stands_still(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    frames = f"(async () => {{ for (let i = 0; i < 12; i++) await {NEXT_FRAMES}; return {DRAWN}; }})()"
    with serving(project, sample=sample) as url:
        with winter(browser, url) as page:
            page.wait_for(SETTLED, message="the finished tree")
            before = page.eval(DRAWN)
            assert all(b > a for a, b in zip(before, page.wait_for(frames), strict=True)), "the lights and the flakes move"
            page.eval("Object.defineProperty(document, 'hidden', {configurable: true, get: () => true}); document.dispatchEvent(new Event('visibilitychange')); 0")
            page.wait_for(NEXT_FRAMES)
            before = page.eval(DRAWN)
            assert page.wait_for(frames) == before, "nobody sees it: nothing is drawn"
            page.eval("delete document.hidden; document.dispatchEvent(new Event('visibilitychange')); 0")
            assert all(b > a for a, b in zip(before, page.wait_for(frames), strict=True)), "it goes on"
        page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": "reduce"}])
        try:
            with winter(browser, url) as page:
                page.wait_for(SETTLED, message="the finished tree")
                before = page.eval(DRAWN)
                assert page.wait_for(frames) == before, "less motion: nothing moves"
                # and the picture is complete: lights, flakes and snow are there
                lit = page.eval("['.tLights', '.tAir', '.tSnow canvas'].map((s) => { const c = document.querySelector(s), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let n = 0; for (let i = 3; i < d.length; i += 4) if (d[i] > 20) n++; return n; })")
                assert min(lit) > 100, lit
        finally:
            page.call("Emulation.setEmulatedMedia", features=[])


def test_in_a_low_window_the_sky_goes_up_and_down_with_the_tree(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    tops = "['.tEarth', '.tSky', '.tLights'].map((s) => Math.round(document.querySelector(s).getBoundingClientRect().top))"
    with serving(project, sample=sample) as url, winter(browser, url, height=560) as page:
        page.wait_for(SETTLED, message="the finished tree")
        start = page.eval(tops)
        page.eval("window.__belloMap.graph.scroll.scrollTop = 90; 0")
        page.wait_for(NEXT_FRAMES)
        # (the ground has its snowy edge on both, and the dark hem in the lights goes round the wood)
        assert len(set(start)) == 1 and page.eval(tops) == [top - 90 for top in start], start


def test_a_flake_fades_over_words(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, winter(browser, url) as page:
        page.wait_for(SETTLED, message="the finished tree")
        # one flake over the words of the end and the same one where there are none: how much is seen of each
        over, free = page.eval(f"""(() => {{ const w = {WINTER}, air = w.air, o = w.stage.o, words = o.words.find((c) => c.id === w.stage.tree.end.id), dx = o.ground - o.left, x = (words.x0 + words.x1) / 2 + dx, y = (words.y0 + words.y1) / 2;
            const flake = {{ ...air.flakes.find((f) => f.z === 1), r: 5, a: 1 }}, seen = (fx, fy) => {{ air.flakes = [{{ ...flake, x: fx, y: fy }}]; air.paint();
              const c = air.over, d = c.getContext('2d').getImageData(Math.round(fx - o.ground) - 6, Math.round(fy) - 6, 12, 12).data; let n = 0; for (let i = 3; i < d.length; i += 4) n += d[i]; return n; }};
            return [seen(x, y), seen(x, 30)]; }})()""")
        assert free > 2000 and over < 0.2 * free, (over, free)


# He runs to the end step of a limb and back; what he leaves on his way: prints on the trunk, places a limb has lost its
# snow from, and lumps that fall.
RUN = """(() => { const m = window.__belloMap.mascot(), g = window.__belloMap.graph, w = g.stage.winter, left = window.__left = { prints: 0, holes: 0, lumps: 0 };
    const L = g.geo.tree.limbs.filter((q) => q.node && q.form !== 'loop').pop(); m.goal = L.node.id; m.head(m.goal);
    const look = () => { for (const [key, q] of w.marks.on) { if (key === ' ') left.prints = Math.max(left.prints, q.prints.length); else left.holes = Math.max(left.holes, q.holes.length); }
      left.lumps = Math.max(left.lumps, w.air.lumps.length); window.__watch = requestAnimationFrame(look); }; look(); return 0; })()"""


def test_his_feet_leave_prints_and_a_limb_sheds_its_snow_until_it_has_snowed_again(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    # (the canvases of the snow, each as a number)
    snow = PICTURE.replace(PICTURE[PICTURE.index("'") + 1:PICTURE.index("')")], ".tSnow canvas")
    with serving(project, sample=sample) as url, winter(browser, url) as page:
        page.wait_for(SETTLED, message="the finished tree")
        _scroll(page, page.eval("(() => { const g = window.__belloMap.graph, L = g.geo.tree.limbs.filter((q) => q.node && q.form !== 'loop').pop(); return Math.max(0, Math.min(g.scroll.scrollWidth - g.scroll.clientWidth, Math.round(L.x * g.geo.k - 500))); })()"))
        page.wait_for(SETTLED, message="the last check of the run")
        before = page.eval(snow)
        page.eval(RUN)
        page.wait_for("window.__left.prints > 1 && window.__left.holes > 3 && window.__left.lumps > 3", timeout=30, message="prints on the trunk and snow that falls off the limb")
        page.wait_for("window.__belloMap.mascot().mode === 'sit'", timeout=30, message="him at his step")
        assert page.eval(snow) != before
        page.eval(f"{WINTER}.marks.step(30); 0")
        assert page.eval(f"{WINTER}.marks.on.size") == 0 and page.eval(snow) == before


def test_how_deep_snow_lies_follows_from_the_wood(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, tree(browser, url) as page:
        got = page.wait_for("""import('/static/treesnow.js').then(({ Columns, ON_WOOD, pile }) => {
            // pieces of wood 400 px long, [from, to] its height at x, each with whose it is
            const lay = (...wood) => { const C = new Columns(0, 400);
              for (const [top, thick, own] of wood) for (let x = 0; x < 400; x += 5) C.shape([x, top(x), x + 5, top(x + 5), x + 5, top(x + 5) + thick, x, top(x) + thick], [0, 0, 0, 0], own);
              return C.tops().map((run) => pile(run, ON_WOOD)).map((q) => { const h = [...q.h].slice(20, -20); return { y: Math.round(q.y[200]), most: Math.max(...h), mean: h.reduce((a, b) => a + b, 0) / h.length, some: h.filter((v) => v > 0.5).length / h.length }; }); };
            return { flat: lay([() => 100, 30, 1]), slant: lay([(x) => 100 + 1.4 * x, 30, 1]), steep: lay([(x) => 100 + 2.6 * x, 30, 1]), twig: lay([() => 100, 1.6, 1]), pair: lay([() => 80, 12, 1], [() => 100, 12, 1]), other: lay([() => 100, 30, 0]) }; })""")
        (flat,), (slant,), (steep,), (twig,) = got["flat"], got["slant"], got["steep"], got["twig"]
        assert flat["y"] == 100 and flat["some"] > 0.95 and 6 < flat["most"] <= 13, flat
        assert 0 < slant["mean"] < 0.5 * flat["mean"] and steep["most"] == 0, (flat, slant, steep)
        assert twig["some"] < 0.6 and twig["most"] < 0.6 * flat["most"], twig
        assert got["other"] == [], "that is another one's wood"
        # two strands with 8 px between them: the lower one has some, but the space is not filled
        low = next(q for q in got["pair"] if q["y"] == 100)
        assert 0 < low["most"] < 4, got["pair"]


def test_one_looks_through_the_hole_of_the_end_until_the_crown_has_come_round_it(browser: Browser, tmp_path: Path) -> None:  # noqa: F811
    # (the dark of a strand that parts round it filled a part of it before, with a straight end)
    project, sample = _project("fanout", tmp_path)
    with serving(project, sample=sample) as url, winter(browser, url) as page:
        page.wait_for(SETTLED, message="the finished tree")
        page.eval("""import('/static/treepaint.js').then(({ NIGHT, paintWood }) => {
            const S = window.__belloMap.graph.stage, wood = S.crownOf(), h = wood.holes.find((q) => Math.abs(q.x - S.tree.end.x) < 4), c = document.createElement('canvas'), out = [];
            c.width = 400; c.height = 300;
            const ctx = c.getContext('2d');
            for (let time = 0.1; time < 2.05; time += 0.05) {
                ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, 400, 300); ctx.translate(200 - h.x, 150 - h.y);
                paintWood(ctx, wood, time, 1.2, NIGHT);
                out.push([-0.8, -0.6, -0.4, 0, 0.4].map((f) => ctx.getImageData(Math.round(200 + f * h.L), 150, 1, 1).data[3]));
            }
            window.__hole = out;
        }); 0""")
        got = page.wait_for("window.__hole", message="the crown at each time of its growth")
        assert got[0] == [0, 0, 0, 0, 0] and min(got[-1]) > 240, got
        assert all(max(at) == 0 or min(at) > 240 for at in got), got
