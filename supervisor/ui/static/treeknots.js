// How the wood of the tree view parts around the steps: its fibres flow around every step as they do around a knot in
// real wood, so the trunk swells around a key step and small steps sit in it like peas in a pod. No DOM.
//
// A knot opens the wood by half a width c(a) at the place a along the wood's middle line (a = 0 at the step). A point of
// a fibre at the distance v from that line goes out to sqrt(v² + c²): right by the line to the rim of the hole, far from
// it hardly at all, and a little outside the wood not any more. A fibre that would change sides inside a hole is cut
// there, so no line ever crosses one.
//
// This is also where the raw wood of treewood.js becomes what treepaint.js draws: lines cut into runs of one brightness,
// bodies as their two edges.

import { allOf, clamp, ease } from './treemath.js';

export const LEVELS = 5;           // steps of brightness of a line
const FINE = 2.5;                  // px between two points of a line beside a knot
const POWER = 0.62;                // how blunt the ends of a hole are
const RIM = 0.55;                  // how much brighter the fibres at the rim of a hole are
const FROM = 14, TO = 60;          // px outside the wood from where the parting gets less, and where it is over

// The knot of a step of the radius r (drawn z times that size): the hole is a little wider than the step and longer than
// it is wide.
export function knotOf(r, z = 1) { const R = (r + (r > 18 ? 2.4 : r > 14 ? 2.2 : 2)) * z; return { R, L: R * (r > 14 ? 1.36 : 1.14) }; }
export const WOOD = 16;            // px of wood between the rims of two steps, at least
// The knot of a plate with words on it, w wide and h high: longer than the plate, with a level middle (`blunt`).
export function plateKnot(w, h) { return { R: h / 2 + 2.6, L: w / 2 + 17, blunt: 4 }; }
// How wide a knot opens the wood at a from -1 to 1 along it, of its R.
const wideAt = (k, a) => (1 - (k.blunt ? Math.abs(a) ** k.blunt : a * a)) ** POWER;

// The knots of one piece of wood: [{x, y, tx, ty: the way of the wood there, R, L, open: 0 to 1}], w: half the width of
// the wood.
export class Knots {
  constructor(list, w) {
    this.list = list.slice().sort((p, q) => p.x - q.x);
    this.w = w;
    this.reach = Math.max(1, ...this.list.map((k) => k.L * Math.abs(k.tx) + (w + TO) * Math.abs(k.ty))) + 5;
    this.c = 0; this.side = 0; this.rim = 0; this.px = 0; this.py = 0; this.id = -1;
  }
  first(x) { let lo = 0, hi = this.list.length; while (lo < hi) { const m = (lo + hi) >> 1; if (this.list[m].x < x) lo = m + 1; else hi = m; } return lo; }

  // Whether the piece of a line between two points comes so near to a knot that it needs more points.
  close(ax, ay, bx, by) {
    const x = (ax + bx) / 2, y = (ay + by) / 2, half = Math.hypot(bx - ax, by - ay) / 2;
    for (let i = this.first(x - this.reach - half); i < this.list.length; i++) {
      const k = this.list[i];
      if (k.x > x + this.reach + half) break;
      const dx = x - k.x, dy = y - k.y;
      if (Math.abs(dx * k.tx + dy * k.ty) < k.L + half + 2 && Math.abs(dy * k.tx - dx * k.ty) < this.w + TO + half) return true;
    }
    return false;
  }

