// The snow on the tree view in winter (treewinter.js says when): where it lies and how deep, worked out from the wood as
// treeknots.js gives it, and the light on it. For every px across, the wood is a few pieces one above the other; on the top
// of each lies snow, deep where the wood is thick and lies flat, thin and broken where it is steep. It never fills the space
// under the wood above it. Px are the tree's own; what grows has the time of the wood under it. No DOM.

import { allOf, clamp, ease } from './treemath.js';

const CLOSE = 3.5;                 // px between two strands that the snow lies across as if there were none
const NEAR = 3.4;                  // px a surface may rise or fall from one px across to the next
const DEPTH = 9;                   // px under a top that count for how much wood is there
const THIN = 2.6;                  // px: on wood thinner than this snow lies only here and there
const LEAST = 0.5;                 // px: less is no snow
const LAMP = [0.36, 0.70, 0.62];   // the light: from the left, from above, from before the tree
const SHADES = [[0.27, 0.37, 0.55], [0.56, 0.68, 0.84], [0.86, 0.92, 0.985], [1, 1, 1]];   // the snow from its shade to its light
export const COLD = [0.828, 0.869, 0.92];                                                  // what the night leaves of it
const PALE = [204, 230, 255];      // the light on the edges of bare wood

// How the snow lies on wood and on leaves. deep: px at most; least: on thin wood; thick: how much wood is under it where it is
// least and most deep; steep: from how flat on (the cosine of its slope) some of it holds, and all of it; rough: how much
// steep wood breaks it; drape: px it hangs over the edge; round: px of its rim that are round; small: a patch of fewer px² falls off.
export const ON_WOOD = { deep: 10.5, least: 1, thick: [0.16, 0.86], steep: [0.30, 0.86], rough: 0.38, drape: 1.5, round: 4.5, rim: 0.15, shadow: 0.62, small: 5, twigs: [0.56, 0.67] };
export const ON_LEAVES = { deep: 6.2, least: 2.5, thick: [0.10, 0.55], steep: [0.25, 0.7], rough: 0.13, drape: 1.1, round: 2.8, rim: 0, shadow: 0.2, big: 0.4, patches: [19, 0.47, 0.60], even: 3, small: 12 };
// (in the crown the leaves lie close: many small caps, a few large ones, and hardly any on the twigs)
export const ON_CROWN = { ...ON_LEAVES, deep: 7.4, least: 3.4, drape: 1.4, round: 3.2, shadow: 0.42, even: 3.6, patches: [16, 0.53, 0.63], big: 0.8, small: 16 };
export const ON_BOUGHS = { ...ON_WOOD, twigs: [0.63, 0.73] };
export const SNOW_EDGE = { deep: 4.5, least: 1.5, thick: [0, 0.3], steep: [0.2, 0.5], rough: 0, drape: 1.5, round: 3.5, rim: 0, shadow: 0, small: 0, twigs: [0.50, 0.62] };   // (the edge of the ground: treenight.js)

// ---- noise -------------------------------------------------------------------------------------------------------------------
function dice(x, y, seed) {
  let h = Math.imul(x, 374761393) ^ Math.imul(y, 668265263) ^ Math.imul(seed, 1442695041);
  h = Math.imul(h ^ (h >>> 13), 1274126177);
  return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
}
function lattice(x, y, seed) {
  const i = Math.floor(x), j = Math.floor(y), u = ease(x - i), v = ease(y - j), a = dice(i, j, seed), b = dice(i + 1, j, seed), c = dice(i, j + 1, seed), d = dice(i + 1, j + 1, seed);
  return a + (b - a) * u + (c - a + (a - b - c + d) * u) * v;
}
// From 0 to 1, in lumps about `cell` px wide: the same for the same place in every run.
export function noise(x, y, cell, seed) { return (lattice(x / cell, y / cell, seed) + 0.5 * lattice((2 * x) / cell, (2 * y) / cell, seed + 1) + 0.25 * lattice((4 * x) / cell, (4 * y) / cell, seed + 2)) / 1.75; }

