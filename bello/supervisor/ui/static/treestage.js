// The pictures of the tree view (tree.js): the wood and the leaves on canvases under the steps, the sky and the ground
// with the roots, what grows, and the light that runs along the fibres while the run goes on.
//
// What stands is painted once, in tiles that lie in the scrolled content: panning moves them and paints nothing. The
// trunk has tiles of its own over those of the limbs, so a limb comes out from behind it also while it grows. Only what
// grows, or opens for a new step, is painted at every frame, on a canvas of its own, and goes into the tiles when it
// stands. The ground, the roots and the sky stay at the left of the view and keep their size, however small the tree is
// drawn: the trunk slides out from behind the edge of the ground.

import { STEP, Rng, allOf, clamp, ease } from './treemath.js';
import { axisAt, coreAt } from './treeform.js';
import { ROOT_IN, bundleWood, crownWork, limbWood, rootWood, tipWood, trunkWood } from './treewood.js';
import { COLOR, DAY, LINE, NIGHT, TREE, WHOLE, alpha, atNight, paintWood } from './treepaint.js';
import { INSIDE, branchY, lineOver } from './treeloop.js';
import { Knots, dress, dressing } from './treeknots.js';
import { woodSpec } from './treelayout.js';
import { GROUND_INK } from './treenight.js';
import { Winter } from './treewinter.js';

export const GROUND = 262;          // px from the left of the map to the edge of the ground
const BEND = 5200;                  // the edge of the ground is an arc: at y it lies y² / BEND px to the left
const TILE = 512;                   // px a tile is wide
const AHEAD = 2;                    // tiles kept ready beside the ones in view
const BRUSH = 92;                   // the trunk's last px while the run goes on: they are painted as its brush
const BAND = [-54, 70];             // the trunk's tiles, from its middle
const LEAD = 20;                    // px of the trunk before a piece that goes on from its tiles: the canvas cuts them off, for the wood's own end would lie over the strands of the tile as a thin line
const FROM = 66;                    // px from the edge of the ground where they begin: up to there it is drawn with the roots
const AWHILE = 7;                   // ms of a frame that go into the wood of the crown before it grows
const JOIN = 24;                    // px over which the trunk goes over into the crown
const TRUNK_W = 34, LIMB_W = 13, BRANCH_W = 10;    // half the width of the wood the knots lie in
const EDGE = [[13, 0.07], [9.5, 0.12], [6.5, 0.2], [4, 0.3], [1.5, 1]];   // the lit edge of the ground: strokes of [width, strength]
const GROW = { step: 480, limb: 620, back: 700, leaves: 900, crown: 1500, root: 620, row: 320, knot: 350 };   // ms

export const bend = (y) => (y * y) / BEND;
const easeOut = (p) => 1 - (1 - clamp(p, 0, 1)) ** 3;
const easeBoth = (p) => ease(p);
const smooth = (p) => { p = clamp(p, 0, 1); return p * p * (3 - 2 * p); };   // (as the steps glide: motion.js)
// How far along its line a limb is there at a time of its growth, and the time for a place. (Its strands set out in the
// trunk, a little before the line begins: treewood.js.)
const runUp = (L) => (L.form === 'loop' || !L.lane ? 0 : Math.min(66, L.line[0][0] - L.lane.from));
const lengthOf = (L) => (L.form === 'loop' ? L.line.length - 1 : L.iEnd) * STEP;
const alongAt = (L, t) => clamp(Math.min(1, t) * (lengthOf(L) + runUp(L)) - runUp(L), 0, lengthOf(L));
const timeAlong = (L, s) => Math.min(1, (s + runUp(L)) / (lengthOf(L) + runUp(L)));
// When something that grows ({from, to, t0, dur}, along a curve) has come to a value.
function whenAt(g, curve, value) {
  if (value <= g.from) return g.t0;
  let a = 0, b = 1;
  for (let i = 0; i < 12; i++) { const m = (a + b) / 2; if (g.from + (g.to - g.from) * curve(m) < value) a = m; else b = m; }
  return g.t0 + g.dur * b;
}

function canvasOf(cls, parent, before = null) {
  const c = document.createElement('canvas');
  c.className = cls;
  c.setAttribute('aria-hidden', 'true');
  parent.insertBefore(c, before);
  return c;
}
function box(cls, parent, before = null) {
  const d = document.createElement('div');
  d.className = cls;
  d.setAttribute('aria-hidden', 'true');
  parent.insertBefore(d, before);
  return d;
}

// Where the page is zoomed (110 %, say) a tile does not end on a whole px of the screen, and between two of them what is behind
// would show as a thin line. There each goes on for a px that the next one has too.
const lap = () => (Number.isInteger(window.devicePixelRatio || 1) ? 0 : 1);

// A canvas over a box of the tree (CSS px), its context set up for the tree's own px.
function fit(canvas, x, y, w, h, o) {
  const W = Math.max(1, Math.round(w * o.dpr)), H = Math.max(1, Math.round(h * o.dpr)), ctx = canvas.getContext('2d');
  if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; } else { ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, W, H); }
  Object.assign(canvas.style, { left: x + 'px', top: y + 'px', width: w + 'px', height: h + 'px' });
  canvas.at = [x, y, w, h];
  ctx.setTransform(o.dpr * o.k, 0, 0, o.dpr * o.k, -x * o.dpr, (o.y0 - y) * o.dpr);
  return ctx;
}

// ---- a row of tiles -------------------------------------------------------------------------------------------------------
class Tiles {
  constructor(host, paint) { this.host = host; this.paint = paint; this.list = new Map(); this.stamp = ''; this.top = 0; this.height = 0; }
  // Another size or another place: nothing painted before is of use.
  set(stamp, top, height) { if (stamp === this.stamp) return; this.stamp = stamp; this.top = top; this.height = height; for (const t of this.list.values()) t.sig = null; }
  // The tile i as it has to be now.
  show(i, sig, o) {
    let t = this.list.get(i);
    if (t && t.sig === sig) return false;
    if (!t) { t = { canvas: canvasOf('tTile', this.host), sig: null }; this.list.set(i, t); }
    const ctx = fit(t.canvas, i * TILE, this.top, TILE + lap(), this.height, o);
    t.sig = sig;
    this.paint(ctx, i);
    return true;
  }
  stale(i, sig) { const t = this.list.get(i); return !t || t.sig !== sig; }
  keep(from, to) { for (const [i, t] of this.list) if (i < from || i > to) { t.canvas.remove(); this.list.delete(i); } }
}