  // Where a point goes (px, py), on which side of which knot, how wide the hole is there (c), and how near its rim it is.
  at(x, y) {
    let c = 0, v = 0, best = null;
    for (let i = this.first(x - this.reach); i < this.list.length; i++) {
      const k = this.list[i];
      if (k.x > x + this.reach) break;
      const dx = x - k.x, dy = y - k.y, a = (dx * k.tx + dy * k.ty) / k.L;
      if (a <= -1 || a >= 1 || !k.open) continue;
      const wide = k.R * k.open * wideAt(k, a);
      if (wide > c) { c = wide; v = dy * k.tx - dx * k.ty; best = k; this.id = i; }
    }
    this.px = x; this.py = y; this.c = c; this.rim = 0;
    if (!best) return;
    const far = Math.abs(v), fade = ease(clamp(1 - (far - this.w - FROM) / (TO - FROM), 0, 1)), shift = (Math.sqrt(far * far + c * c) - far) * fade;
    this.side = v < 0 ? -1 : 1;
    this.px = x - best.ty * this.side * shift; this.py = y + best.tx * this.side * shift;
    this.rim = clamp(1 - (far + shift - c - 0.3) / 1.5, 0, 1) * clamp(c / 5, 0, 1);
  }
}

// ---- lines ------------------------------------------------------------------------------------------------------------------
// The points of the line that is being cut (one at a time).
let X = new Float32Array(4096), Y = new Float32Array(4096), B = new Float32Array(4096), T = new Float32Array(4096), n = 0;
let even = false;                  // a line of the trunk: painted piece by piece, it keeps a point every EVERY px, so every piece draws it the same
const EVERY = 96;
function more() { const wider = (a) => { const b = new Float32Array(a.length * 2); b.set(a); return b; }; X = wider(X); Y = wider(Y); B = wider(B); T = wider(T); }

// Points i..j as one run: only those a smooth line needs, it stays within a third of a px of all of them.
function run(i, j, level) {
  const keep = [i];
  while (i < j) {
    let k = Math.min(j, i + 2);
    while (k < j && k - i < 10 && !(even && Math.floor(X[k] / EVERY) !== Math.floor(X[k - 1] / EVERY))) {
      const ax = X[i], ay = Y[i], dx = X[k + 1] - ax, dy = Y[k + 1] - ay, L = Math.max(Math.hypot(dx, dy), 1e-6), most = 0.36 * (1 + 0.12 * (k - i)) * L;
      let off = false;
      for (let q = i + 1; q <= k && !off; q++) off = Math.abs((X[q] - ax) * dy - (Y[q] - ay) * dx) > most;
      if (off) break;
      k++;
    }
    keep.push(k);
    i = k;
  }
  const pts = new Float32Array(keep.length * 2), t = new Float32Array(keep.length);
  for (let q = 0; q < keep.length; q++) { pts[2 * q] = X[keep[q]]; pts[2 * q + 1] = Y[keep[q]]; t[q] = T[keep[q]]; }
  return { level, pts, t };
}

function flush(runs) {
  for (let i = 0; i + 1 < n;) {
    const level = B[i] < 0 ? -1 : Math.min(LEVELS - 1, Math.floor(B[i] * LEVELS));
    let j = i + 1;
    while (j + 1 < n && (B[j] < 0 ? -1 : Math.min(LEVELS - 1, Math.floor(B[j] * LEVELS))) === level) j++;
    if (level >= 0) runs.push(run(i, j, level));
    i = j;
  }
  n = 0;
}

// A raw line {x, y, b: its brightness (below 0: behind its strand), t} cut into runs, parted by the knots.
function cut(line, knots, runs) {
  const m = line.x.length;
  n = 0; even = !line.t;
  let hole = -1, side = 0;
  const put = (x, y, b, t) => {
    if (n + 1 >= X.length) more();
    if (knots) {
      knots.at(x, y);
      if (knots.c > 0.4) {
        if (hole === knots.id && side !== knots.side) flush(runs);
        hole = knots.id; side = knots.side; x = knots.px; y = knots.py;
        if (b >= 0) b = Math.min(0.999, b * (1 + RIM * knots.rim));
      } else hole = -1;
    }
    X[n] = x; Y[n] = y; B[n] = b; T[n] = t; n++;
  };
  put(line.x[0], line.y[0], line.b[0], line.t ? line.t[0] : 0);
  for (let i = 1; i < m; i++) {
    const ax = line.x[i - 1], ay = line.y[i - 1], bx = line.x[i], by = line.y[i], a = line.b[i - 1], b = line.b[i], ta = line.t ? line.t[i - 1] : 0, tb = line.t ? line.t[i] : 0;
    if (knots && knots.close(ax, ay, bx, by)) {
      const steps = Math.ceil(Math.hypot(bx - ax, by - ay) / FINE);
      for (let j = 1; j < steps; j++) { const f = j / steps; put(ax + (bx - ax) * f, ay + (by - ay) * f, a < 0 || b < 0 ? (f < 0.5 ? a : b) : a + (b - a) * f, ta + (tb - ta) * f); }
    }
    put(bx, by, b, tb);
  }
  flush(runs);
}