const step = (a, b, x) => ease((x - a) / (b - a));
const bells = new Map();
function bell(sigma) {
  if (!bells.has(sigma)) { const h = Math.ceil(2.5 * sigma), w = Float64Array.from({ length: 2 * h + 1 }, (_, i) => Math.exp(-0.5 * ((i - h) / sigma) ** 2)), sum = w.reduce((a, b) => a + b); bells.set(sigma, w.map((v) => v / sum)); }
  return bells.get(sigma);
}
function soften(list, sigma) {
  const n = list.length, w = bell(sigma), h = (w.length - 1) / 2, out = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    let v = 0;
    for (let j = 0, q = i - h; j <= 2 * h; j++, q++) v += w[j] * list[q < 0 ? 0 : q >= n ? n - 1 : q];
    out[i] = v;
  }
  return out;
}
const slopes = (list) => { const n = list.length, out = new Float32Array(n); for (let i = 0; i < n; i++) out[i] = (list[Math.min(n - 1, i + 1)] - list[Math.max(0, i - 1)]) / (i && i < n - 1 ? 2 : 1); return out; };

// ---- the surfaces ----------------------------------------------------------------------------------------------------------------
// Room for what lies in the columns, used over and over: this is worked out anew at every frame while wood opens or bends.
class Room {
  constructor() { this.size = 0; this.grow(8192); }
  grow(n) { for (const [k, List] of [['a', Float32Array], ['b', Float32Array], ['t', Float32Array], ['own', Uint8Array], ['next', Int32Array]]) { const list = new List(n); if (this.size) list.set(this[k]); this[k] = list; } this.size = n; }
}
const rooms = [];

// The wood between x0 and x1 as columns 1 px apart: what lies in each, from where to where, since when, and whose it is (`own`:
// 1: the snow on it is drawn; 2: it goes on there, but is another piece's; 0: no snow, it only stands in the way). What is
// not between y0 and y1 is left out. To be used once: `tops` gives its room back.
export class Columns {
  constructor(x0, x1, y0 = -Infinity, y1 = Infinity) {
    this.x0 = Math.floor(x0); this.n = Math.max(1, Math.ceil(x1) - this.x0 + 1); this.y0 = y0; this.y1 = y1;
    this.room = rooms.pop() || new Room(); this.used = 0; this.last = new Int32Array(this.n).fill(-1);
  }

  put(i, a, b, t, own) {
    if (i < 0 || i >= this.n || b < this.y0 || a > this.y1) return;
    const { room } = this, j = this.used++;
    if (j >= room.size) room.grow(2 * room.size);
    room.a[j] = a; room.b[j] = b; room.t[j] = t; room.own[j] = own; room.next[j] = this.last[i]; this.last[i] = j;
  }

  // A shape with corners [x, y, x, y...], each with its time.
  shape(P, T, own = 1, m = P.length / 2) {
    let lo = Infinity, hi = -Infinity;
    for (let i = 0; i < m; i++) { const x = P[2 * i]; if (x < lo) lo = x; if (x > hi) hi = x; }
    const to = Math.min(this.n - 1, Math.floor(hi - this.x0));
    for (let i = Math.max(0, Math.ceil(lo - this.x0)); i <= to; i++) {
      const x = this.x0 + i;
      let a = Infinity, b = -Infinity, t = 0;
      for (let e = 0; e < m; e++) {
        const f = e + 1 < m ? e + 1 : 0, px = P[2 * e], qx = P[2 * f];
        if ((x < px && x < qx) || (x > px && x > qx)) continue;
        const k = qx === px ? 0 : (x - px) / (qx - px), y = P[2 * e + 1] + (P[2 * f + 1] - P[2 * e + 1]) * k;
        if (y < a) { a = y; t = T[e] + (T[f] - T[e]) * k; }
        if (y > b) b = y;
        if (qx === px && P[2 * f + 1] > b) b = P[2 * f + 1];
      }
      if (b >= a) this.put(i, a, b, t, own);
    }
  }
  quad(ax, ay, bx, by, cx, cy, dx, dy, t, u, own) {
    P4[0] = ax; P4[1] = ay; P4[2] = bx; P4[3] = by; P4[4] = cx; P4[5] = cy; P4[6] = dx; P4[7] = dy;
    T4[0] = T4[3] = t; T4[1] = T4[2] = u;
    this.shape(P4, T4, own, 4);
  }

