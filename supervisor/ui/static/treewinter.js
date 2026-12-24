// The winter of the tree view (settings.js: the New Year mood, in its season): a night sky with northern lights
// (treenight.js) and snow on whatever of the wood looks up (treesnow.js). The Stage (treestage.js) makes one while it is
// winter; without it nothing of the tree is any different.
//
// The snow lies on canvases of its own over the wood, one for each piece of wood in each tile of the tree, so it can fall
// off, keep prints and step back with its limb while the wood stays as it is painted. It comes with the wood: what grows has
// a front of snow that follows the wood's own, never before it.

import { allOf, clamp, ease } from './treemath.js';
import { coreAt } from './treeform.js';
import { ON_BOUGHS, ON_CROWN, ON_LEAVES, ON_WOOD, Columns, boxOf, drawSnow, pile } from './treesnow.js';
import { NorthernLights, edgeSnow, paintNight, trunkLine } from './treenight.js';
import { Air } from './treeair.js';
import { Marks } from './treemarks.js';
import { backY, branchY } from './treeloop.js';
import { run, still, stop } from './motion.js';
import { ROOT_IN, trunkTop } from './treewood.js';

const PAD = 40;                     // px on each side of a piece that are worked out too, so that pieces fit together
const LAG = 240, AFTER = 300;       // ms the snow comes after the wood, and takes to be there when the wood is (at a run's own pace)
const FRESH = 0.18;                 // of a limb's time behind the front the snow is still getting deeper
const TIP = [8, 70];                // px behind the trunk's end where it begins, and until it is all there
const FREE = 34;                    // px round the last step without snow (it has a cap)
const APART = 4, BESIDE = 14;       // px between snow and words, and beside them until it is as deep as it would be
const SHORT = 6;                    // px of leaves that are too few for snow
const SINKS = 2.6;                  // px the mascot's feet are down in the snow
const SHARE = 3;                    // ms of a frame for the snow that a new layout has changed
const REST = 40;                    // ms from one new layout to the next that is spared all work ahead (may)
const CELL = 4;                     // px of the page: how finely the snow of the crown knows since when there is wood under it

// The time of the frame the page is in: the same for all that is called in it.
const pageTime = () => document.timeline.currentTime || 0;

export class Winter {
  constructor(stage, { canvasOf, box }) {
    this.stage = stage;
    this.lights = new NorthernLights(canvasOf('tLights', stage.area, stage.sky.nextSibling));
    this.host = box('tSnow', stage.host, stage.svg);
    // the air lies over the snow, and over the ground; both stay where the view is
    this.sticks = [box('tStick', stage.host, stage.svg), box('tStick', stage.heads, stage.rootLight.nextSibling)];
    this.sticks[1]._gone = true;
    this.air = new Air(...this.sticks.map((el) => canvasOf('tAir', el)));
    this.marks = new Marks(this); this.last = 0;
    this.make = canvasOf;
    this.covers = new Map();        // tile|piece → { i, key, sig, piles, canvas, at, img }
    this.todo = new Set();          // the ones that wait to be worked out anew
    this.made = new Map();          // tile → the snow of the crown there (crownWork)
    this.shown = new Map();         // tile → what it was worked out from
    this.fronts = new Map();        // limb → { sig, len, from, g, at: how far its snow is }
    this.tip = null;                // the same for the trunk and for the crown
    this.had = {}; this.laidOut = -REST; this.drawnIn = null;   // (may, frame)
    this.tickFn = (now) => this.tick(now);
    this.wakeFn = () => this.wake();
    document.addEventListener('visibilitychange', this.wakeFn);
  }

  remove() {
    stop(this.tickFn);
    document.removeEventListener('visibilitychange', this.wakeFn);
    for (const el of [this.lights.canvas, this.host, ...this.sticks]) el.remove();
    this.stage.sky.style.transform = '';
  }

  // ---- the sky -----------------------------------------------------------------------------------------------------------------
  // (`edge`: the snow on the edge of the ground, for a ctx in px of the map: the sky's and the ground's)
  drawSky(ctx, W, H) {
    const { o } = this.stage, edge = (y) => this.stage.edge(y);
    this.edge = edgeSnow(H, o.y0, edge, o.dpr);
    paintNight(ctx, W, H, { y0: o.y0, ground: o.ground, edge, seed: o.seed || '', snow: this.edge });
    this.lights.fit(W, H, o.ground);
  }