export class Stage {
  constructor({ area, canvas, heads, svg, before }) {
    this.area = area; this.host = canvas; this.heads = heads; this.svg = svg;
    this.sky = canvasOf('tSky', area, area.firstChild);
    this.limbTiles = new Tiles(box('tBack', canvas, svg), (ctx, i) => this.paintLimbs(ctx, i));
    this.growing = canvasOf('tGrow', canvas, svg);
    this.alone = canvasOf('tAlone', canvas, svg);
    this.trunkTiles = new Tiles(box('tTrunk', canvas, svg), (ctx, i) => this.paintTrunk(ctx, i));
    this.tip = canvasOf('tTip', canvas, svg);
    this.start = canvasOf('tStart', canvas, svg);
    this.stick = box('tStick', canvas, svg);        // (stays at the edge of the ground while the tree is panned)
    this.light = canvasOf('tLight', this.stick);
    this.veil = canvasOf('tVeil', heads, heads.firstChild);
    this.earth = canvasOf('tEarth', heads, this.veil.nextSibling);
    this.rootLight = canvasOf('tLight tRootLight', heads, this.earth.nextSibling);
    for (const c of [this.veil, this.earth, this.rootLight]) c._gone = true;   // (the names' column keeps its own order without them: graph.js inOrder)
    this.o = null; this.tree = null;
    this.limbs = new Map();                        // key → { L, sig, wood, grow, len, state }
    this.roots = new Map();                        // role → { y, spread, wood, t, grow, ... }
    this.known = new Set(); this.opening = new Map();   // the steps the wood has parted for, and the ones it is just opening for
    this.at = null;                                // how far the trunk is drawn, and how it ends
    this.lone = '';                                // the limb that is lit by itself (focus)
    this.winter = null;                            // the snow and the night, while it is winter (treewinter.js)
    this.jobs = 0;
    this.sparks = []; this.lastSpark = 0; this.lit = false;
    this.layouts = 0;                              // (a spark finds its way anew in each)
    this.painted = 0;                              // tiles painted so far (tests: what stands is not painted again)
  }

  // ---- a new layout -----------------------------------------------------------------------------------------------------------
  // o: { k: the size, dpr, y0: where the trunk's middle lies, ground: the width of the ground, width, height: of the tree in
  // CSS px, left, view, top, tall: what is seen of it, words: the boxes of the words, names: the ones over the ground, winter,
  // seed: the run's own }. `moves`: what is new grows; else it is there at once.
  set(tree, o, moves, now, pace = 1) {
    const was = this.o, first = !this.tree, sized = (q) => [q.k, q.dpr, q.y0, q.height, q.winter ? 'winter' : ''].join('|'), size = sized(o);
    this.tree = tree; this.o = o; this.pace = pace;
    this.stick.style.left = o.ground + 'px';
    if (!!o.winter !== !!this.winter) { if (this.winter) this.winter.remove(); this.winter = o.winter ? new Winter(this, { canvasOf, box }) : null; if (this.at) this.at.sig = null; }
    const other = !was || size !== sized(was) || was.ground !== o.ground;
    if (other || was.area !== o.area) this.drawSky();
    const band = [Math.round(o.y0 + BAND[0] * o.k), Math.round((BAND[1] - BAND[0]) * o.k)];
    this.limbTiles.set(size, 0, o.height);
    this.trunkTiles.set(size, band[0], band[1]);
    this.setKnots(moves && !first, now);
    this.setLimbs(moves && !first, now);
    this.setTrunk(moves && !first, now);
    this.layouts += 1;
    this.setRoots(moves && !first, now, other);
    if (this.winter) this.winter.set(now, moves);
    this.look(o.left, o.view, o.top);
    this.frame(now);
  }

  // The wood opens for a step that is new.
  setKnots(moves, now) {
    const known = new Set();
    for (const list of [this.tree.knots, ...this.tree.limbs.map((L) => L.knots)]) {
      for (const k of list) {
        known.add(k.id);
        if (moves && !this.known.has(k.id) && this.inView(k.x - 40, k.x + 40)) this.opening.set(k.id, { t0: now + (k.R > 20 ? 170 : 70) * this.pace, dur: GROW.knot * this.pace });
      }
    }
    for (const id of [...this.opening.keys()]) if (!known.has(id)) this.opening.delete(id);
    this.known = known;
  }
  // It opens no sooner than a moment before its step comes.
  openFor(id, comes, now) { const q = this.opening.get(id); if (q && q.t0 > now) q.t0 = Math.max(q.t0, comes - 90 * this.pace); }
  openAt(id, now) { const q = this.opening.get(id); return q ? easeOut((now - q.t0) / q.dur) : 1; }
  // The knots of a piece of wood from x0 to x1, each as far open as it is now.
  knots(list, x0, x1, w, now = null) { return new Knots(list.filter((k) => k.x > x0 - 60 && k.x < x1 + 60).map((k) => ({ ...k, open: now == null ? 1 : this.openAt(k.id, now) })), w); }

  // What the lights on the wood lie under: the snow, or the steps.
  get lid() { return this.winter ? this.winter.host : null; }
  // Wood in the colours of the season.
  paint(ctx, wood, time, width) { paintWood(ctx, wood, time, width, this.winter ? NIGHT : DAY); }
  tileSpan(i) { const { k } = this.o; return [(i * TILE) / k, ((i + 1) * TILE + lap()) / k]; }
  tileAt(x) { return Math.floor((x * this.o.k) / TILE); }

  inView(x0, x1) { const { k, left, view } = this.o; return x1 * k > left - 200 && x0 * k < left + view + 200; }

  setLimbs(moves, now) {
    const seen = new Set();
    for (const L of this.tree.limbs) {
      seen.add(L.key);
      const loop = L.form === 'loop', q = L.q, c = L.clumps, ids = L.knots.map((k) => k.id).join(','), last = L.line[L.line.length - 1];
      const sig = loop ? [L.state, L.side, q.level, q.u0.toFixed(1), last[0].toFixed(1)].join(' ')
        : [L.state, L.form, L.side, L.x.toFixed(1), L.iEnd, L.end[0].toFixed(1), L.end[1].toFixed(1), c.map((k) => k.x.toFixed(0) + ',' + k.rx.toFixed(1)).join(';'), L.back ? L.back.u1.toFixed(1) : ''].join(' ');
      let rec = this.limbs.get(L.key);
      if (rec && rec.sig === sig) {
        rec.L = L;
        if (rec.ids !== ids) {                                               // the same limb with another step on it
          rec.ids = ids; rec.dressed = null;
          if (moves && L.knots.some((k) => this.opening.has(k.id)) && !rec.grow) rec.grow = { from: rec.full, to: rec.full, t0: now, dur: (GROW.knot + 80) * this.pace };
        }
        continue;
      }
      const full = loop ? 1 : L.back ? 3 : L.state === 'leaves' || L.state === 'bare' ? 2 : 1, len = loop ? (L.line.length - 1) * STEP : L.iEnd * STEP + 66;
      const x1 = loop ? last[0] + 16 : Math.max(L.end[0] + 60, ...c.map((k) => k.x + k.rx * 1.5 + 16), L.back ? L.back.u1 + 30 : 0), old = rec;
      rec = { L, sig, ids, len, full, x: L.x, x0: L.x - (loop ? INSIDE + 16 : 80), x1, wood: null, dressed: null, grow: null };
      this.limbs.set(L.key, rec);
      if (!moves || !this.inView(rec.x0, rec.x1)) continue;
      if (loop) {
        // it goes on, or it comes back, or it makes place for another one: from how it lay it bends to how it lies now
        const was = old && Math.abs(old.x - L.x) < 1 ? old : null, bends = !!was && (was.L.q.level !== q.level || (was.L.q.u1 == null) !== (q.u1 == null) || was.L.bare !== L.bare);
        rec.grow = { from: was ? Math.min(1, (this.timeOf(was, now) * was.len) / len) : INSIDE / len, to: 1, t0: now, dur: (bends ? GROW.back : was ? GROW.step : GROW.limb) * this.pace, even: bends, bend: bends ? { from: was.L.q, to: q } : null, fresh: !was };
        continue;
      }
      let from = 0;
      if (old) {
        if (Math.abs(old.x - L.x) > 1) continue;                            // it stands elsewhere now: it is there at once
        from = Math.min(1, this.timeOf(old, now)) * (old.len / len);
        if (full === old.full && from > 0.999) continue;
        if (old.full >= 2 && full >= 2) from = Math.max(1, this.timeOf(old, now));
      }
      const leaves = from >= 0.98 && full >= 2;
      rec.grow = { from, to: full, t0: now, dur: (from >= 1.98 ? GROW.back : leaves ? GROW.leaves : full >= 2 ? GROW.limb + GROW.leaves : GROW.limb) * this.pace, fresh: !old && !L.before };
    }
    for (const key of [...this.limbs.keys()]) if (!seen.has(key)) this.limbs.delete(key);
    // from the back to the front: the outer branches, the inner ones, the limbs (one that goes on from another comes out from
    // behind its last step)
    const depth = (rec) => (rec.L.form === 'loop' ? -rec.L.q.level : rec.L.before ? 1 : 2);
    this.order = [...this.limbs.values()].sort((a, b) => depth(a) - depth(b));
  }