  // Wood that treeknots.js has dressed; `k`: the size it is given in.
  wood(wood, own = 1, k = 1) {
    for (const part of wood.parts) this.part(part, own, k);
    this.holes(wood.holes, k);
  }
  part(part, own = 1, k = 1) {
    const x0 = this.x0 * k - 1, x1 = (this.x0 + this.n) * k + 1, y0 = this.y0 * k, y1 = this.y1 * k;
    if (own) for (const [x, y, u, v, r, t] of part.thin) {
      if ((x < x0 && u < x0) || (x > x1 && u > x1) || (y < y0 - 3 && v < y0 - 3) || (y > y1 + 3 && v > y1 + 3)) continue;
      const w = Math.max(0.5, r) / k;
      this.quad(x / k, y / k - w, u / k, v / k - w, u / k, v / k + w, x / k, y / k + w, t, t, own);
    }
    for (const { lx, ly, rx, ry, t } of part.bodies) for (let i = 0; i + 1 < t.length; i++) {
      if ((lx[i] < x0 && lx[i + 1] < x0 && rx[i] < x0 && rx[i + 1] < x0) || (lx[i] > x1 && lx[i + 1] > x1 && rx[i] > x1 && rx[i + 1] > x1)) continue;
      if ((ly[i] < y0 && ly[i + 1] < y0 && ry[i] < y0 && ry[i + 1] < y0) || (ly[i] > y1 && ly[i + 1] > y1 && ry[i] > y1 && ry[i + 1] > y1)) continue;
      this.quad(lx[i] / k, ly[i] / k, lx[i + 1] / k, ly[i + 1] / k, rx[i + 1] / k, ry[i + 1] / k, rx[i] / k, ry[i] / k, t[i], t[i + 1], own);
    }
  }
  holes(list, k = 1) { for (const h of list) this.shape(Array.from(h.pts, (v) => v / k), new Array(h.pts.length / 2).fill(0), 0); }
  leaves(list) {
    const x0 = this.x0 - 12, x1 = this.x0 + this.n + 12;
    for (const q of list) {
      if (q.x < x0 || q.x > x1) continue;
      const c = Math.cos(q.a) * q.L, s = Math.sin(q.a) * q.L, w = 0.24, t = q.t + 0.06;
      this.quad(q.x, q.y, q.x + c * 0.45 - s * w, q.y + s * 0.45 + c * w, q.x + c, q.y + s, q.x + c * 0.45 + s * w, q.y + s * 0.45 - c * w, t, t, 1);
    }
  }