  // Every frame: the northern lights when their next picture is due.
  wake() {
    if (!this.stage.o) return;
    if (still()) { this.lights.turn(performance.now()); this.showLights(performance.now(), true); this.air.still(); return; }
    run(this.tickFn);
  }
  tick(now) {
    if (still()) return false;
    if (this.lights.turn(now)) this.showLights(now, this.moved);
    this.marks.step(this.last ? Math.min(0.5, (now - this.last) / 1000) : 0);
    this.last = now;
    this.air.tick(now);
    return true;
  }
  // The tree is panned. (In a low window also up and down, and the sky with it: the ground has its edge on both.)
  look() {
    const { sky, o: { left, top } } = this.stage, up = top ? `translateY(${-Math.round(top)}px)` : '';
    for (const el of [sky, this.lights.canvas]) if (el.style.transform !== up) el.style.transform = up;
    this.showLights();
    this.air.look(left, top);
    if (this.air.panned && still()) this.air.still();
  }
  // `again`: the tree is another one, or grows.
  showLights(now = performance.now(), again = false) {
    const L = this.lights, { left, view, words } = this.stage.o;
    if (!L.drawn) return;
    if (again || !L.hemAt || left < L.hemAt[0] || left + view > L.hemAt[0] + L.hemAt[1]) {
      const x0 = Math.max(-40, left - view / 2);
      L.drawHem(this.wood(now, x0, x0 + 2 * view), x0, 2 * view);
      this.moved = this.growing;
    }
    L.show(left, words);
  }

  // The wood and the leaves as lines and puffs, in px of the page, as far as they are there: what the hem goes round.
  wood(now, a, b) {
    const S = this.stage, { k, y0 } = S.o, T = S.tree, X = (x) => x * k, Y = (y) => y0 + y * k, lines = [], puffs = [];
    const line = (pts, half) => lines.push({ pts: pts.map((p) => [X(p[0]), Y(p[1])]), half: half * k }), leaves = (list, t, from) => { const a = ease((t - from) / 0.6); if (a > 0) for (const c of list) puffs.push({ x: X(c.x), y: Y(c.y), rx: c.rx * k, ry: c.ry * k, a }); };
    const tip = S.at ? Math.min(S.tipAt(S.at, now), T.crown ? T.crown.x0 + 60 : Infinity) : 0, trunk = trunkLine(Math.max(0, a / k), Math.min(tip, b / k));
    line(trunk.pts, trunk.half);
    for (const rec of S.order || []) {
      if (rec.x1 * k < a || rec.x0 * k > b) continue;
      const L = rec.L, t = S.timeOf(rec, now), n = t >= 1 ? L.line.length : Math.max(0, Math.round(L.line.length * t)), loop = L.form === 'loop';
      line(L.line.slice(0, loop ? n : Math.min(n, L.iEnd + 1)).filter((p, i, all) => i % 3 === 0 || i === all.length - 1).map((p) => [p[0], loop && rec.grow && rec.grow.bend ? S.heightOf(L, p[0], now) : p[1]]), loop ? 9 : 6);
      if (L.state === 'leaves') leaves(L.clumps, t, 1.1);
      if (L.back && t > 2) { const pts = [], u1 = L.back.u0 + (L.back.u1 - L.back.u0) * (t - 2); for (let u = L.back.u0; u < u1; u += 18) pts.push([u, backY(L.back, u)]); line(pts, 5); }
    }
    if (T.crown && S.at && S.at.kind === 'crown') {
      const t = S.crownTime(now);
      for (const L of T.crown.limbs) { line(L.line.slice(0, Math.ceil(L.line.length * clamp(t / 1.4, 0, 1))).filter((p, i, all) => i % 3 === 0 || i === all.length - 1), 6); leaves(L.clumps, t, 1); }
    }
    return { lines, puffs };
  }