  timeOf(rec, now) {
    const g = rec.grow;
    if (!g) return rec.full;
    const p = (now - g.t0) / g.dur;
    return p >= 1 ? g.to : g.from + (g.to - g.from) * (g.even ? smooth(p) : easeOut(p));
  }

  // The wood of a limb, parted around its steps; while it opens for a new one or bends to another place, as far as that is.
  woodOf(rec, now = null) {
    if (now == null || !(rec.grow && rec.grow.bend) && !rec.L.knots.some((k) => this.opening.has(k.id))) return this.woodAt(rec, null);
    if (rec.when !== now) { rec.when = now; rec.then = this.woodAt(rec, now); }
    return rec.then;
  }
  woodAt(rec, now) {
    const L = rec.L, K = L.knots, w = L.form === 'loop' ? BRANCH_W : LIMB_W, spec = () => woodSpec(L), make = (s) => (s.loop ? bundleWood(s) : limbWood(s));
    if (now != null && rec.grow && rec.grow.bend) {
      const { from, to } = rec.grow.bend, e = smooth((now - rec.grow.t0) / rec.grow.dur), y = (u) => { const a = branchY(from, u); return a + (branchY(to, u) - a) * e; };
      const knots = K.map((k) => { const d = y(k.x + 1) - y(k.x - 1), T = Math.hypot(2, d); return { ...k, y: y(k.x), tx: 2 / T, ty: d / T }; }), at = L.line;
      return dress(make({ ...spec(), line: lineOver(y, at[0][0], at[at.length - 1][0]) }), this.knots(knots, -Infinity, Infinity, w, now));
    }
    if (!rec.wood) rec.wood = make(spec());
    if (now != null && K.some((k) => this.opening.has(k.id))) return dress(rec.wood, this.knots(K, -Infinity, Infinity, w, now));
    if (!rec.dressed) rec.dressed = dress(rec.wood, this.knots(K, -Infinity, Infinity, w));
    return rec.dressed;
  }

  // How far the trunk goes: to its brush while the run goes on, to the crown or to where it broke off when it is over.
  setTrunk(moves, now) {
    const T = this.tree, kind = T.crown ? 'crown' : T.fray ? 'fray' : 'tip', to = T.crown ? T.crown.x - 56 : T.fray ? T.fray.end : T.tip, was = this.at;
    const key = kind + '|' + to.toFixed(1) + '|' + (T.crown ? T.crown.x.toFixed(1) : '') + '|' + (T.stopped ? 1 : 0);
    if (was && was.key === key) return;
    const at = { key, kind, to, tip: to, bake: 0, grow: null, crown: null, crownGrow: null, work: T.crown ? this.crownWork(T) : null };
    if (moves && was && to > was.tip - 8 && this.inView(was.tip - 100, to + 40)) {
      const from = this.tipAt(was, now);
      at.grow = { from, to, t0: now, dur: GROW.step * this.pace * (kind === 'crown' ? 0.7 : 1) };
      if (T.crown) at.crownGrow = { t0: now + at.grow.dur * 0.72, dur: GROW.crown * this.pace };
      at.bake = Math.max(FROM, Math.min(from, was.bake + BRUSH) - BRUSH);
    }
    this.at = at;
    this.settleTrunk();
    // (a new limb sets out when the trunk has grown as far as it leaves it)
    if (at.grow) for (const { L, grow } of this.limbs.values()) if (grow && grow.fresh && grow.t0 === now) grow.t0 = whenAt(at.grow, easeBoth, Math.min(at.to, L.x));
  }

  // The wood of the crown, made in small pieces while the trunk still grows towards it (frameTrunk).
  *crownWork(T) {
    const wood = yield* dressing(yield* crownWork(T.crown), this.knots(T.knots, T.crown.x0, Infinity, TRUNK_W));
    if (this.winter) yield* this.winter.crownWork(wood);
    return wood;
  }

  tipAt(at, now) { const g = at.grow; if (!g) return at.tip; const p = (now - g.t0) / g.dur; return p >= 1 ? g.to : g.from + (g.to - g.from) * easeBoth(p); }

  // Where the trunk's tiles end and its last part begins, when nothing of it grows.
  settleTrunk() {
    const at = this.at, T = this.tree;
    if (at.grow || at.crownGrow) return;
    at.bake = Math.max(FROM, at.kind === 'crown' ? T.crown.x0 + JOIN + 2 : at.kind === 'fray' ? T.end ? T.end.x + 6 : at.to - 150 : at.to - BRUSH);
  }

  // ---- the tiles ----------------------------------------------------------------------------------------------------------------
  limbSig(i) {
    const [x0, x1] = this.tileSpan(i);
    let sig = '';
    for (const rec of this.order) if (rec.x1 > x0 && rec.x0 < x1 && !rec.grow) sig += rec.L.key + rec.sig + rec.ids + '/';
    return sig;
  }
  trunkSig(i, end = this.at.bake) {
    const [x0, x1] = this.tileSpan(i);
    if (end <= x0) return 'none';
    return (end < x1 + 60 ? end.toFixed(1) : '') + '|' + this.tree.joints.filter((x) => x > x0 - 20 && x < x1 + 20).join(';') + '|' + this.tree.knots.filter((q) => q.x > x0 - 60 && q.x < Math.min(x1, end) + 60).map((q) => q.id + q.x.toFixed(1)).join(';');
  }

  paintLimbs(ctx, i) {
    const [x0, x1] = this.tileSpan(i);
    this.painted += 1;
    for (const rec of this.order) if (rec.x1 > x0 && rec.x0 < x1 && !rec.grow) this.paintLimb(ctx, rec, WHOLE);
  }
  paintLimb(ctx, rec, time, now = null) { this.paint(ctx, this.woodOf(rec, now), time); }