  // The tops one can see the sky from, joined from column to column: [{x0, y, t, w: px of wood close under it, room: px up to the
  // wood above it, own}].
  tops(close, reach) { return allOf(this.topping(close, reach)); }
  // The same column after column: it can go on in the next frame after some of them.
  *topping(close = CLOSE, reach = NEAR) {
    const done = [], list = [], { a: A, b: B, t: T, own: OWN, next: NEXT } = this.room;
    let open = [];
    for (let i = 0; i < this.n; i++) {
      if (i % 40 === 39) yield;
      const next = [];
      let cur = null, above = -Infinity;
      // from the top down
      list.length = 0;
      for (let j = this.last[i]; j >= 0; j = NEXT[j]) { let q = list.length; while (q > 0 && A[list[q - 1]] >= A[j]) { list[q] = list[q - 1]; q--; } list[q] = j; }
      for (const j of list) {
        const a = A[j], b = B[j];
        for (const p of next) if (b > p.to && a < p.y + DEPTH) { p.w += Math.min(b, p.y + DEPTH) - Math.max(a, p.to); p.to = b; }
        if (cur && a <= cur.b + close) { if (b > cur.b) { if (cur.b < cur.y + DEPTH) cur.w += Math.max(0, Math.min(b, cur.y + DEPTH) - Math.max(a, cur.b)); cur.b = cur.to = b; } continue; }
        if (cur) { if (cur.own) next.push(cur); above = cur.b; }
        cur = { y: a, b, to: b, w: Math.min(DEPTH, b - a), t: T[j], own: OWN[j], room: a - above };
      }
      if (cur && cur.own) next.push(cur);
      const on = [];
      for (const run of open) {
        const last = run.y[run.y.length - 1];
        let best = -1, near = reach;
        for (let j = 0; j < next.length; j++) { const q = next[j], d = q ? Math.abs(q.y - last) : Infinity; if (d <= near) { near = d; best = j; } }
        if (best < 0) { done.push(run); continue; }
        const q = next[best];
        next[best] = null;
        run.y.push(q.y); run.t.push(q.t); run.w.push(q.w); run.room.push(q.room); run.own.push(q.own);
        on.push(run);
      }
      for (const q of next) if (q) on.push({ x0: this.x0 + i, y: [q.y], t: [q.t], w: [q.w], room: [q.room], own: [q.own] });
      open = on;
    }
    rooms.push(this.room);
    this.room = null;
    return done.concat(open).filter((run) => run.y.length > 3 && run.own.includes(1));
  }
}
const P4 = new Float64Array(8), T4 = new Float64Array(4);

// ---- how deep it is ------------------------------------------------------------------------------------------------------------------
// One surface with its snow: {x0, n, y, h: how deep, d: how far it hangs over, t, and the slopes}. `held(x, y)`: how much of it may
// lie there, 0 to 1; `most(x, y)`: px it may be deep; `ends`: whether it goes on at its left and its right end in another piece.
export function pile(run, how, { held = null, most = null, ends = [false, false] } = {}) {
  const n = run.y.length, y = soften(run.y, how.even || 1.2), even = soften(run.y, 3), under = soften(run.w, 2.5), sy = slopes(even), h = new Float32Array(n), d = new Float32Array(n), up = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    const x = run.x0 + i, Y = y[i], u = up[i] = 1 / Math.hypot(1, sy[i]);
    const thick = 1 / (1 + Math.exp((-1.7 * (2 * under[i] - 7)) / 7)) - 0.10, fine = noise(x, Y, 7.5, 5);
    let v = (how.least + (how.deep - how.least) * step(how.thick[0], how.thick[1], thick)) * step(how.steep[0], how.steep[1], u) * (0.42 + 0.62 * noise(x, Y, 23, 4) + 0.8 * (fine - 0.5));
    v *= step(-0.05, 0.10, noise(x, Y, 35, 13) - how.rough * step(0.96, 0.62, u));
    if (how.patches) { const [cell, from, all] = how.patches, big = how.big ? step(0.60, 0.70, noise(x, Y, 40, 51)) : 0; v *= Math.max(step(from, all, noise(x, Y, cell, 77)), big) * (1 + how.big * big); }
    else if (run.w[i] < THIN) v *= step(...how.twigs, noise(x, Y, 26, 91));
    if (held) v *= held(x, Y);
    if (most) v *= Math.min(1, most(x, Y) / how.deep);
    h[i] = Math.max(0, Math.min(v, 0.55 * run.room[i] - 1));
    d[i] = Math.min(how.drape, fine * 1.6 * how.drape + 0.1);
  }
  // where it ends, its end is round
  for (let i = 0; i < n;) {
    if (h[i] < LEAST) { h[i++] = 0; continue; }
    let j = i;
    while (j < n && h[j] >= LEAST) j++;
    const left = i > 0 || !ends[0], right = j < n || !ends[1];
    let area = 0;
    for (let q = i; q < j; q++) area += h[q];
    for (let q = i; q < j; q++) {
      const r = clamp(h[q] * 1.1, 2.2, 7), e = Math.min(left ? q - i + 0.5 : Infinity, right ? j - q - 0.5 : Infinity);
      if (area < how.small && left && right) h[q] = 0; else if (e < r) { const f = Math.sqrt(1 - (1 - e / r) ** 2); h[q] *= f; d[q] *= f; }
    }
    i = j;
  }
  const H = soften(h, 0.7);
  for (let i = 0; i < n; i++) if (!h[i]) H[i] = 0;
  return { x0: run.x0, n, y, h: H, d, t: Float32Array.from(run.t), w: Float32Array.from(run.w), own: run.own || null, up, sy, sh: slopes(H), sd: slopes(d), how };
}