  // ---- how far the snow is ----------------------------------------------------------------------------------------------------------
  // A new layout: what grows gets a front.
  set(now, moves) {
    const S = this.stage, { o } = S, pace = S.pace, seen = new Set(), at = pageTime();
    this.slow = moves; this.drawnIn = null;
    if (moves && at - this.laidOut >= REST) this.laidOut = at;
    this.sticks[0].style.left = o.ground + 'px';
    this.air.fit({ W: o.area, H: o.tall, ground: o.ground, edge: (y) => S.edge(y), y0: o.y0, words: o.words, names: o.names, seed: o.seed });
    if (!moves) this.marks.clear();
    for (const rec of S.limbs.values()) {
      const key = rec.L.key, was = this.fronts.get(key);
      seen.add(key);
      if (was && was.sig === rec.sig) { if (!rec.grow) was.wait = 0; continue; }
      const old = was ? this.frontOf(was, now) : null;
      if (!rec.grow) { this.fronts.set(key, { sig: rec.sig, len: rec.len, full: rec.full, g: null }); continue; }
      // (it goes on from where it is, on a limb that is longer now)
      const got = !was ? 0 : Math.min(was.full, old == null ? was.full : old), from = Math.min(rec.grow.from, got <= 1 ? got * Math.min(1, was ? was.len / rec.len : 1) : got);
      this.fronts.set(key, { sig: rec.sig, len: rec.len, full: rec.full, from, g: { ...rec.grow, pace } });
    }
    for (const key of [...this.fronts.keys()]) if (!seen.has(key)) this.fronts.delete(key);
    this.moved = true;
    this.wake();
  }

  // Whether there is time in this frame of the page for some work ahead, the crown's or the snow's: one share in each, and
  // none in one that is long already with a new layout. (The page may call a frame up to three times.)
  may(work) {
    const at = pageTime();
    if (at === this.laidOut || at === this.had[work]) return false;
    this.had[work] = at;
    return true;
  }

  // How far a front is: what has a time up to it has snow; null when all of it is there.
  frontOf(f, now) {
    const g = f.g;
    if (!g) return null;
    const lag = LAG * g.pace, over = (now - lag - g.t0 - g.dur) / (AFTER * g.pace);
    if (over >= 1) { f.g = null; return null; }
    return Math.max(f.from, this.stage.timeOf({ grow: g, full: f.full }, now - lag)) + clamp(over, 0, 1) * (FRESH + 0.02);
  }

  // How much of the snow on a piece is there: a function of the wood's time, or null.
  come(key, now) {
    const S = this.stage, { at } = S;
    if (key === ' ') {
      if (at.kind === 'crown' && !at.crownGrow) return null;
      const more = at.crownGrow ? 100 * ease((now - at.crownGrow.t0) / (0.4 * at.crownGrow.dur)) : 0, end = S.tipAt(at, now) + more - TIP[0], w = at.kind === 'fray' ? 1.7 * TIP[1] : TIP[1];
      return (x) => ease((end - x) / w);
    }
    if (key === ' crown') { const t = this.crownFront(now); return t == null ? null : (x) => ease((t - x) / (1.2 * FRESH)); }
    const f = this.fronts.get(key), t = f ? this.frontOf(f, now) : null;
    if (t == null) return null;
    const { from } = f;
    return (x) => (x <= from - FRESH ? 1 : ease((t - x) / FRESH));
  }
  crownFront(now) {
    const S = this.stage, c = this.crown;
    if (!c) return null;
    const lag = LAG * c.pace, over = (now - lag - c.t0 - c.dur) / (AFTER * c.pace);
    if (over >= 1) { this.crown = null; return null; }
    return S.crownTime(now - lag, c) + clamp(over, 0, 1) * 0.3;
  }

  // ---- the snow on the wood --------------------------------------------------------------------------------------------------------------
  // What lies in the tile i: [[piece, what its snow is worked out from]...].
  pieces(i) {
    const S = this.stage, T = S.tree, [x0, x1] = S.tileSpan(i), out = [], said = this.wordsNear(x0, x1).map((b) => b.map(Math.round).join()).join(';');
    const list = S.order.filter((rec) => rec.x1 > x0 && rec.x0 < x1), ids = list.map((rec) => rec.L.key + rec.sig + rec.ids).join('/');
    if (S.at && T.nodes.length) out.push([' ', S.trunkSig(i, S.at.kind === 'crown' ? T.crown.x0 : Infinity) + said + ids + (S.at.crown && x1 + PAD > T.crown.x0 ? 'crown' : '') + (i ? '' : S.firstIds)]);
    if (S.at && S.at.crown && x1 > T.crown.x0) out.push([' crown', this.crownSig(i)]);
    for (const rec of list) out.push([rec.L.key, ids + said]);
    return out;
  }