// A strand's body {x, y, nx, ny, r, t} as its two edges, each going round the knots on its own side.
function edges(body, knots) {
  const out = { cx: [], cy: [], lx: [], ly: [], rx: [], ry: [], t: [] }, m = body.x.length;
  const put = (x, y, nx, ny, r, t) => {
    let lx = x + nx * r, ly = y + ny * r, rx = x - nx * r, ry = y - ny * r;
    if (knots) { knots.at(lx, ly); lx = knots.px; ly = knots.py; knots.at(rx, ry); rx = knots.px; ry = knots.py; }
    out.cx.push(x); out.cy.push(y); out.lx.push(lx); out.ly.push(ly); out.rx.push(rx); out.ry.push(ry); out.t.push(t);
  };
  put(body.x[0], body.y[0], body.nx[0], body.ny[0], body.r[0], body.t[0]);
  for (let i = 1; i < m; i++) {
    const h = i - 1;
    if (knots && knots.close(body.x[h], body.y[h], body.x[i], body.y[i])) {
      const steps = Math.ceil(Math.hypot(body.x[i] - body.x[h], body.y[i] - body.y[h]) / FINE), mid = (a, f) => a[h] + (a[i] - a[h]) * f;
      for (let j = 1; j < steps; j++) { const f = j / steps; put(mid(body.x, f), mid(body.y, f), mid(body.nx, f), mid(body.ny, f), mid(body.r, f), mid(body.t, f)); }
    }
    put(body.x[i], body.y[i], body.nx[i], body.ny[i], body.r[i], body.t[i]);
  }
  return out;
}

// The hole itself: its outline, a hair inside the fibres at its rim.
function holeOf(k) {
  const pts = [], R = k.R * k.open - 0.5;
  if (R <= 0.5) return null;
  for (const side of [-1, 1]) {
    for (let i = 0; i <= 18; i++) {
      const a = Math.cos((Math.PI * i) / 18) * side, c = R * wideAt(k, a), s = a * (k.L - 0.4);
      pts.push(k.x + k.tx * s - k.ty * c * side, k.y + k.ty * s + k.tx * c * side);
    }
  }
  return { x: k.x, y: k.y, tx: k.tx, ty: k.ty, R, L: k.L, pts };
}

// Raw wood ready to be drawn, parted by the knots (null: there are none in it).
export function dress(wood, knots = null) { return allOf(dressing(wood, knots)); }
// The same one strand after another, for wood that is a lot of work: it can go on in the next frame after each.
export function* dressing(wood, knots = null) {
  const K = knots && knots.list.length ? knots : null, parts = [];
  for (const p of wood.parts) {
    const runs = [];
    for (const line of p.lines) cut(line, K, runs);
    parts.push({ color: p.color, bodies: p.bodies.map((b) => edges(b, K)), runs, thin: p.thin || [] });
    yield;
  }
  const aside = (list) => (K ? list.map((q) => { K.at(q.x, q.y); return K.c ? { ...q, x: K.px, y: K.py } : q; }) : list);
  return { parts, back: aside(wood.back), front: aside(wood.front), glows: wood.glows, whole: wood.whole, holes: K ? K.list.map(holeOf).filter(Boolean) : [] };
}
