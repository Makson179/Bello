// The pictures of the tree view (tree.js): the wood and the leaves on canvases under the steps, the sky and the ground
// with the roots, what grows, and the light that runs along the fibres while the run goes on.
//
// What stands is painted once, in tiles that lie in the scrolled content: panning moves them and paints nothing. The
// trunk has tiles of its own over those of the limbs, so a limb comes out from behind it also while it grows. Only what
// grows is painted at every frame, on a canvas of its own, and goes into the tiles when it stands. The ground, the roots
// and the sky stay at the left of the view, so the trunk slides out from behind the edge of the ground.

import { STEP, Rng, clamp, ease } from './treemath.js';
import { axisAt, coreAt } from './treeform.js';
import { ROOT_IN, crownWood, limbWood, rootWood, tipWood, trunkWood } from './treewood.js';
import { COLOR, TREE, alpha, paintWood } from './treepaint.js';
import { woodSpec } from './treelayout.js';

export const GROUND = 262;          // px from the left of the map to the edge of the ground
const BEND = 5200;                  // the edge of the ground is an arc: at y it lies y² / BEND px to the left
const TILE = 512;                   // px a tile is wide
const AHEAD = 2;                    // tiles kept ready beside the ones in view
const BRUSH = 92;                   // the trunk's last px while the run goes on: they are painted as its brush
const BAND = [-54, 70];             // the trunk's tiles, from its middle
const GROW = { step: 480, limb: 620, leaves: 900, crown: 1500, root: 620, row: 320 };   // ms

const bend = (y) => (y * y) / BEND;
const easeOut = (p) => 1 - (1 - clamp(p, 0, 1)) ** 3;
const easeBoth = (p) => ease(p);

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

// A canvas over a box of the tree (CSS px), its context set up for the tree's own px.
function fit(canvas, x, y, w, h, o) {
  const W = Math.max(1, Math.round(w * o.dpr)), H = Math.max(1, Math.round(h * o.dpr)), ctx = canvas.getContext('2d');
  if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; } else { ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, W, H); }
  Object.assign(canvas.style, { left: x + 'px', top: y + 'px', width: w + 'px', height: h + 'px' });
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
    const ctx = fit(t.canvas, i * TILE, this.top, TILE, this.height, o);
    t.sig = sig;
    this.paint(ctx, i);
    return true;
  }
  stale(i, sig) { const t = this.list.get(i); return !t || t.sig !== sig; }
  keep(from, to) { for (const [i, t] of this.list) if (i < from || i > to) { t.canvas.remove(); this.list.delete(i); } }
}

export class Stage {
  constructor({ area, canvas, heads, svg, before }) {
    this.area = area; this.host = canvas; this.heads = heads;
    this.sky = canvasOf('tSky', area, area.firstChild);
    this.limbTiles = new Tiles(box('tBack', canvas, svg), (ctx, i) => this.paintLimbs(ctx, i));
    this.growing = canvasOf('tGrow', canvas, svg);
    this.trunkTiles = new Tiles(box('tTrunk', canvas, svg), (ctx, i) => this.paintTrunk(ctx, i));
    this.tip = canvasOf('tTip', canvas, svg);
    this.collar = canvasOf('tCollar', box('tStick', canvas, svg));
    this.light = canvasOf('tLight', box('tStick', canvas, svg));
    this.veil = canvasOf('tVeil', heads, heads.firstChild);
    this.earth = canvasOf('tEarth', heads, this.veil.nextSibling);
    this.rootLight = canvasOf('tLight tRootLight', heads, this.earth.nextSibling);
    for (const c of [this.veil, this.earth, this.rootLight]) c._gone = true;   // (the names' column keeps its own order without them: graph.js inOrder)
    this.o = null; this.tree = null;
    this.limbs = new Map();                        // key → { L, sig, wood, grow, len, state }
    this.roots = new Map();                        // role → { y, spread, wood, t, grow, ... }
    this.at = null;                                // how far the trunk is drawn, and how it ends
    this.jobs = 0;
    this.sparks = []; this.lastSpark = 0; this.lit = false;
    this.painted = 0;                              // tiles painted so far (tests: what stands is not painted again)
  }