  // The snow of one piece in the tree's px from x0 to x1: its surfaces.
  piles(key, x0, x1, now) {
    // (the trunk is only worked out up to a little way into the crown)
    const S = this.stage, T = S.tree, crown = S.at && S.at.kind === 'crown' ? T.crown : null, C = new Columns(Math.max(0, x0 - PAD), Math.min(x1, key === ' ' && crown ? crown.x0 : Infinity) + PAD), n = C.n, most = this.roomUnder(this.wordsNear(x0, x1, key)), out = [];
    const near = (rec) => rec.x1 > C.x0 && rec.x0 < C.x0 + n;
    if (key === ' ') {
      this.trunk(C, 1, crown ? crown.x0 : Infinity, now);
      if (crown && S.at.crown && C.x0 + n > crown.x0) C.wood(S.at.crown, 2);
      for (const rec of S.order) if (near(rec)) C.wood(S.woodOf(rec, now), 2);
      const held = crown ? this.beside(T) : null;
      for (const run of C.tops()) { run.t = run.t.map((_, i) => run.x0 + i); out.push(pile(run, ON_WOOD, { held, most })); }
      return out;
    }
    const rec = S.limbs.get(key), wood = S.woodOf(rec, now);
    C.wood(wood);
    this.trunk(C, 2, S.at ? S.at.to : Infinity, now);
    // what lies before it
    for (const q of S.order.slice(S.order.indexOf(rec) + 1)) if (near(q)) C.wood(S.woodOf(q, now), 2);
    out.push(...this.leaves(wood, x0, x1, most));
    for (const run of C.tops()) out.push(pile(run, ON_WOOD, { most }));
    return out;
  }
  // The end of the trunk under the crown, softly: against the sky its cut would be seen.
  soften(ctx, x0, x1) {
    const fade = ctx.createLinearGradient(x0, 0, x1, 0);
    fade.addColorStop(0, 'rgba(0,0,0,0)'); fade.addColorStop(1, '#000');
    ctx.save();
    ctx.globalCompositeOperation = 'destination-out'; ctx.fillStyle = fade;
    ctx.fillRect(x0, -200, x1 - x0 + 80, 400);
    ctx.restore();
  }
  // The trunk as columns: its upper edge, parted around the steps, and the roots it begins with.
  trunk(C, own, end, now) {
    const S = this.stage, K = S.knots(S.tree.knots, C.x0, C.x0 + C.n, 34, now);
    for (let i = 0; i < C.n && C.x0 + i <= end; i++) { const x = C.x0 + i, y = trunkTop(x); K.at(x, y); C.put(i, K.py, K.py + 2 * coreAt(x) + 6, x, own); }
    if (C.x0 < ROOT_IN) for (const rec of S.roots.values()) if (rec.wood) C.wood(rec.wood.parted, own, S.o.k);
  }
  // None round the run's last step.
  beside(T) { return (x, y) => ease((Math.hypot(x - T.end.x, y - T.end.y) - FREE * T.z) / 3); }
  leaves(wood, x0, x1, most) {
    if (!wood.front.length) return [];
    const C = new Columns(Math.max(0, x0 - PAD), x1 + PAD);
    C.leaves(wood.front);
    return C.tops(2.5, 6).filter((run) => run.y.length > SHORT).map((run) => pile(run, ON_LEAVES, { most }));
  }