// ---- its light -----------------------------------------------------------------------------------------------------------------------------
const INK = new Uint8ClampedArray(256 * 3);
for (let i = 0; i < 256; i++) { const s = (i / 255) * 2.999, k = Math.floor(s), f = s - k; for (let c = 0; c < 3; c++) INK[3 * i + c] = 255 * COLD[c] * (SHADES[k][c] * (1 - f) + SHADES[k + 1][c] * f); }
// The unevenness of its surface: a slope across and one down for each half px, over and over.
const FINE = 128, BUMPS = new Float32Array(FINE * FINE * 2);
{
  const cells = 14, wrap = (v) => ((v % cells) + cells) % cells, at = (x, y) => {
    const i = Math.floor(x), j = Math.floor(y), u = ease(x - i), v = ease(y - j), q = (a, b) => dice(wrap(a), wrap(b), 31);
    return (q(i, j) * (1 - u) + q(i + 1, j) * u) * (1 - v) + (q(i, j + 1) * (1 - u) + q(i + 1, j + 1) * u) * v;
  }, k = cells / FINE;
  for (let j = 0; j < FINE; j++) for (let i = 0; i < FINE; i++) { BUMPS[2 * (j * FINE + i)] = (at((i + 1) * k, j * k) - at((i - 1) * k, j * k)) * 1.15; BUMPS[2 * (j * FINE + i) + 1] = (at(i * k, (j + 1) * k) - at(i * k, (j - 1) * k)) * 1.15; }
}

// A colour over what is there.
function over(D, p, r, g, b, a) {
  if (!D[p + 3] || a >= 1) { D[p] = r; D[p + 1] = g; D[p + 2] = b; D[p + 3] = 255 * a; return; }
  const all = a + (D[p + 3] / 255) * (1 - a), j = a / all, k = 1 - j;
  D[p] = r * j + D[p] * k; D[p + 1] = g * j + D[p + 1] * k; D[p + 2] = b * j + D[p + 2] * k; D[p + 3] = 255 * all;
}
const mix = (list, i, f) => list[i] + (list[i + 1] - list[i]) * f;
// Light on a round rim, q of its width in: how much of the slope across is left there.
const RIM = new Float64Array(1025);
for (let i = 0; i <= 1024; i++) { const q = i / 1024; RIM[i] = Math.min(2.4, (1 - q) / Math.sqrt(Math.max(0.03, q * (2 - q)))); }