  // ---- a new layout -----------------------------------------------------------------------------------------------------------
  // o: { k: the size, dpr, y0: where the trunk's middle lies, ground: the width of the ground, width, height: of the tree in
  // CSS px, left, view: what is seen of it }. `moves`: what is new grows; else it is there at once.
  set(tree, o, moves, now, pace = 1) {
    const was = this.o, first = !this.tree;
    this.tree = tree; this.o = o; this.pace = pace;
    const size = [o.k, o.dpr, o.y0, o.height].join('|');
    if (!was || size !== [was.k, was.dpr, was.y0, was.height].join('|') || was.ground !== o.ground || was.area !== o.area) this.drawSky();
    const band = [Math.round(o.y0 + BAND[0] * o.k), Math.round((BAND[1] - BAND[0]) * o.k)];
    this.limbTiles.set(size, 0, o.height);
    this.trunkTiles.set(size, band[0], band[1]);
    this.setLimbs(moves && !first, now);
    this.setTrunk(moves && !first, now);
    this.setRoots(moves && !first, now, !was || size !== [was.k, was.dpr, was.y0, was.height].join('|') || was.ground !== o.ground);
    this.look(o.left, o.view);
    this.frame(now);
  }

  inView(x0, x1) { const { k, left, view } = this.o; return x1 * k > left - 200 && x0 * k < left + view + 200; }

  setLimbs(moves, now) {
    const seen = new Set();
    for (const L of this.tree.limbs) {
      seen.add(L.key);
      const c = L.clumps || [], sig = [L.state, L.form, L.side, L.x.toFixed(1), L.iEnd, L.end[0].toFixed(1), L.end[1].toFixed(1), c.map((q) => q.x.toFixed(0) + ',' + q.rx.toFixed(1)).join(';')].join(' ');
      let rec = this.limbs.get(L.key);
      if (rec && rec.sig === sig) { rec.L = L; continue; }
      const full = L.state === 'leaves' || L.state === 'bare' ? 2 : 1, len = L.iEnd * STEP + 66;
      const x1 = Math.max(L.end[0] + 60, ...c.map((q) => q.x + q.rx * 1.5 + 16)), old = rec;
      rec = { L, sig, len, full, x: L.x, x0: L.x - 80, x1, wood: null, grow: null };
      this.limbs.set(L.key, rec);
      if (!moves || !this.inView(rec.x0, rec.x1)) continue;
      let from = 0;
      if (old) {
        if (Math.abs(old.x - L.x) > 1) continue;                            // it stands elsewhere now: it is there at once
        from = Math.min(1, this.timeOf(old, now)) * (old.len / len);
        if (full === old.full && from > 0.999) continue;
        if (old.full === 2 && full === 2) from = Math.max(1, this.timeOf(old, now));
      }
      const last = from >= 0.98 && full === 2;
      rec.grow = { from, to: full, t0: now, dur: (last ? GROW.leaves : full === 2 ? GROW.limb + GROW.leaves : GROW.limb) * this.pace };
    }
    for (const key of [...this.limbs.keys()]) if (!seen.has(key)) this.limbs.delete(key);
  }

  timeOf(rec, now) {
    const g = rec.grow;
    if (!g) return rec.full;
    const p = (now - g.t0) / g.dur;
    return p >= 1 ? g.to : g.from + (g.to - g.from) * easeOut(p);
  }

  woodOf(rec) {
    if (!rec.wood) { const spec = woodSpec(rec.L); rec.wood = spec ? limbWood(spec) : 'dashed'; }
    return rec.wood;
  }