  // ---- the snow of the crown ----------------------------------------------------------------------------------------------------------
  // It is a lot of it, so it is worked out in small pieces together with the crown's wood, before that grows (treestage.js
  // crownWork): for each tile what lies there, a picture of all of it, and since when there is wood under each place. While
  // the crown grows a frame only has to show as much of the picture as has wood by then.
  *crownWork(wood) {
    const S = this.stage, made = this.made = new Map();
    for (let i = S.tileAt(S.tree.crown.x0), to = S.tileAt(S.tree.right); i <= to; i++) {
      const [x0, x1] = S.tileSpan(i), m = { sig: this.size() + this.crownSig(i), piles: yield* this.crownPiles(wood, x0, x1) };
      m.at = this.boxOn(m.piles, x0, x1);
      if (m.at) { m.full = document.createElement('canvas'); yield* this.picture(m.full, m); m.since = this.since(m); }
      made.set(i, m);
      yield;
    }
  }
  size() { const { k, dpr, y0 } = this.stage.o; return [k, dpr, y0].join(); }
  crownSig(i) { const S = this.stage, [x0, x1] = S.tileSpan(i); return 'crown' + S.at.key + this.wordsNear(x0, x1).map((b) => b.map(Math.round).join()).join(';') + S.firstIds; }
  *crownPiles(wood, x0, x1) {
    const S = this.stage, T = S.tree, from = Math.max(0, x0 - PAD), C = new Columns(from, x1 + PAD), F = new Columns(from, x1 + PAD), most = this.roomUnder(this.wordsNear(x0, x1)), held = this.beside(T), out = [];
    this.trunk(C, 2, T.crown.x0);
    for (const part of wood.parts) { C.part(part); yield; }
    C.holes(wood.holes);
    for (const rec of S.order) if (rec.x1 > C.x0 && rec.x0 < C.x0 + C.n) { C.wood(S.woodOf(rec), 2); yield; }
    for (let i = 0; i < wood.front.length; i += 400) { F.leaves(wood.front.slice(i, i + 400)); yield; }
    for (const run of yield* F.topping(2.5, 6)) if (run.y.length > SHORT) { out.push(pile(run, ON_CROWN, { most })); yield; }
    for (const run of yield* C.topping()) { out.push(pile(run, ON_BOUGHS, { held, most })); yield; }
    return out;
  }
  // All of the snow of some surfaces on a canvas.
  *picture(canvas, { piles, at }) {
    const { k, dpr, y0 } = this.stage.o, W = canvas.width = Math.max(1, Math.round(at[2] * dpr)), H = canvas.height = Math.round(at[3] * dpr), ctx = canvas.getContext('2d'), img = ctx.createImageData(W, H);
    for (const q of piles) { drawSnow(img.data, W, H, { s: k * dpr, ox: at[0] * dpr, oy: (at[1] - y0) * dpr }, [q]); yield; }
    ctx.putImageData(img, 0, 0);
  }
  // Since when there is wood under each CELL of a picture: the latest of what lies there; -1 where there is none.
  since({ piles, at: [x, y, w, h] }) {
    const { k, y0 } = this.stage.o, W = Math.ceil(w / CELL) + 1, H = Math.ceil(h / CELL) + 1, t = new Float32Array(W * H).fill(-1), all = new Float32Array(W * H).fill(-1);
    for (const q of piles) for (let i = 0; i < q.n; i++) {
      if (q.own && q.own[i] !== 1) continue;
      const X = Math.floor(((q.x0 + i) * k - x) / CELL), to = Math.min(H - 1, Math.floor((y0 + (q.y[i] + 7) * k - y) / CELL));
      if (X >= 0 && X < W) for (let Y = Math.max(0, Math.floor((y0 + (q.y[i] - q.h[i] - 1) * k - y) / CELL)); Y <= to; Y++) t[Y * W + X] = Math.max(t[Y * W + X], q.t[i]);
    }
    // (the places beside it as well: it is drawn larger, evenly)
    for (let Y = 0; Y < H; Y++) for (let X = 0; X < W; X++) { let v = -1; for (let b = Math.max(0, Y - 1); b <= Math.min(H - 1, Y + 1); b++) for (let a = Math.max(0, X - 1); a <= Math.min(W - 1, X + 1); a++) v = Math.max(v, t[b * W + a]); all[Y * W + X] = v; }
    return { W, H, t: all };
  }
  // The part of the crown's picture that has wood by now.
  reveal(c, come) {
    const { canvas, full, since: { W, H, t } } = c, ctx = canvas.getContext('2d'), { dpr } = this.stage.o;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.globalCompositeOperation = 'copy';
    ctx.drawImage(full, 0, 0);
    if (come) {
      const mask = this.mask || (this.mask = document.createElement('canvas')), m = mask.getContext('2d');
      mask.width = W; mask.height = H;
      const img = m.createImageData(W, H), D = img.data;
      for (let i = 0; i < t.length; i++) if (t[i] >= 0) D[4 * i + 3] = 255 * come(t[i]);
      m.putImageData(img, 0, 0);
      ctx.globalCompositeOperation = 'destination-in';
      ctx.drawImage(mask, 0, 0, W * CELL * dpr, H * CELL * dpr);
    }
    ctx.globalCompositeOperation = 'source-over';
  }