  paintTrunk(ctx, i) {
    const [x0, x1] = this.tileSpan(i), end = this.at.bake;
    this.painted += 1;
    if (end <= x0 + 1) return;
    const from = i === 0 ? FROM : x0;
    if (Math.min(x1, end) - from < STEP) return;
    ctx.save();
    // (no hole of a step beyond its end: what comes there is not there yet)
    if (end < x1) { ctx.beginPath(); ctx.rect(x0, -200, end - x0, 400); ctx.clip(); }
    this.paint(ctx, dress(trunkWood(from, x1, { first: i === 0, end: end < x1 + 60 ? end : null }), this.knots(this.tree.knots, from, Math.min(x1, end), TRUNK_W)));
    for (const x of this.tree.joints) if (x > x0 - 20 && x < x1 + 20) this.paintJoint(ctx, x);
    ctx.restore();
    if (this.at.kind === 'crown' && end > this.tree.crown.x0 && end < x1 + JOIN) this.soften(ctx, end - JOIN * 0.7, end);
  }
  // The end of the trunk under the crown goes out softly: a strand that the crown does not lie on would have a cut end there.
  soften(ctx, x0, x1) {
    const fade = ctx.createLinearGradient(x0, 0, x1, 0);
    fade.addColorStop(0, 'rgba(0,0,0,0)'); fade.addColorStop(1, '#000');
    ctx.save();
    ctx.globalCompositeOperation = 'destination-out'; ctx.fillStyle = fade;
    ctx.fillRect(x0, -200, x1 - x0 + 80, 400);
    ctx.restore();
  }

  // One limb or branch stands out, the others step back; '' ends it.
  focus(key) {
    const rec = key ? this.limbs.get(key) : null, o = this.o, { alone } = this;
    for (const el of [this.limbTiles.host, this.growing]) el.classList.toggle('tFaint', !!rec);
    alone.classList.toggle('on', !!rec);
    if (this.winter) this.winter.focus(rec ? key : '');
    if (!rec) { this.lone = ''; return; }
    const x0 = Math.max(rec.x0 * o.k, o.left - 300), x1 = Math.min(rec.x1 * o.k, o.left + o.view + 300), sig = [key, rec.sig, rec.ids, !!rec.grow, o.k, o.y0].join('|');
    if (x1 <= x0 || (sig === this.lone && alone.at[0] <= Math.max(rec.x0 * o.k, o.left) + 1 && alone.at[0] + alone.at[2] >= Math.min(rec.x1 * o.k, o.left + o.view) - 1)) return;
    this.lone = sig;
    const ys = rec.L.line.map((p) => p[1]).concat(rec.L.clumps.flatMap((c) => [c.y - c.ry * 1.6, c.y + c.ry * 1.6])), top = Math.max(0, Math.floor(o.y0 + (Math.min(...ys) - 40) * o.k)), low = Math.min(o.height, Math.ceil(o.y0 + (Math.max(...ys) + 40) * o.k));
    const ctx = fit(alone, Math.floor(x0), top, Math.ceil(x1 - x0), low - top, o), now = performance.now();
    this.paintLimb(ctx, rec, this.timeOf(rec, now) >= rec.full ? WHOLE : this.timeOf(rec, now), rec.grow ? now : null);
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.globalCompositeOperation = 'lighter'; ctx.globalAlpha = 0.4;
    ctx.drawImage(alone, 0, 0);
    ctx.globalCompositeOperation = 'source-over'; ctx.globalAlpha = 1;
  }

  // Where a revision coder took over: a knot round the trunk.
  paintJoint(ctx, x) {
    const y = axisAt(x), h = coreAt(x) + 4.5;
    ctx.save();
    for (const [dx, w, a, color] of [[0, 19, 1, '#101a22'], [-9, 1.3, 0.75, TREE.coder], [-4.5, 1, 0.4, '#9adaff'], [0, 1.2, 0.85, '#b9e4ff'], [4.5, 1, 0.4, '#9adaff'], [9, 1.3, 0.75, TREE.coder]]) {
      ctx.beginPath();
      ctx.moveTo(x + dx - 3, y - h);
      ctx.quadraticCurveTo(x + dx + 6, y, x + dx - 3, y + h);
      ctx.strokeStyle = this.winter ? atNight(color) : color; ctx.lineWidth = w; ctx.globalAlpha = a; ctx.lineCap = 'round';
      ctx.stroke();
    }
    ctx.restore();
  }

  // Another part of the tree is seen: its tiles are there at once, the ones beside it a moment later.
  look(left, view, top = null) {
    const o = this.o;
    if (!o) return;
    o.left = left; o.view = view;
    if (top != null) o.top = top;
    // (in a low window the tree goes up and down too, and the sky with it: the ground has its edge on both)
    const up = o.top ? `translateY(${-Math.round(o.top)}px)` : '';
    if (this.sky.style.transform !== up) this.sky.style.transform = up;
    this.veil.style.opacity = String(clamp(left / 40, 0, 1));
    const last = Math.max(0, Math.ceil(o.width / TILE) - 1), i0 = clamp(Math.floor(left / TILE), 0, last), i1 = clamp(Math.floor((left + view) / TILE), 0, last);
    for (let i = i0; i <= i1; i++) { this.limbTiles.show(i, this.limbSig(i), o); this.trunkTiles.show(i, this.trunkSig(i), o); if (this.winter) this.winter.show(i); }
    this.range = [Math.max(0, i0 - AHEAD), Math.min(last, i1 + AHEAD)];
    this.limbTiles.keep(i0 - 2 * AHEAD, i1 + 2 * AHEAD);
    this.trunkTiles.keep(i0 - 2 * AHEAD, i1 + 2 * AHEAD);
    if (this.winter) { this.winter.keep(i0 - 2 * AHEAD, i1 + 2 * AHEAD); this.winter.look(); }
    this.ahead();
  }

  ahead() {
    if (this.jobs || !this.range) return;
    const next = () => {
      for (let i = this.range[0]; i <= this.range[1]; i++) {
        for (const [tiles, sig] of [[this.limbTiles, this.limbSig(i)], [this.trunkTiles, this.trunkSig(i)]]) if (tiles.stale(i, sig)) return () => tiles.show(i, sig, this.o);
        if (this.winter && this.winter.stale(i)) return () => this.winter.show(i);
      }
      return null;
    };
    if (!next()) return;
    this.jobs = window.setTimeout(() => { this.jobs = 0; const job = next(); if (job) { job(); this.ahead(); } }, 12);
  }

  // Nothing waits to be painted.
  ready() { return !this.jobs; }

  // ---- the sky and the ground ------------------------------------------------------------------------------------------------------
  edge(y) { return this.o.ground - bend(y); }   // the edge of the ground at y from the trunk's level, in CSS px

  drawSky() {
    const o = this.o, W = o.area, H = o.height, c = this.sky, ctx = c.getContext('2d');
    c.width = Math.round(W * o.dpr); c.height = Math.round(H * o.dpr);
    Object.assign(c.style, { width: W + 'px', height: H + 'px' });
    ctx.setTransform(o.dpr, 0, 0, o.dpr, 0, 0);
    if (this.winter) { this.winter.drawSky(ctx, W, H); return; }
    ctx.drawImage(this.dawn(W, H), 0, 0, W, H);
    this.strokeEdge(ctx, EDGE);
  }