  // How far the trunk goes: to its brush while the run goes on, to the crown or to where it broke off when it is over.
  setTrunk(moves, now) {
    const T = this.tree, kind = T.crown ? 'crown' : T.fray ? 'fray' : 'tip', to = T.crown ? T.crown.x0 + 74 : T.fray ? T.fray.end : T.tip, was = this.at;
    const key = kind + '|' + to.toFixed(1) + '|' + (T.crown ? T.crown.x.toFixed(1) : '') + '|' + (T.stopped ? 1 : 0);
    if (was && was.key === key) return;
    const at = { key, kind, to, tip: to, bake: 0, grow: null, crown: null, crownGrow: null };
    if (moves && was && to > was.tip - 8 && this.inView(was.tip - 100, to + 40)) {
      const from = this.tipAt(was, now);
      at.grow = { from, to, t0: now, dur: GROW.step * this.pace * (kind === 'crown' ? 0.7 : 1) };
      if (T.crown) at.crownGrow = { t0: now + at.grow.dur * 0.72, dur: GROW.crown * this.pace };
      at.bake = Math.max(40, Math.min(from, was.bake + BRUSH) - BRUSH);
    }
    this.at = at;
    this.settleTrunk();
  }

  tipAt(at, now) { const g = at.grow; if (!g) return at.tip; const p = (now - g.t0) / g.dur; return p >= 1 ? g.to : g.from + (g.to - g.from) * easeBoth(p); }

  // Where the trunk's tiles end and its last part begins, when nothing of it grows.
  settleTrunk() {
    const at = this.at, T = this.tree;
    if (at.grow || at.crownGrow) return;
    at.bake = Math.max(40, at.kind === 'crown' ? T.crown.x0 + 6 : at.kind === 'fray' ? T.end ? T.end.x + 6 : at.to - 150 : at.to - BRUSH);
  }

  // ---- the tiles ----------------------------------------------------------------------------------------------------------------
  limbSig(i) {
    const { k } = this.o, x0 = (i * TILE) / k, x1 = x0 + TILE / k;
    let sig = '';
    for (const rec of this.limbs.values()) if (rec.x1 > x0 && rec.x0 < x1 && !rec.grow) sig += rec.L.key + rec.sig + '/';
    return sig;
  }
  trunkSig(i) {
    const { k } = this.o, x0 = (i * TILE) / k, x1 = x0 + TILE / k, end = this.at.bake;
    if (end <= x0) return 'none';
    return (end < x1 + 420 / k ? end.toFixed(1) : '') + '|' + this.tree.lanes.filter((l) => l.to > x0 - 20 && l.from < x1 + 20).map((l) => l.key + l.from.toFixed(0) + ':' + l.to.toFixed(0)).join(';')
      + '|' + this.tree.joints.filter((x) => x > x0 - 20 && x < x1 + 20).join(';');
  }

  paintLimbs(ctx, i) {
    const { k } = this.o, x0 = (i * TILE) / k, x1 = x0 + TILE / k;
    this.painted += 1;
    for (const rec of this.limbs.values()) if (rec.x1 > x0 && rec.x0 < x1 && !rec.grow) this.paintLimb(ctx, rec, 2);
  }
  paintLimb(ctx, rec, time) {
    const wood = this.woodOf(rec);
    if (wood === 'dashed') this.paintDashed(ctx, rec.L, Math.min(1, time)); else paintWood(ctx, wood, time);
  }