  // The words near a stretch of the tree, in its px: [x0, y0, x1, y1]. (A name that goes along its branch: wherever it may stand.
  // The words on a plate stand under the wood of their own branch, `own`: they do not keep the snow off it.)
  wordsNear(x0, x1, own = null) {
    const { k, y0, words } = this.stage.o, out = [];
    for (const c of words) if (!(c.plate && c.limb === own)) for (const [a, b] of c.free && c.free.length ? c.free : [[c.x0, c.x0]]) {
      const from = a / k - APART, to = (b + c.x1 - c.x0) / k + APART;
      if (to > x0 - PAD && from < x1 + PAD) out.push([from, (c.y0 - y0) / k - APART, to, (c.y1 - y0) / k + APART]);
    }
    return out;
  }
  // px the snow may be deep at a place, so that it keeps clear of the words.
  roomUnder(list) {
    return list.length ? (x, y) => { let v = 99; for (const b of list) { const out = Math.max(b[0] - x, x - b[2], 0); if (y > b[1] && out < BESIDE) v = Math.min(v, Math.max(0, y - b[3]) + 20 * ease(out / BESIDE)); } return v; } : null;
  }

  // The tile i as it has to be now; true when something of it was worked out anew.
  stamp() { const { layouts, at } = this.stage; return layouts + '|' + (at ? at.key + (at.crown ? '|crown' : '') : ''); }
  stale(i) { return this.shown.get(i) !== this.stamp(i); }
  show(i, now = performance.now()) {
    if (!this.stale(i)) return false;
    this.shown.set(i, this.stamp(i));
    const S = this.stage, [x0, x1] = S.tileSpan(i), seen = new Set(), size = this.size();
    for (const [key, sig] of this.pieces(i)) {
      const id = i + '|' + key, full = size + sig;
      let c = this.covers.get(id);
      seen.add(id);
      if (c && c.sig === full) continue;
      if (!c) this.covers.set(id, c = { i, key, id, canvas: null, piles: null, img: null });
      // (while the tree grows what lies there may stay for a frame or two, and there is nothing yet on what only begins to
      // grow: no frame gets long. But the snow of a limb that has another form now goes with it at once)
      const f = this.fronts.get(key), moved = c.wood && c.wood !== this.woodSig(key), waits = this.slow && !moved && (c.sig || (f && f.g) || (key === ' ' && x0 > S.tipAt(S.at, now)));
      c.sig = full;
      if (waits) this.todo.add(c); else this.lay(c, x0, x1, now);
    }
    for (const [id, c] of this.covers) if (c.i === i && !seen.has(id)) this.drop(c);
    return true;
  }
  drop(c) { if (c.canvas) c.canvas.remove(); this.covers.delete(c.id); this.todo.delete(c); }
  // The form of a check's limb. (A subagent's branch only gets longer, or it bends: frame.)
  woodSig(key) { const rec = this.stage.limbs.get(key); return rec && rec.L.form !== 'loop' ? rec.sig : ''; }
  keep(from, to) { for (const i of [...this.shown.keys()]) if (i < from || i > to) { this.shown.delete(i); for (const c of [...this.covers.values()]) if (c.i === i) this.drop(c); } }

  // Work a piece out, and draw it.
  lay(c, x0, x1, now) {
    const { dpr } = this.stage.o;
    this.todo.delete(c);
    c.full = null; c.wood = this.woodSig(c.key);
    if (c.key === ' crown') {
      const made = this.made.get(c.i), m = made && made.sig === c.sig ? made : { piles: allOf(this.crownPiles(this.stage.crownOf(), x0, x1)) };
      c.piles = m.piles; c.full = m.full; c.since = m.since;
      m.full = null;
    } else c.piles = this.piles(c.key, x0, x1, now);
    c.at = this.boxOn(c.piles, x0, x1);
    if (!c.at) { if (c.canvas) c.canvas.remove(); c.canvas = c.img = null; c.part = false; return; }
    if (!c.canvas) { c.canvas = this.make('', this.host); c.canvas.className = this.lone && c.key[0] !== ' ' && c.key !== this.lone ? 'tFaint' : ''; }
    const [x, y, w, h] = c.at, W = Math.max(1, Math.round(w * dpr)), H = Math.round(h * dpr);
    if (c.canvas.width !== W || c.canvas.height !== H) { c.canvas.width = W; c.canvas.height = H; }
    Object.assign(c.canvas.style, { left: x + 'px', top: y + 'px', width: w + 'px', height: h + 'px' });
    c.img = null;
    this.draw(c, now);
  }