// Draw surfaces with their snow into the px of a picture (RGBA) of W by H px that shows the tree s times as large, from (ox, oy) of
// it on. `come(t)`: how much of the snow is there, 0 to 1, over wood of the time t (null: all of it).
export function drawSnow(D, W, H, { s, ox, oy }, piles, come = null) {
  for (const q of piles) {
    const { how, n } = q, R = 1024 / (how.round * s), from = Math.max(0, Math.ceil(q.x0 * s - ox - 0.5)), to = Math.min(W - 1, Math.floor((q.x0 + n - 1) * s - ox - 0.5)), edge = 2.6 * s, soft = 1.8 * s;
    for (let X = from; X <= to; X++) {
      const u = (X + 0.5 + ox) / s - q.x0, i = Math.min(n - 2, Math.floor(u)), f = u - i;
      if (q.own && q.own[i] !== 1) continue;
      const g = come ? come(mix(q.t, i, f)) : 1;
      if (g <= 0) continue;
      const h = mix(q.h, i, f) * g * s, y = mix(q.y, i, f) * s - oy, wood = mix(q.w, i, f) * s;
      if (y < -40 || y - h > H + 2) continue;
      if (how.rim && h < 2 * s && wood > THIN * s) {
        // bare wood: a pale light on the edge that looks up
        const a = how.rim * g * mix(q.up, i, f) ** 2 * (1 - h / (2 * s)), low = Math.min(H, y + Math.min(edge, wood));
        for (let Y = Math.max(0, Math.floor(y - 0.5)); Y < low; Y++) {
          const v = Y + 0.5 - y, e = v <= 0 ? 1 : v >= edge ? 0 : 1 - v / edge, k = a * (v >= 0 ? 1 : v <= -1 ? 0 : v + 1) * e * Math.sqrt(e);
          if (k > 0.004) over(D, 4 * (Y * W + X), PALE[0], PALE[1], PALE[2], k);
        }
      }
      if (h < 0.5) continue;
      const sy = mix(q.sy, i, f), top = y - h, base = y + mix(q.d, i, f) * g * s, st = sy - mix(q.sh, i, f) * g, sb = sy + mix(q.sd, i, f), ct = 1 / Math.sqrt(1 + st * st), cb = 1 / Math.sqrt(1 + sb * sb), dark = how.shadow * Math.min(1, h / (3 * s));
      const end = Math.min(H - 1, Math.ceil(base + (dark ? Math.min(6.5 * s, wood) : 1))), bx = ((X + ox) / s * 2) & (FINE - 1);
      for (let Y = Math.max(0, Math.floor(top - 0.5)), p = 4 * (Y * W + X); Y <= end; Y++, p += 4 * W) {
        const dt = (Y + 0.5 - top) * ct, db = (base - Y - 0.5) * cb, near = (dt < db ? dt : db) + 0.5, a = near <= 0 ? 0 : near >= 1 ? 1 : near;
        if (dark && db < 0.5) { const v = -db / s, w = v <= 0 ? 0 : v >= 6.5 ? 1 : v / 6.5, k = dark * (1 - a) * (1 - w * w * w) / (1 + Math.exp((v - 2.5) * 0.85)); if (k > 0.004) over(D, p, 0, 0, 4, k); }
        if (a <= 0) continue;
        const e = 0.5 + (db - dt) / soft, k = e <= 0 ? 0 : e >= 1 ? 1 : e, qt = dt * R, qb = db * R;
        const gt = k && k * RIM[qt >= 1024 ? 1024 : qt <= 0 ? 0 : qt | 0], gb = (1 - k) * RIM[qb >= 1024 ? 1024 : qb <= 0 ? 0 : qb | 0];
        const b = 2 * (((((Y + oy) / s * 2) & (FINE - 1)) * FINE) + bx), gx = gb * sb * cb - gt * st * ct + BUMPS[b], gy = gt * ct - gb * cb + BUMPS[b + 1];
        const lit = 0.10 + (1.04 * (LAMP[0] * gx + LAMP[1] * gy + LAMP[2])) / Math.sqrt(1 + gx * gx + gy * gy), l = 3 * ((255 * (lit <= 0 ? 0 : lit >= 1 ? 1 : lit)) | 0);
        over(D, p, INK[l], INK[l + 1], INK[l + 2], a);
      }
    }
  }
}

// The box around surfaces and their snow, in the tree's px: [x0, y0, x1, y1]; null when there are none.
export function boxOf(piles) {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const q of piles) {
    for (let i = 0; i < q.n; i++) {
      if (q.own && q.own[i] !== 1) continue;
      x0 = Math.min(x0, q.x0 + i); x1 = Math.max(x1, q.x0 + i + 1); y0 = Math.min(y0, q.y[i] - q.h[i]); y1 = Math.max(y1, q.y[i]);
    }
  }
  return x1 > x0 ? [x0 - 1, y0 - 2, x1 + 1, y1 + 9] : null;
}