  // A check that did not happen, or never finished: three dashed lines where its limb would be.
  paintDashed(ctx, L, time) {
    const n = Math.max(4, Math.round(L.iEnd * time)), P = L.line.slice(2, n);
    if (P.length < 3) return;
    ctx.save();
    ctx.strokeStyle = L.role === 'completion' && L.form === 'skip' && L.c.step.kind === 'skip' ? TREE.amber : [TREE.coder, TREE.completion, TREE.adversary, TREE.checker, TREE.amber][COLOR[L.role]] || TREE.amber;
    ctx.lineWidth = 1.3; ctx.lineCap = 'round';
    for (const side of [-1, 0, 1]) {
      ctx.globalAlpha = side ? 0.34 : 0.75;
      ctx.setLineDash(side ? [3, 7] : [6, 6]);
      ctx.lineDashOffset = side * 4;
      ctx.beginPath();
      P.forEach((p, i) => {
        const a = P[Math.max(0, i - 1)], b = P[Math.min(P.length - 1, i + 1)], tx = b[0] - a[0], ty = b[1] - a[1], T = Math.hypot(tx, ty) || 1, off = side * 4.4 * (1 - (0.5 * i) / P.length);
        const x = p[0] - (ty / T) * off, y = p[1] + (tx / T) * off;
        if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y);
      });
      ctx.stroke();
    }
    ctx.restore();
  }

  paintTrunk(ctx, i) {
    const { k } = this.o, x0 = (i * TILE) / k, x1 = x0 + TILE / k, end = this.at.bake;
    this.painted += 1;
    if (end <= x0 + 1) return;
    const from = i === 0 ? 40 : x0;
    if (Math.min(x1, end) - from < STEP) return;
    paintWood(ctx, trunkWood(from, x1, this.tree.lanes, { first: i === 0, end: end < x1 + 420 ? end : null }));
    for (const x of this.tree.joints) if (x > x0 - 20 && x < x1 + 20) this.paintJoint(ctx, x);
  }

  // Where a revision coder took over: a knot round the trunk.
  paintJoint(ctx, x) {
    const y = axisAt(x), h = coreAt(x) + 4.5;
    ctx.save();
    for (const [dx, w, a, color] of [[0, 19, 1, '#101a22'], [-9, 1.3, 0.75, TREE.coder], [-4.5, 1, 0.4, '#9adaff'], [0, 1.2, 0.85, '#b9e4ff'], [4.5, 1, 0.4, '#9adaff'], [9, 1.3, 0.75, TREE.coder]]) {
      ctx.beginPath();
      ctx.moveTo(x + dx - 3, y - h);
      ctx.quadraticCurveTo(x + dx + 6, y, x + dx - 3, y + h);
      ctx.strokeStyle = color; ctx.lineWidth = w; ctx.globalAlpha = a; ctx.lineCap = 'round';
      ctx.stroke();
    }
    ctx.restore();
  }

  // Another part of the tree is seen: its tiles are there at once, the ones beside it a moment later.
  look(left, view) {
    const o = this.o;
    if (!o) return;
    o.left = left; o.view = view;
    this.veil.style.opacity = String(clamp(left / 40, 0, 1));
    const last = Math.max(0, Math.ceil(o.width / TILE) - 1), i0 = clamp(Math.floor(left / TILE), 0, last), i1 = clamp(Math.floor((left + view) / TILE), 0, last);
    for (let i = i0; i <= i1; i++) { this.limbTiles.show(i, this.limbSig(i), o); this.trunkTiles.show(i, this.trunkSig(i), o); }
    this.range = [Math.max(0, i0 - AHEAD), Math.min(last, i1 + AHEAD)];
    this.limbTiles.keep(i0 - 2 * AHEAD, i1 + 2 * AHEAD);
    this.trunkTiles.keep(i0 - 2 * AHEAD, i1 + 2 * AHEAD);
    this.ahead();
  }

  ahead() {
    if (this.jobs || !this.range) return;
    const next = () => {
      for (let i = this.range[0]; i <= this.range[1]; i++) {
        for (const [tiles, sig] of [[this.limbTiles, this.limbSig(i)], [this.trunkTiles, this.trunkSig(i)]]) if (tiles.stale(i, sig)) return () => tiles.show(i, sig, this.o);
      }
      return null;
    };
    if (!next()) return;
    this.jobs = window.setTimeout(() => { this.jobs = 0; const job = next(); if (job) { job(); this.ahead(); } }, 12);
  }

  // Nothing waits to be painted.
  ready() { return !this.jobs; }

  // ---- the sky and the ground ------------------------------------------------------------------------------------------------------
  edge(y) { return this.o.ground - bend(y) * this.o.k; }   // the edge of the ground at y (the tree's px), in CSS px

  drawSky() {
    const o = this.o, W = o.area, H = o.height, c = this.sky, ctx = c.getContext('2d'), k = o.k, X = o.ground, Y = o.y0;
    c.width = Math.round(W * o.dpr); c.height = Math.round(H * o.dpr);
    Object.assign(c.style, { width: W + 'px', height: H + 'px' });
    ctx.setTransform(o.dpr, 0, 0, o.dpr, 0, 0);
    // the light comes over the edge of the ground: violet far out, orange close by
    for (const [rx, ry, stops] of [[496, 620, [[0, '#7c3aed', 0.20], [0.55, '#4c2fb8', 0.10], [1, '#4c2fb8', 0]]], [193, 420, [[0, '#ff8a3a', 0.40], [0.35, '#ff7a17', 0.16], [1, '#ff7a17', 0]]]]) {
      ctx.save();
      ctx.translate(X, Y); ctx.scale((rx / ry) * k, k);
      const g = ctx.createRadialGradient(0, 0, 0, 0, 0, ry);
      for (const [at, color, a] of stops) g.addColorStop(at, alpha(color, a));
      ctx.fillStyle = g;
      ctx.fillRect(-ry, -ry, 2 * ry, 2 * ry);
      ctx.restore();
    }
    this.strokeEdge(ctx, [[58, 0.035], [48, 0.04], [39, 0.05], [31, 0.06], [24, 0.07], [17, 0.08], [11, 0.09]]);
  }

  // The edge of the ground, lit most where the trunk comes out: strokes of [width, strength].
  strokeEdge(ctx, strokes, x0 = 0) {
    const o = this.o, top = -o.y0 / o.k - 6, bottom = (o.height - o.y0) / o.k + 6, g = ctx.createLinearGradient(0, 0, 0, o.height);
    for (const [at, color, a] of [[0, '#ffb27a', 0.12], [0.22, '#ffb27a', 0.5], [clamp(o.y0 / o.height, 0.3, 0.7), '#fff6ea', 1], [0.78, '#ffb27a', 0.5], [1, '#ffb27a', 0.12]]) g.addColorStop(at, alpha(color, a));
    ctx.save();
    ctx.beginPath();
    for (let y = top; y <= bottom; y += 8) ctx.lineTo(x0 + this.edge(y), o.y0 + y * o.k);
    ctx.strokeStyle = g;
    for (const [w, a] of strokes) { ctx.lineWidth = w; ctx.globalAlpha = a; ctx.stroke(); }
    ctx.restore();
  }

  shape(ctx, more = 0) {
    const o = this.o, top = -o.y0 / o.k - 6, bottom = (o.height - o.y0) / o.k + 6;
    ctx.beginPath();
    for (let y = top; y <= bottom; y += 8) ctx.lineTo(this.edge(y) + more, o.y0 + y * o.k);
    ctx.lineTo(-10, o.height + 10); ctx.lineTo(-10, -10);
    ctx.closePath();
  }

  setRoots(moves, now, resized) {
    const seen = new Set();
    let dirty = resized;
    for (const row of this.tree.roots) {
      const role = row.agent.role, sig = row.y.toFixed(1) + '|' + row.spread.toFixed(1) + '|' + this.o.ground;
      seen.add(role);
      const rec = this.roots.get(role);
      if (rec && rec.sig === sig) continue;
      dirty = true;
      const next = { role, row, sig, wood: null, grow: null, move: null, y: row.y, spread: row.spread };
      if (moves && !rec) next.grow = { t0: now, dur: GROW.root * this.pace };
      if (moves && rec && rec.sig.split('|')[2] === String(this.o.ground)) next.move = { y: this.rootY(rec, now), spread: rec.spread, t0: now, dur: GROW.row * this.pace };
      this.roots.set(role, next);
    }
    for (const role of [...this.roots.keys()]) if (!seen.has(role)) { this.roots.delete(role); dirty = true; }
    if (dirty) this.rootsDirty = true;
  }
  rootY(rec, now) { const m = rec.move; if (!m) return rec.y; const p = (now - m.t0) / m.dur; return p >= 1 ? rec.y : m.y + (rec.y - m.y) * easeBoth(p); }

  rootOf(rec, y) {
    if (rec.wood && rec.wood.y === y) return rec.wood;
    const role = rec.role, own = this.tree.limbs.find((L) => L.role === role && L.lane && L.lane.side > 0 && L.lane.from === 0);
    const lane = role === 'coder' ? null : own ? { ...own.lane, to: 1e6 }
      : { key: 'root:' + role, side: rec.row.above ? -1 : 1, off: rec.row.above ? (x) => coreAt(x) * (1.02 - 0.5 * Math.min(1, x / 90)) : (x) => coreAt(x) + 1, n: { completion: 9, revision: 5, runtime: 4 }[role] || 3, r: 4.3, gap: rec.row.above ? 0.8 : 4, from: 0, to: 1e6 };
    rec.wood = rootWood([{ key: role, color: COLOR[role], y, spread: rec.spread, core: role === 'coder', lane }], (this.o.ground / this.o.k) * 0.9, bend);
    rec.wood.y = y;
    return rec.wood;
  }

  // The ground with the roots in it, and the first px of the trunk outside it, where they come together: over the trunk
  // that lies there when the view has moved on, fading into it.
  drawGround(now) {
    const o = this.o, ctx = fit(this.earth, 0, 0, o.ground + 48, o.height, o), list = [...this.roots.values()].sort((a, b) => (a.role === 'coder') - (b.role === 'coder'));
    ctx.setTransform(o.dpr, 0, 0, o.dpr, 0, 0);
    const g = ctx.createLinearGradient(o.ground, 0, 0, 0);
    g.addColorStop(0, '#120f0e'); g.addColorStop(0.5, '#0c0b0c'); g.addColorStop(1, '#0a0a0a');
    this.shape(ctx);
    ctx.fillStyle = g;
    ctx.fill();
    const rng = new Rng('specks'), n = Math.round((o.ground * o.height) / 860);
    ctx.fillStyle = 'rgba(255,255,255,.10)';
    for (let i = 0; i < n; i++) { const y = rng.range(6, o.height - 6), x = rng.range(6, this.edge((y - o.y0) / o.k) - 8); ctx.beginPath(); ctx.arc(x, y, 0.8, 0, 6.3); ctx.fill(); }
    this.strokeEdge(ctx, [[13, 0.07], [9.5, 0.12], [6.5, 0.2], [4, 0.3], [1.5, 1]]);
    ctx.save();
    this.shape(ctx, 3);
    ctx.clip();
    ctx.setTransform(o.dpr * o.k, 0, 0, o.dpr * o.k, o.ground * o.dpr, o.y0 * o.dpr);
    const woods = list.map((rec) => [this.rootOf(rec, this.rootY(rec, now)), rec.grow ? easeOut((now - rec.grow.t0) / rec.grow.dur) : 2]);
    for (const [wood, t] of woods) paintWood(ctx, wood, t);
    ctx.restore();
    // outside the ground, under the steps
    const w = ROOT_IN * o.k + 12, h = 190 * o.k, c = fit(this.collar, -12, o.y0 - h / 2, w, h, o);
    for (const [wood, t] of woods) paintWood(c, wood, t);
    c.setTransform(o.dpr, 0, 0, o.dpr, 0, 0);
    c.globalCompositeOperation = 'destination-out';
    const fade = c.createLinearGradient(0, 0, w, 0);
    fade.addColorStop(0.5, 'rgba(0,0,0,0)'); fade.addColorStop(0.97, 'rgba(0,0,0,1)');
    c.fillStyle = fade;
    c.fillRect(0, 0, w + 2, h + 2);
    c.globalCompositeOperation = 'source-over';
    this.drawVeil(woods);
    this.rootsDirty = false;
  }

  // What of the tree has gone past the edge of the ground fades out before it: the sky once more over the first px beside
  // the edge, with the trunk that comes out there. (Not while the tree stands at its beginning: look.)
  drawVeil(woods) {
    const o = this.o, x0 = o.ground - 26, w = 74, v = fit(this.veil, x0, 0, w, o.height, o);
    v.setTransform(o.dpr, 0, 0, o.dpr, -x0 * o.dpr, 0);
    v.fillStyle = TREE.bg;
    v.fillRect(x0, 0, w, o.height);
    v.drawImage(this.sky, 0, 0, o.area, o.height);
    v.setTransform(o.dpr * o.k, 0, 0, o.dpr * o.k, (o.ground - x0) * o.dpr, o.y0 * o.dpr);
    for (const [wood, t] of woods) paintWood(v, wood, t);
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
    for (const rec of this.limbs.values()) {
      if (!rec.grow) continue;
      if (now - rec.grow.t0 >= rec.grow.dur) { rec.grow = null; done = true; } else list.push(rec);
    }
    if (done) this.look(this.o.left, this.o.view);
    if (list.length) {
      on = true;
      const o = this.o, x0 = Math.max(Math.min(...list.map((r) => r.x0)) * o.k, o.left - 300), x1 = Math.min(Math.max(...list.map((r) => r.x1)) * o.k, o.left + o.view + 300);
      if (x1 > x0) {
        const ctx = fit(this.growing, Math.floor(x0), 0, Math.ceil(x1 - x0), o.height, o);
        for (const rec of list) this.paintLimb(ctx, rec, this.timeOf(rec, now));
        this.growing.hidden = false;
      }
    } else if (!this.growing.hidden) { this.growing.hidden = true; this.growing.width = this.growing.height = 1; }
    if (this.frameTrunk(now)) on = true;
    return on;
  }

  frameTrunk(now) {
    const at = this.at, o = this.o, T = this.tree;
    if (!at) return false;
    let on = false;
    if (at.grow && now - at.grow.t0 >= at.grow.dur) at.grow = null;
    if (at.crownGrow && now - at.crownGrow.t0 >= at.crownGrow.dur) at.crownGrow = null;
    if (at.grow || at.crownGrow) on = true;
    if (!on) { const was = at.bake; this.settleTrunk(); if (at.bake !== was) this.look(o.left, o.view); }
    const crown = at.kind === 'crown' && (!at.crownGrow || now >= at.crownGrow.t0), tip = this.tipAt(at, now);
    const sig = on ? '' : [at.key, at.bake, o.k, o.dpr, o.y0, o.height].join('|');
    if (sig && sig === at.sig) return false;
    at.sig = sig;
    const x0 = (crown ? Math.min(at.bake, T.crown.x0) : at.bake) - 6, x1 = crown ? T.crown.x + 400 : tip + 20;
    const top = crown ? 0 : o.y0 - 90 * o.k, h = crown ? o.height : 180 * o.k, left = Math.floor(x0 * o.k), ctx = fit(this.tip, left, Math.round(top), Math.ceil(x1 * o.k) - left, Math.ceil(h), o);
    if (crown) {
      if (!at.crown) at.crown = crownWood(T.crown);
      // it grows out of the brush that is there
      const t = at.crownGrow ? 0.24 + 1.76 * ease((now - at.crownGrow.t0) / at.crownGrow.dur) : 2;
      if (at.bake < T.crown.x0) paintWood(ctx, trunkWood(at.bake - 2, T.crown.x0 + 6, [], { first: true, end: T.crown.x0 + 6 }));
      paintWood(ctx, at.crown, t);
    } else paintWood(ctx, tipWood(at.bake - 4, tip, at.kind === 'fray' || T.stopped ? { fray: 112, dim: 0.34, spread: 1.15 } : {}));
    return on;
  }

  // Everything that grows is there.
  finish() {
    for (const rec of this.limbs.values()) rec.grow = null;
    for (const rec of this.roots.values()) { if (rec.grow || rec.move) this.rootsDirty = true; rec.grow = rec.move = null; }
    if (this.at) { this.at.grow = this.at.crownGrow = null; this.settleTrunk(); }
    if (this.o) { this.look(this.o.left, this.o.view); this.frame(performance.now()); }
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
    for (const [ctx, x] of [[a, -o.left], [b, o.ground]]) {
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, ctx.canvas.width, ctx.canvas.height);
      ctx.setTransform(o.dpr * o.k, 0, 0, o.dpr * o.k, x * o.dpr, o.y0 * o.dpr);
      ctx.strokeStyle = '#fff'; ctx.lineWidth = 1.7; ctx.lineCap = 'round'; ctx.globalAlpha = 0.95;
    }
    for (const s of this.sparks) {
      s.at += s.speed * dt;
      const tail = 22;
      if (s.at - tail < s.rootLen) this.trail(b, s.root, s.at - tail, Math.min(s.at, s.rootLen), 0);
      if (s.at > s.rootLen) {
        if (!s.wood) s.wood = this.course(s);
        this.trail(a, s.wood, Math.max(0, s.at - tail - s.rootLen), s.at - s.rootLen, 0);
        if (s.at - s.rootLen - tail > s.wood.len) s.over = true;
      }
    }
    this.sparks = this.sparks.filter((s) => !s.over);
  }

  spark(now, ahead) {
    const roles = [...this.roots.values()].filter((r) => r.wood && !r.grow);
    if (!roles.length) return;
    const pick = roles[Math.random() < 0.45 ? roles.findIndex((r) => r.role === 'coder') : Math.floor(Math.random() * roles.length)] || roles[0], part = pick.wood.parts[Math.floor(Math.random() * pick.wood.parts.length)];
    const P = part.line.filter((p) => p[0] < 30).map((p) => [p[0], p[1]]).reverse(), root = measured(P);
    this.sparks.push({ role: pick.role, side: pick.row.above && pick.role !== 'coder' ? -1 : 1, root, rootLen: root.len, at: ahead, speed: 200 + Math.random() * 60, wood: null, over: false });
  }

  // Its way from the edge of the ground on: along the part of the trunk in view, and up a limb of its role there.
  course(s) {
    const o = this.o, from = Math.max(26, o.left / o.k), P = [], end = this.at.kind === 'crown' ? this.tree.crown.x0 : this.tipAt(this.at, this.lastLight) - 30;
    const mine = this.tree.limbs.filter((L) => (s.role === 'coder' ? L.role === 'subagent' : L.role === s.role) && L.x > from + 20 && L.x * o.k < o.left + o.view && L.state !== 'dashed' && !L.parent);
    const L = mine.length && (s.role !== 'coder' || Math.random() < 0.5) ? mine[Math.floor(Math.random() * mine.length)] : null, stop = L ? L.x : s.role === 'coder' ? end : Math.min(end, from + 420);
    const f = s.role === 'coder' ? Math.random() * 1.3 - 0.75 : s.side * 0.92, low = s.role !== 'coder' && s.side > 0 ? 6 : 0;
    for (let x = from; x < stop; x += STEP) P.push([x, axisAt(x) + coreAt(x) * f + low]);
    if (L) for (const p of L.line.slice(3, L.iEnd - 2)) P.push([p[0], p[1]]);
    else if (s.role === 'coder' && this.at.kind === 'crown') { const c = this.tree.crown.limbs[Math.floor(Math.random() * 6)]; for (const p of c.line) if (p[0] > stop) P.push([p[0], p[1]]); }
    return measured(P.length > 2 ? P : [[from, axisAt(from)], [from + 8, axisAt(from + 8)], [from + 16, axisAt(from + 16)]]);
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