  // Where the snow of some surfaces lies between x0 and x1, in whole px of the page (the browser would stretch a canvas between two): [left, top, width, height].
  boxOn(piles, x0, x1) {
    const b = boxOf(piles), { k, y0 } = this.stage.o;
    if (!b) return null;
    const left = Math.floor(Math.max(x0, b[0], 0) * k), right = Math.ceil(Math.min(x1, b[2]) * k), top = Math.floor(y0 + b[1] * k), low = Math.ceil(y0 + b[3] * k);
    return right > left && low > top ? [left, top, right - left, low - top] : null;
  }

  draw(c, now) {
    c.spots = null;
    if (!c.canvas) return;
    const { k, dpr, y0 } = this.stage.o, { width: W, height: H } = c.canvas, ctx = c.canvas.getContext('2d'), come = this.come(c.key, now);
    if (c.full) { this.reveal(c, come); c.part = !!come; if (!come) c.full = null; this.marks.lay(c, true); return; }
    if (!c.img) c.img = ctx.createImageData(W, H); else c.img.data.fill(0);
    drawSnow(c.img.data, W, H, { s: k * dpr, ox: c.at[0] * dpr, oy: (c.at[1] - y0) * dpr }, c.piles, come);
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.putImageData(c.img, 0, 0);
    c.part = !!come;
    if (!come) c.img = null;
    this.marks.lay(c, true);
  }

  // ---- the mascot in it --------------------------------------------------------------------------------------------------------------------
  // The canvases of a piece, all along the tree.
  seen(key) { return [...this.covers.values()].filter((c) => c.key === key); }
  // The snow on a piece at x, on the wood whose upper edge lies at y there: { y, h: how deep it is by now }.
  snowAt(c, x, y, now = performance.now()) {
    let best = null, near = 6, at = 0;
    for (const q of c.piles || []) { const i = Math.round(x - q.x0); if (i < 0 || i >= q.n) continue; const d = Math.abs(q.y[i] - y); if (d < near) { near = d; best = q; at = i; } }
    if (!best) return null;
    const come = this.come(c.key, now);
    return { y: best.y[at], h: best.h[at] * (come ? come(best.t[at]) : 1) };
  }
  // How high over the wood it goes there: on the snow, a little way in. (`way`: treeways.js; y: the edge of the wood.)
  under(way, x, y) {
    const now = performance.now();
    let sum = 0;
    for (const d of [-8, -4, 0, 4, 8]) { const c = this.covers.get(this.stage.tileAt(x + d) + '|' + (way || ' ')), s = c && this.snowAt(c, x + d, y, now); if (s) sum += s.h; }
    return Math.max(0, sum / 5 - SINKS);
  }
  // It lands on a limb (its key, or 'end'): snow falls off it.
  shed(part, hard) {
    const { k, y0 } = this.stage.o;
    this.marks.shed(part === 'end' ? ' crown' : part, hard, (x, y, r, late) => this.air.drop(x * k, y0 + y * k, r * k, late));
  }