  // The light that comes over the edge of the ground: violet far out, orange close by, and a bright rim along the edge.
  // Worked out for each px, with a little noise, so that no band shows in so dark a picture.
  dawn(W, H) {
    const o = this.o, c = document.createElement('canvas'), ctx = c.getContext('2d'), k = Math.max(1, H / 700), rng = new Rng('sky');
    c.width = Math.max(1, Math.round(W)); c.height = Math.max(1, Math.round(H));
    const img = ctx.createImageData(c.width, c.height), D = img.data, noise = new Float32Array(4096);
    for (let i = 0; i < noise.length; i++) noise[i] = rng.u() - 0.5;
    const far = Math.min(c.width, Math.ceil(o.ground + 500 * k)), rim = clamp(o.y0 / H, 0.3, 0.7);
    for (let j = 0; j < c.height; j++) {
      const y = j + 0.5 - o.y0, edge = this.edge(y), down = (j + 0.5) / H;
      // how bright the rim is at this height
      const glow = down < 0.22 ? 0.12 + (0.38 * down) / 0.22 : down < rim ? 0.5 + (0.5 * (down - 0.22)) / (rim - 0.22) : down < 0.78 ? 1 - (0.5 * (down - rim)) / (0.78 - rim) : 0.5 - (0.38 * (down - 0.78)) / 0.22;
      const warm = clamp(1 - Math.abs(down - rim) / 0.26, 0, 1);
      for (let i = 0; i < c.width; i++) {
        let r = 10, g = 10, b = 10;
        const x = i + 0.5 - o.ground;
        if (i < far) {
          const v = Math.hypot(x / 496, y / 620) / k, w = Math.hypot(x / 193, y / 420) / k, e = Math.abs(i + 0.5 - edge) / 29;
          if (v < 1) { const a = v < 0.55 ? 0.20 - (0.10 * v) / 0.55 : (0.10 * (1 - v)) / 0.45, t = Math.min(1, v / 0.55); r += (124 - 48 * t - r) * a; g += (58 - 11 * t - g) * a; b += (237 - 53 * t - b) * a; }
          if (w < 1) { const a = w < 0.35 ? 0.40 - (0.24 * w) / 0.35 : (0.16 * (1 - w)) / 0.65, t = Math.min(1, w / 0.35); r += (255 - r) * a; g += (138 - 16 * t - g) * a; b += (58 - 35 * t - b) * a; }
          if (e < 1) { const a = 0.36 * glow * (1 - e) ** 1.35; r += (255 - r) * a; g += (178 + 68 * warm - g) * a; b += (122 + 112 * warm - b) * a; }
        }
        const p = 4 * (j * c.width + i), n = noise[(i * 7 + j * 131 + ((i * j) & 63)) & 4095];
        D[p] = r + n + 0.5; D[p + 1] = g + n + 0.5; D[p + 2] = b + n + 0.5; D[p + 3] = 255;
      }
    }
    ctx.putImageData(img, 0, 0);
    return c;
  }

  // The edge of the ground, lit most where the trunk comes out: strokes of [width, strength].
  strokeEdge(ctx, strokes, x0 = 0) {
    const o = this.o, top = -o.y0 - 6, bottom = o.height - o.y0 + 6, g = ctx.createLinearGradient(0, 0, 0, o.height);
    for (const [at, color, a] of [[0, '#ffb27a', 0.12], [0.22, '#ffb27a', 0.5], [clamp(o.y0 / o.height, 0.3, 0.7), '#fff6ea', 1], [0.78, '#ffb27a', 0.5], [1, '#ffb27a', 0.12]]) g.addColorStop(at, alpha(color, a));
    ctx.save();
    ctx.beginPath();
    for (let y = top; y <= bottom; y += 8) ctx.lineTo(x0 + this.edge(y), o.y0 + y);
    ctx.strokeStyle = g;
    for (const [w, a] of strokes) { ctx.lineWidth = w; ctx.globalAlpha = a; ctx.stroke(); }
    ctx.restore();
  }

  shape(ctx, more = 0) {
    const o = this.o, top = -o.y0 - 6, bottom = o.height - o.y0 + 6;
    ctx.beginPath();
    for (let y = top; y <= bottom; y += 8) ctx.lineTo(this.edge(y) + more, o.y0 + y);
    ctx.lineTo(-10, o.height + 10); ctx.lineTo(-10, -10);
    ctx.closePath();
  }

  setRoots(moves, now, resized) {
    const seen = new Set(), first = this.firstKnots();
    let dirty = resized || first !== this.firstIds;
    if (first !== this.firstIds) { this.firstIds = first; for (const rec of this.roots.values()) if (rec.wood) rec.wood = null; }
    for (const row of this.o.rows) {
      const role = row.agent.role, sig = row.y.toFixed(1) + '|' + row.spread.toFixed(1) + '|' + this.o.ground + ':' + this.o.k.toFixed(3);
      seen.add(role);
      const rec = this.roots.get(role);
      if (rec && rec.sig === sig) continue;
      dirty = true;
      const next = { role, row, sig, wood: null, grow: null, move: null, y: row.y, spread: row.spread };
      if (moves && !rec) next.grow = { t0: now, dur: GROW.root * this.pace };
      if (moves && rec && rec.sig.split('|')[2] === sig.split('|')[2]) next.move = { y: this.rootY(rec, now), spread: rec.spread, t0: now, dur: GROW.row * this.pace };
      this.roots.set(role, next);
    }
    for (const role of [...this.roots.keys()]) if (!seen.has(role)) { this.roots.delete(role); dirty = true; }
    if (dirty) this.rootsDirty = true;
  }
  rootY(rec, now) { const m = rec.move; if (!m) return rec.y; const p = (now - m.t0) / m.dur; return p >= 1 ? rec.y : m.y + (rec.y - m.y) * easeBoth(p); }

  rootOf(rec, y) {
    if (rec.wood && rec.wood.y === y) return rec.wood;
    const role = rec.role, k = this.o.k, above = rec.row.above;
    // (the coder's roots are the trunk's own strands, another role's end under them)
    const n = { completion: 9, revision: 5, runtime: 4, adversary: 4 }[role] || 3, r = 4.3;
    const lane = role === 'coder' ? null
      : { key: 'root:' + role, side: above ? -1 : 1, off: above ? (x) => coreAt(x) * (1.02 - 0.5 * Math.min(1, x / 90)) : (x) => coreAt(x) * (0.98 - 0.4 * Math.min(1, x / 90)), n, r, gap: above ? 0.8 : 1.6, from: 0, to: 1e6 };
    const raw = rootWood([{ key: role, color: COLOR[role], y, spread: rec.spread, core: role === 'coder', lane, n, r }], this.o.ground * 0.9, bend, k);
    rec.wood = { y, parts: raw.parts, plain: dress(raw), parted: dress(raw, new Knots(this.tree.knots.filter((q) => q.x < ROOT_IN + 60).map((q) => ({ ...q, x: q.x * k, y: q.y * k, R: q.R * k, L: q.L * k, open: 1 })), TRUNK_W * k)), knots: this.firstKnots() };
    return rec.wood;
  }
  firstKnots() { return this.tree.knots.filter((q) => q.x < ROOT_IN + 60).map((q) => q.id).join(); }