  // ---- what grows -------------------------------------------------------------------------------------------------------------------------
  frame(now) {
    const S = this.stage, { at } = S;
    if (at && at.crownGrow) this.crown = { t0: at.crownGrow.t0, dur: at.crownGrow.dur, pace: S.pace };
    // (the crown's wood has just been made)
    if (S.range && (at && at.crown || null) !== this.has) { this.has = at.crown; for (let i = S.range[0]; i <= S.range[1]; i++) this.show(i, now); }
    // (also of what is out of view, so that it comes to an end)
    let on = this.crownFront(now) != null;
    for (const f of this.fronts.values()) if (this.frontOf(f, now) != null) on = true;
    const opens = S.opening.size > 0, tip = at ? S.tipAt(at, now) : 0, moved = tip !== this.tipWas;
    if (on || opens || moved || (at && at.grow)) this.moved = true;
    if (this.drawnIn !== pageTime()) { this.drawnIn = pageTime(); this.drawGrowth(now, tip, moved, opens); }
    if (this.todo.size) { if (this.may('snow')) this.work(now, performance.now() + SHARE); on = true; }
    this.growing = this.slow = on || opens || !!(at && (at.grow || at.crownGrow));
    return on;
  }
  // The snow on all that moves, as it is now.
  drawGrowth(now, tip, moved, opens) {
    const S = this.stage, { at } = S, { left, view, k } = S.o, first = S.tileAt(left / k), last = S.tileAt((left + view) / k) + 1, bent = S.order.filter((rec) => rec.grow && rec.grow.bend);
    for (const c of this.covers.values()) {
      const f = this.fronts.get(c.key), seen = c.i >= first && c.i <= last, bends = f && f.g && f.g.bend && this.bends(c, f.g.bend);
      // (with a branch that bends it goes along, and once more when the next step cuts that short: the branch lies as it will at once)
      if ((bends || c.bent) && seen) { c.bent = c.open = !!bends; this.lay(c, ...S.tileSpan(c.i), now); continue; }
      // (where the wood opens for a step, or a branch bends before it, the snow follows as often as there is time, and once more
      // when it is done)
      const open = bends || (opens && this.opens(c)) || (bent.length > 0 && this.behind(c, bent));
      if (open || c.open) { c.open = open; this.todo.add(c); }
      if (this.todo.has(c) || (!seen && f && f.g)) continue;
      if (c.key === ' ' ? (moved && this.nearTip(c, tip)) || (c.part && at.kind === 'crown') : c.key === ' crown' ? c.part || this.crown : c.part || (f && f.g)) this.draw(c, now);
    }
    this.tipWas = tip;
  }
  // What waits is worked out, one piece after the other, for as long as there is time.
  work(now, until = Infinity) { for (const c of this.todo) { this.lay(c, ...this.stage.tileSpan(c.i), now); if (performance.now() > until) return; } }
  // Whether the trunk's end has gone on within a piece.
  nearTip(c, tip) { const [x0, x1] = this.stage.tileSpan(c.i), a = Math.min(tip, this.tipWas == null ? tip : this.tipWas); return x1 > a - 2 * TIP[1] && x0 < tip; }
  // Whether a branch that bends moves within a piece.
  bends(c, bend) {
    if (c.bend !== bend) { const [x0, x1] = this.stage.tileSpan(c.i); c.bend = bend; c.moves = false; for (let x = x0 - PAD; x < x1 + PAD && !c.moves; x += 14) c.moves = Math.abs(branchY(bend.to, x) - branchY(bend.from, x)) > 0.3; }
    return c.moves;
  }
  // Whether the wood under a piece just opens for a step.
  opens(c) {
    const S = this.stage, [x0, x1] = S.tileSpan(c.i), list = c.key === ' ' ? S.tree.knots : S.limbs.has(c.key) ? S.limbs.get(c.key).L.knots : [];
    return list.some((q) => S.opening.has(q.id) && q.x > x0 - PAD && q.x < x1 + PAD);
  }
  // Whether one of some branches lies before a piece, or right beside it.
  behind(c, list) { const [x0, x1] = this.stage.tileSpan(c.i); return list.some((rec) => rec.L.key !== c.key && rec.x1 > x0 - PAD && rec.x0 < x1 + PAD); }
  finish(now) {
    this.marks.clear();
    for (const f of this.fronts.values()) f.g = null;
    this.crown = null; this.slow = false;
    this.work(now);
    for (const c of this.covers.values()) if (c.part) this.draw(c, now);
    this.moved = true;
  }

  // One limb stands out (treestage.js focus).
  focus(key) { this.lone = key; for (const c of this.covers.values()) if (c.canvas) c.canvas.classList.toggle('tFaint', !!key && c.key[0] !== ' ' && c.key !== key); }

  // ---- the trunk that comes out of the ground, once more before the edge (treestage.js drawVeil) ---------------------------------------------
  veil(ctx, woods, w) {
    const { k, dpr } = this.stage.o, C = new Columns(0, w / k + PAD), top = 130 * k, H = Math.round((top + 30 * k) * dpr), W = Math.round(w * dpr);
    for (const [wood, t] of woods) if (t >= 1) C.wood(wood.plain, 1, k);
    const c = document.createElement('canvas'), g = c.getContext('2d'), img = g.createImageData(W, H);
    c.width = W; c.height = H;
    drawSnow(img.data, W, H, { s: k * dpr, ox: 0, oy: -top * dpr }, C.tops().map((run) => pile(run, ON_WOOD)));
    g.putImageData(img, 0, 0);
    // (gone before the wood under it is: what is left of it would hang in the air)
    const fade = g.createLinearGradient(0, 0, W, 0);
    fade.addColorStop(0.45, '#000'); fade.addColorStop(0.8, 'rgba(0,0,0,0)');
    g.globalCompositeOperation = 'destination-in'; g.fillStyle = fade; g.fillRect(0, 0, W, H);
    ctx.drawImage(c, 0, -top, w, H / dpr);
  }
}