  // The ground with the roots in it, and the first px of the trunk outside it, where they come together, with the first
  // steps in them (they scroll with the tree; what stands at the edge of the ground after that: drawVeil).
  drawGround(now) {
    const o = this.o, ctx = fit(this.earth, 0, 0, o.ground + 48, o.height, o), list = [...this.roots.values()].sort((a, b) => (a.role === 'coder') - (b.role === 'coder'));
    const px = (c, x, y) => c.setTransform(o.dpr, 0, 0, o.dpr, x * o.dpr, y * o.dpr), width = LINE * clamp(o.k, 0.75, 1.2);
    px(ctx, 0, 0);
    const g = ctx.createLinearGradient(o.ground, 0, 0, 0);
    (this.winter ? GROUND_INK : ['#120f0e', '#0c0b0c', '#0a0a0a']).forEach((c, i) => g.addColorStop(i / 2, c));
    this.shape(ctx);
    ctx.fillStyle = g;
    ctx.fill();
    const rng = new Rng('specks'), n = Math.round((o.ground * o.height) / 860);
    ctx.fillStyle = 'rgba(255,255,255,.10)';
    for (let i = 0; i < n; i++) { const y = rng.range(6, o.height - 6), x = rng.range(6, this.edge(y - o.y0) - 8); ctx.beginPath(); ctx.arc(x, y, 0.8, 0, 6.3); ctx.fill(); }
    ctx.save();
    this.shape(ctx, 1);
    ctx.clip();
    if (this.winter) this.winter.edge(ctx); else this.strokeEdge(ctx, EDGE);
    px(ctx, o.ground, o.y0);
    const woods = list.map((rec) => [this.rootOf(rec, this.rootY(rec, now)), rec.grow ? easeOut((now - rec.grow.t0) / rec.grow.dur) : WHOLE]);
    for (const [wood, t] of woods) this.paint(ctx, wood.plain, t, width);
    ctx.restore();
    // outside the ground, under the steps
    const w = ROOT_IN * o.k + 12, h = 210 * Math.max(o.k, 0.6), c = fit(this.start, -12, o.y0 - h / 2, w, h, o);
    px(c, 12, h / 2);
    for (const [wood, t] of woods) this.paint(c, wood.parted, t, LINE * o.k);
    px(c, 0, 0);
    c.globalCompositeOperation = 'destination-out';
    const fade = c.createLinearGradient(0, 0, w, 0);
    fade.addColorStop(0.86, 'rgba(0,0,0,0)'); fade.addColorStop(0.985, 'rgba(0,0,0,1)');
    c.fillStyle = fade;
    c.fillRect(0, 0, w + 2, h + 2);
    c.globalCompositeOperation = 'source-over';
    this.drawVeil(woods, width);
    this.rootsDirty = false;
  }

  // What of the tree has gone past the edge of the ground fades out before it: the sky once more over the first px beside
  // the edge, with the trunk that comes out there. (Not while the tree stands at its beginning: look.)
  drawVeil(woods, width) {
    const o = this.o, x0 = o.ground - 26, w = 74, v = fit(this.veil, x0, 0, w, o.height, o);
    v.setTransform(o.dpr, 0, 0, o.dpr, -x0 * o.dpr, 0);
    v.fillStyle = TREE.bg;
    v.fillRect(x0, 0, w, o.height);
    v.drawImage(this.sky, 0, 0, o.area, o.height);
    v.setTransform(o.dpr, 0, 0, o.dpr, (o.ground - x0) * o.dpr, o.y0 * o.dpr);
    for (const [wood, t] of woods) this.paint(v, wood.plain, t, width);
    if (this.winter) this.winter.veil(v, woods, w - 26);
    v.setTransform(o.dpr, 0, 0, o.dpr, 0, 0);
    v.globalCompositeOperation = 'destination-in';
    const fade = v.createLinearGradient(26, 0, w, 0);
    fade.addColorStop(0, 'rgba(0,0,0,1)'); fade.addColorStop(1, 'rgba(0,0,0,0)');
    v.fillStyle = fade;
    v.fillRect(0, 0, w, o.height);
    v.globalCompositeOperation = 'source-over';
  }

  // ---- what grows -----------------------------------------------------------------------------------------------------------------------
  // One frame of all that grows: true while something does.
  frame(now) {
    if (!this.o) return false;
    let on = false;
    // the roots
    for (const rec of this.roots.values()) {
      if (rec.grow) { this.rootsDirty = true; if (now - rec.grow.t0 >= rec.grow.dur) rec.grow = null; else on = true; }
      if (rec.move) { this.rootsDirty = true; if (now - rec.move.t0 >= rec.move.dur) rec.move = null; else on = true; }
    }
    if (this.rootsDirty) this.drawGround(now);
    // the limbs: painted into the tiles when they stand
    const list = [];
    let done = false;
    for (const rec of this.order || []) {
      if (!rec.grow) continue;
      if (now - rec.grow.t0 >= rec.grow.dur) { rec.grow = null; done = true; } else list.push(rec);
    }
    if (done) this.look(this.o.left, this.o.view);
    if (list.length) {
      on = true;
      const o = this.o, x0 = Math.max(Math.min(...list.map((r) => r.x0)) * o.k, o.left - 300), x1 = Math.min(Math.max(...list.map((r) => r.x1)) * o.k, o.left + o.view + 300);
      if (x1 > x0) {
        const ctx = fit(this.growing, Math.floor(x0), 0, Math.ceil(x1 - x0), o.height, o);
        for (const rec of list) this.paintLimb(ctx, rec, this.timeOf(rec, now), now);
        this.growing.hidden = false;
      }
    } else if (!this.growing.hidden) { this.growing.hidden = true; this.growing.width = this.growing.height = 1; }
    if (this.frameTrunk(now)) on = true;
    if (this.winter && this.winter.frame(now)) on = true;
    return on;
  }
  // The wood of the crown, and how far it is by now: it grows out of the brush that is there.
  crownOf() { const { at } = this; if (at.work) { at.crown = allOf(at.work); at.work = null; } return at.crown; }
  crownTime(now, g = this.at.crownGrow) { return g ? 0.24 + 1.76 * ease((now - g.t0) / g.dur) : WHOLE; }

  frameTrunk(now) {
    const at = this.at, o = this.o, T = this.tree;
    if (!at) return false;
    let on = false;
    if (at.grow && now - at.grow.t0 >= at.grow.dur) at.grow = null;
    if (at.crownGrow && now - at.crownGrow.t0 >= at.crownGrow.dur) at.crownGrow = null;
    if (at.grow || at.crownGrow) on = true;
    for (const [id, q] of this.opening) if (now - q.t0 >= q.dur) this.opening.delete(id); else on = true;
    if (!on) { const was = at.bake; this.settleTrunk(); if (at.bake !== was) this.look(o.left, o.view); }
    if (at.work && at.crownGrow) {
      // (the crown waits until all of its wood is made)
      if (!this.winter || this.winter.may('crown')) for (const until = performance.now() + AWHILE; at.work && performance.now() < until;) { const step = at.work.next(); if (step.done) { at.crown = step.value; at.work = null; } }
      if (at.work && now >= at.crownGrow.t0) at.crownGrow.t0 = now + 1;
    }
    const crown = at.kind === 'crown' && (!at.crownGrow || now >= at.crownGrow.t0), tip = this.tipAt(at, now);
    const sig = on ? '' : [at.key, at.bake, o.k, o.dpr, o.y0, o.height, T.knots.filter((q) => q.x > at.bake - 60).map((q) => q.id + q.x.toFixed(1)).join(';')].join('|');
    if (sig && sig === at.sig) return false;
    at.sig = sig;
    // (up to where its tiles begin the trunk comes with the roots)
    this.tip.hidden = !crown && tip <= at.bake;
    if (this.tip.hidden) return on;
    const x0 = (crown ? Math.min(at.bake, T.crown.x0) : at.bake) - 6, x1 = crown ? Math.max(T.right, o.width / o.k) : tip + 20;
    const top = crown ? 0 : o.y0 - 90 * o.k, h = crown ? o.height : 180 * o.k, left = Math.floor(x0 * o.k), ctx = fit(this.tip, left, Math.round(top), Math.ceil(x1 * o.k) - left, Math.ceil(h), o);
    if (crown) {
      this.paint(ctx, this.crownOf(), this.crownTime(now));
      // it comes out of the trunk without an edge: over the last tile of that, or over what the tiles do not have yet
      const a = o.dpr * (T.crown.x0 * o.k - left), b = a + o.dpr * JOIN * o.k, fade = ctx.createLinearGradient(a, 0, b, 0);
      fade.addColorStop(0, 'rgba(0,0,0,1)'); fade.addColorStop(1, 'rgba(0,0,0,0)');
      ctx.save();
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.globalCompositeOperation = 'destination-out';
      ctx.fillStyle = fade;
      ctx.fillRect(0, 0, b, ctx.canvas.height);
      if (at.bake < T.crown.x0) {
        const piece = this.pieceOf(now);
        ctx.globalCompositeOperation = 'destination-over';
        ctx.drawImage(piece, Math.round((piece.at[0] - left) * o.dpr), Math.round((piece.at[1] - Math.round(top)) * o.dpr));
      }
      ctx.restore();
    } else this.paint(ctx, Object.assign(dress(tipWood(at.bake - 4, tip, { lead: LEAD, ...(at.kind === 'fray' || T.stopped ? { fray: 112, dim: 0.34, spread: 1.15 } : null) }), this.knots(T.knots, at.bake, tip, TRUNK_W, now)), { ends: !!at.grow }));
    return on;
  }

  // The trunk from its last tile to a little way under the crown, while that grows.
  pieceOf(now) {
    const { at, o, tree: T } = this, end = T.crown.x0 + JOIN + 2, c = this.piece || (this.piece = document.createElement('canvas')), sig = [at.key, at.bake, o.k, o.dpr, o.y0].join('|');
    const opens = T.knots.some((q) => q.x > at.bake - 60 && q.x < end + 60 && this.opening.has(q.id));
    if (!opens && c.sig === sig) return c;
    c.sig = opens ? '' : sig;
    const left = Math.floor((at.bake - 4) * o.k), ctx = fit(c, left, Math.round(o.y0 - 90 * o.k), Math.ceil(end * o.k) - left, Math.ceil(180 * o.k), o);
    this.paint(ctx, dress(trunkWood(at.bake - LEAD, end, { first: true, end }), this.knots(T.knots, at.bake, T.crown.x0, TRUNK_W, now)));
    this.soften(ctx, end - JOIN * 0.7, end);
    return c;
  }

  // When the wood that grows now will have come past a step: the piece it stands on, and what flows into it there.
  reaches(n, now) {
    const { at } = this, own = n.limb && this.tree.limbOf.get(n.limb), T = this.tree;
    let t = now;
    if (at && !own) {
      if (T.crown && n.x > at.to) { if (at.crownGrow) t = whenAt({ ...at.crownGrow, from: 0.24, to: 2 }, ease, (1.5 * (n.x + n.r - T.crown.x0)) / (T.crown.length || 420)); }
      else if (at.grow) t = whenAt(at.grow, easeBoth, Math.min(at.to, n.x + n.r));
    }
    for (const rec of this.limbs.values()) {
      const g = rec.grow, L = rec.L, loop = L.form === 'loop';
      if (!g) continue;
      let to = 0;
      if (L === own) {
        let best = 0, d = Infinity;
        L.line.forEach((p, i) => { const q = Math.hypot(p[0] - n.x, p[1] - n.y); if (q < d) { d = q; best = i; } });
        to = Math.min(0.97, timeAlong(L, best * STEP + n.r));      // (the last px take long: they grow under it)
      } else if (loop ? L.q.u1 === n.x : L.back && L.back.to === n.id) to = loop ? 0.9 : 2.9;
      if (to) t = Math.max(t, whenAt(g, g.even ? smooth : easeOut, to));
    }
    return t;
  }

  // Where a limb or a branch ends by now; null when it goes as far as it will.
  endOf(key, now) {
    const rec = this.limbs.get(key), t = rec && rec.grow ? this.timeOf(rec, now) : 1;
    if (t >= 1) return null;
    const p = rec.L.line[Math.floor(alongAt(rec.L, t) / STEP)];
    return [p[0], rec.grow.bend ? this.heightOf(rec.L, p[0], now) : p[1]];
  }

  // ---- for the mascot (treejumper.js) -------------------------------------------------------------------------------------------------------
  // The middle of a branch at x as it is drawn now, also while it bends to another place.
  heightOf(L, x, now) {
    const rec = this.limbs.get(L.key), g = rec && rec.grow;
    if (!g || !g.bend) return branchY(L.q, x);
    const a = branchY(g.bend.from, x);
    return a + (branchY(g.bend.to, x) - a) * smooth((now - g.t0) / g.dur);
  }
  // How far the trunk (key '') or a branch is there by now.
  front(key, now) {
    if (!key) return this.at ? this.tipAt(this.at, now) : Infinity;
    const rec = this.limbs.get(key);
    if (!rec || !rec.grow || rec.grow.bend) return Infinity;
    return rec.L.line[Math.floor(alongAt(rec.L, this.timeOf(rec, now)) / STEP)][0];
  }
  // The wood as it is painted now within a square of the tree (its corner and its side in CSS px), on another canvas.
  copy(ctx, x, y, n) {
    const put = (c, [left, top, w, h]) => {
      const a = Math.max(x, left), b = Math.min(x + n, left + w), p = Math.max(y, top), q = Math.min(y + n, top + h), d = c.width / w;
      if (b - a > 1 && q - p > 1) ctx.drawImage(c, (a - left) * d, (p - top) * d, (b - a) * d, (q - p) * d, a - x, p - y, b - a, q - p);
    };
    const tiles = (list) => { for (let i = Math.floor(x / TILE); i <= Math.floor((x + n) / TILE); i++) { const t = list.get(i); if (t) put(t.canvas, t.canvas.at); } };
    tiles(this.limbTiles.list);
    if (!this.growing.hidden && this.growing.at) put(this.growing, this.growing.at);
    tiles(this.trunkTiles.list);
    for (const c of [this.tip, this.start]) if (c.at) put(c, c.at);
  }

  // Everything that grows is there.
  finish() {
    for (const rec of this.limbs.values()) rec.grow = null;
    for (const rec of this.roots.values()) { if (rec.grow || rec.move) this.rootsDirty = true; rec.grow = rec.move = null; }
    this.opening.clear();
    if (this.at) { this.at.grow = this.at.crownGrow = null; this.settleTrunk(); }
    if (this.winter) this.winter.finish(performance.now());
    if (this.o) { this.look(this.o.left, this.o.view, this.o.top); this.frame(performance.now()); }
  }

  // ---- the light ----------------------------------------------------------------------------------------------------------------------------
  // Short white sparks run along the fibres from the roots to the ends while the run goes on: in the ground along a root,
  // then on along the trunk that is in view, up a limb of their role or on to the trunk's end.
  shine(now, on) {
    const o = this.o;
    if (!on || !o || !this.at) {
      if (this.lit) { for (const c of [this.light, this.rootLight]) { c.width = c.height = 1; } this.lit = false; this.sparks = []; }
      return;
    }
    const W = o.view, H = o.height;
    for (const [c, w] of [[this.light, W], [this.rootLight, o.ground + 8]]) {
      const pw = Math.round(w * o.dpr), ph = Math.round(H * o.dpr);
      if (c.width !== pw || c.height !== ph) { c.width = pw; c.height = ph; Object.assign(c.style, { left: '0px', top: '0px', width: w + 'px', height: H + 'px' }); }
    }
    const dt = this.lit ? Math.min(0.1, (now - this.lastLight) / 1000) : 0;
    this.lastLight = now;
    if (!this.lit) { this.lit = true; for (let i = 0; i < 9; i++) this.spark(now, Math.random() * 900); }
    if (now - this.lastSpark > 420 && this.sparks.length < 15) { this.spark(now, 0); this.lastSpark = now; }
    const a = this.light.getContext('2d'), b = this.rootLight.getContext('2d');
    for (const [ctx, x, k] of [[a, -o.left, o.k], [b, o.ground, 1]]) {
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, ctx.canvas.width, ctx.canvas.height);
      ctx.setTransform(o.dpr * k, 0, 0, o.dpr * k, x * o.dpr, o.y0 * o.dpr);
      ctx.strokeStyle = '#fff'; ctx.lineWidth = 1.7; ctx.lineCap = 'round'; ctx.globalAlpha = 0.95;
    }
    for (const s of this.sparks) {
      s.at += s.speed * dt;
      const tail = 22;
      if (s.at - tail < s.rootLen) this.trail(b, s.root, s.at - tail, Math.min(s.at, s.rootLen), 0);
      if (s.at > s.rootLen) {
        if (s.layout !== this.layouts) this.course(s);
        if (!s.wood) { s.over = true; continue; }
        const at = s.at - s.rootLen, end = s.limb ? Math.min(s.wood.len, s.into + this.grown(s.limb, now)) : s.wood.len;
        this.trail(a, s.wood, Math.max(0, at - tail), Math.min(at, end), 0);
        if (at - tail > end) s.over = true;
      }
    }
    this.sparks = this.sparks.filter((s) => !s.over);
  }

  // How much of a limb is there, from the trunk on.
  grown(key, now) {
    const rec = this.limbs.get(key);
    return !rec || (rec.grow && rec.grow.bend) ? 0 : Math.min(1, this.timeOf(rec, now)) * rec.len - 24;
  }

  spark(now, ahead) {
    const roles = [...this.roots.values()].filter((r) => r.wood && !r.grow);
    if (!roles.length) return;
    const pick = roles[Math.random() < 0.45 ? roles.findIndex((r) => r.role === 'coder') : Math.floor(Math.random() * roles.length)] || roles[0], part = pick.wood.parts[Math.floor(Math.random() * pick.wood.parts.length)];
    const P = part.line.filter((p) => p[0] < 30).map((p) => [p[0], p[1]]).reverse(), root = measured(P);
    this.sparks.push({ role: pick.role, side: pick.row.above && pick.role !== 'coder' ? -1 : 1, root, rootLen: root.len, at: ahead, speed: 200 + Math.random() * 60, wood: null, layout: null, over: false });
  }

  // Its way from the edge of the ground on, as the tree lies now: along the part of the trunk that was in view when it came
  // out, and up a limb of its role there. It keeps its way as long as the limb stands as it stood; else it goes out.
  course(s) {
    const o = this.o;
    if (s.layout == null) {
      s.from = Math.max(26, o.left / o.k);
      const mine = this.tree.limbs.filter((L) => (s.role === 'coder' ? L.role === 'subagent' : L.role === s.role) && (L.before || L).x > s.from + 20 && L.x * o.k < o.left + o.view && !L.over);
      const L = mine.length && (s.role !== 'coder' || Math.random() < 0.5) ? mine[Math.floor(Math.random() * mine.length)] : null;
      s.limb = L ? L.key : ''; s.sig = L ? this.limbs.get(L.key).sig : ''; s.f = s.role === 'coder' ? Math.random() * 1.3 - 0.75 : s.side * 0.92; s.pick = Math.floor(Math.random() * 6);
    }
    s.layout = this.layouts; s.wood = null;
    const rec = s.limb ? this.limbs.get(s.limb) : null, L = rec && rec.L;
    if (s.limb && (!rec || rec.sig !== s.sig)) return;
    const crown = this.at.kind === 'crown' ? this.tree.crown : null, end = crown ? crown.x0 : this.tipAt(this.at, this.lastLight) - 30, P = [];
    const base = L && (L.before || L), stop = L ? base.x : s.role === 'coder' ? end : Math.min(end, s.from + 420);
    for (let x = s.from; x < stop; x += STEP) P.push([x, axisAt(x) + coreAt(x) * s.f]);
    if (L && L.before) for (const p of base.line.slice(3, base.iEnd)) P.push([p[0], p[1]]);
    s.into = Math.max(0, stop - s.from) + (L && L.before ? base.iEnd * STEP : 0);
    if (L && L.form === 'loop') { for (const p of L.line) if (p[0] > L.x + 20 && (L.q.u1 == null || p[0] < L.q.u1)) P.push([p[0], p[1]]); } else if (L) for (const p of L.line.slice(3, L.iEnd - 2)) P.push([p[0], p[1]]);
    else if (s.role === 'coder' && crown && !this.at.crownGrow) for (const p of crown.limbs[s.pick].line) if (p[0] > stop) P.push([p[0], p[1]]);
    if (P.length > 2) s.wood = measured(P);
  }

  trail(ctx, way, a, b) {
    if (b <= 0 || a >= way.len) return;
    ctx.beginPath();
    let first = true;
    for (let s = Math.max(0, a); ; s = Math.min(Math.min(b, way.len), s + 5)) {
      const p = way.at(s);
      if (first) ctx.moveTo(p[0], p[1]); else ctx.lineTo(p[0], p[1]);
      first = false;
      if (s >= Math.min(b, way.len)) break;
    }
    ctx.stroke();
  }
}

// A line that is asked for a place by how far along it that is.
function measured(P) {
  const d = [0];
  for (let i = 1; i < P.length; i++) d.push(d[i - 1] + Math.hypot(P[i][0] - P[i - 1][0], P[i][1] - P[i - 1][1]));
  return {
    len: d[d.length - 1],
    at(s) {
      let lo = 1, hi = d.length - 1;
      while (lo < hi) { const m = (lo + hi) >> 1; if (d[m] < s) lo = m + 1; else hi = m; }
      const f = d[lo] > d[lo - 1] ? clamp((s - d[lo - 1]) / (d[lo] - d[lo - 1]), 0, 1) : 0, a = P[lo - 1], b = P[lo];
      return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f];
    },
  };
}
