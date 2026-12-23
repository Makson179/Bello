// The snow on the tree view in winter (treewinter.js says when): where it lies and how deep, worked out from the wood as
// treeknots.js gives it, and the light on it. For every px across, the wood is a few pieces one above the other; on the top
// of each lies snow, deep where the wood is thick and lies flat, thin and broken where it is steep. It never fills the space
// under the wood above it. Px are the tree's own; what grows has the time of the wood under it. No DOM.

import { clamp, ease } from './treemath.js';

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
export const ON_WOOD = { deep: 10.5, least: 1, thick: [0.16, 0.86], steep: [0.30, 0.86], rough: 0.38, drape: 1.5, round: 4.5, rim: 0.15, shadow: 0.62, small: 5 };
export const ON_LEAVES = { deep: 5.4, least: 1.7, thick: [0.10, 0.55], steep: [0.25, 0.7], rough: 0.13, drape: 1, round: 2.5, rim: 0, shadow: 0, patches: true, even: 2.6, small: 9 };
export const SNOW_EDGE = { deep: 4.5, least: 1.5, thick: [0, 0.3], steep: [0.2, 0.5], rough: 0, drape: 1.5, round: 3.5, rim: 0, shadow: 0, small: 0 };   // (the edge of the ground: treenight.js)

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
function soften(list, sigma) {
  const n = list.length, h = Math.ceil(2.5 * sigma), w = [], out = new Float32Array(n);
  let sum = 0;
  for (let i = -h; i <= h; i++) { w.push(Math.exp(-0.5 * (i / sigma) ** 2)); sum += w[i + h]; }
  for (let i = 0; i < n; i++) { let v = 0; for (let j = -h; j <= h; j++) v += w[j + h] * list[clamp(i + j, 0, n - 1)]; out[i] = v / sum; }
  return out;
}
const slopes = (list) => { const n = list.length, out = new Float32Array(n); for (let i = 0; i < n; i++) out[i] = (list[Math.min(n - 1, i + 1)] - list[Math.max(0, i - 1)]) / (i && i < n - 1 ? 2 : 1); return out; };

// ---- the surfaces ----------------------------------------------------------------------------------------------------------------
// The wood between x0 and x1 as columns 1 px apart: what lies in each, from where to where, since when, and whose it is (`own`:
// 1: the snow on it is drawn; 2: it goes on there, but is another piece's; 0: no snow, it only stands in the way).
export class Columns {
  constructor(x0, x1) { this.x0 = Math.floor(x0); this.n = Math.max(1, Math.ceil(x1) - this.x0 + 1); this.list = Array.from({ length: this.n }, () => null); }

  put(i, a, b, t, own) { if (i >= 0 && i < this.n) (this.list[i] || (this.list[i] = [])).push({ a, b, t, own }); }

  // A shape with corners [x, y, x, y...], each with its time.
  shape(P, T, own = 1) {
    const m = P.length / 2;
    let lo = Infinity, hi = -Infinity;
    for (let i = 0; i < m; i++) { lo = Math.min(lo, P[2 * i]); hi = Math.max(hi, P[2 * i]); }
    for (let i = Math.max(0, Math.ceil(lo - this.x0)); i <= Math.min(this.n - 1, Math.floor(hi - this.x0)); i++) {
      const x = this.x0 + i;
      let a = Infinity, b = -Infinity, t = 0;
      for (let e = 0; e < m; e++) {
        const f = (e + 1) % m, px = P[2 * e], qx = P[2 * f];
        if ((x < px && x < qx) || (x > px && x > qx)) continue;
        const k = qx === px ? 0 : (x - px) / (qx - px), y = P[2 * e + 1] + (P[2 * f + 1] - P[2 * e + 1]) * k;
        if (y < a) { a = y; t = T[e] + (T[f] - T[e]) * k; }
        if (y > b) b = y;
        if (qx === px) b = Math.max(b, P[2 * f + 1]);
      }
      if (b >= a) this.put(i, a, b, t, own);
    }
  }

  // Wood that treeknots.js has dressed; `k`: the size it is given in.
  wood(wood, own = 1, k = 1) {
    if (own) for (const part of wood.parts) for (const [x, y, u, v, r, t] of part.thin) { const w = Math.max(0.5, r) / k; this.shape([x / k, y / k - w, u / k, v / k - w, u / k, v / k + w, x / k, y / k + w], [t, t, t, t], own); }
    for (const part of wood.parts) for (const b of part.bodies) for (let i = 0; i + 1 < b.t.length; i++) this.shape([b.lx[i] / k, b.ly[i] / k, b.lx[i + 1] / k, b.ly[i + 1] / k, b.rx[i + 1] / k, b.ry[i + 1] / k, b.rx[i] / k, b.ry[i] / k], [b.t[i], b.t[i + 1], b.t[i + 1], b.t[i]], own);
    for (const h of wood.holes) this.shape(Array.from(h.pts, (v) => v / k), new Array(h.pts.length / 2).fill(0), 0);
  }
  leaves(list) {
    for (const q of list) {
      const c = Math.cos(q.a) * q.L, s = Math.sin(q.a) * q.L, w = 0.24;
      this.shape([q.x, q.y, q.x + c * 0.45 - s * w, q.y + s * 0.45 + c * w, q.x + c, q.y + s, q.x + c * 0.45 + s * w, q.y + s * 0.45 - c * w], [q.t, q.t, q.t, q.t].map((t) => t + 0.06));
    }
  }

  // The tops one can see the sky from, joined from column to column: [{x0, y, t, w: px of wood close under it, room: px up to the
  // wood above it, own}].
  tops(close = CLOSE, reach = NEAR) {
    const done = [];
    let open = [];
    for (let i = 0; i < this.n; i++) {
      const list = this.list[i], next = [];
      let cur = null, above = -Infinity;
      if (list) {
        list.sort((p, q) => p.a - q.a);
        const add = () => { if (cur.own) next.push(cur); above = cur.b; };
        for (const q of list) {
          for (const p of next) if (q.b > p.to && q.a < p.y + DEPTH) { p.w += Math.min(q.b, p.y + DEPTH) - Math.max(q.a, p.to); p.to = q.b; }
          if (cur && q.a <= cur.b + close) { if (q.b > cur.b) { if (cur.b < cur.y + DEPTH) cur.w += Math.max(0, Math.min(q.b, cur.y + DEPTH) - Math.max(q.a, cur.b)); cur.b = cur.to = q.b; } continue; }
          if (cur) add();
          cur = { y: q.a, b: q.b, to: q.b, w: Math.min(DEPTH, q.b - q.a), t: q.t, own: q.own, room: q.a - above };
        }
        if (cur) add();
      }
      const on = [];
      for (const run of open) {
        const last = run.y[run.y.length - 1];
        let best = -1, near = reach;
        next.forEach((q, j) => { const d = q && Math.abs(q.y - last); if (q && d <= near) { near = d; best = j; } });
        if (best < 0) { done.push(run); continue; }
        const q = next[best];
        next[best] = null;
        run.y.push(q.y); run.t.push(q.t); run.w.push(q.w); run.room.push(q.room); run.own.push(q.own);
        on.push(run);
      }
      for (const q of next) if (q) on.push({ x0: this.x0 + i, y: [q.y], t: [q.t], w: [q.w], room: [q.room], own: [q.own] });
      open = on;
    }
    return done.concat(open).filter((run) => run.y.length > 3 && run.own.includes(1));
  }
}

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
    if (how.patches) v *= step(0.44, 0.60, noise(x, Y, 30, 77)); else if (run.w[i] < THIN) v *= step(0.50, 0.62, noise(x, Y, 26, 91));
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

// Draw surfaces with their snow into the px of a picture (RGBA) of W by H px that shows the tree s times as large, from (ox, oy) of
// it on. `come(t)`: how much of the snow is there, 0 to 1, over wood of the time t (null: all of it).
export function drawSnow(D, W, H, { s, ox, oy }, piles, come = null) {
  const put = (p, r, g, b, a) => {
    const under = D[p + 3] / 255, all = a + under * (1 - a), k = (under * (1 - a)) / all, j = a / all;
    D[p] = r * j + D[p] * k; D[p + 1] = g * j + D[p + 1] * k; D[p + 2] = b * j + D[p + 2] * k; D[p + 3] = 255 * all;
  };
  for (const q of piles) {
    const { how, n } = q, R = how.round * s, from = Math.max(0, Math.ceil(q.x0 * s - ox - 0.5)), to = Math.min(W - 1, Math.floor((q.x0 + n - 1) * s - ox - 0.5));
    for (let X = from; X <= to; X++) {
      const u = (X + 0.5 + ox) / s - q.x0, i = Math.min(n - 2, Math.floor(u)), f = u - i;
      if (q.own && q.own[i] !== 1) continue;
      const at = (list) => list[i] + (list[i + 1] - list[i]) * f, g = come ? come(at(q.t)) : 1;
      if (g <= 0) continue;
      const h = at(q.h) * g * s, y = at(q.y) * s - oy, sy = at(q.sy), wood = at(q.w) * s;
      if (y < -40 || y - h > H + 2) continue;
      if (how.rim && h < 2 * s && wood > THIN * s) {
        // bare wood: a pale light on the edge that looks up
        const a = how.rim * g * at(q.up) ** 2 * (1 - h / (2 * s));
        for (let Y = Math.max(0, Math.floor(y - 0.5)); Y < Math.min(H, y + Math.min(2.6 * s, wood)); Y++) { const v = Y + 0.5 - y, k = a * clamp(v + 1, 0, 1) * (1 - clamp(v / (2.6 * s), 0, 1)) ** 1.5; if (k > 0.004) put(4 * (Y * W + X), PALE[0], PALE[1], PALE[2], k); }
      }
      if (h < 0.5) continue;
      const top = y - h, base = y + at(q.d) * g * s, st = sy - at(q.sh) * g, sb = sy + at(q.sd), ct = 1 / Math.hypot(1, st), cb = 1 / Math.hypot(1, sb), dark = how.shadow * Math.min(1, h / (3 * s));
      const end = Math.min(H - 1, Math.ceil(base + (dark ? Math.min(6.5 * s, wood) : 1))), soft = 1.8 * s, tx = (X + ox) / s;
      for (let Y = Math.max(0, Math.floor(top - 0.5)); Y <= end; Y++) {
        const p = 4 * (Y * W + X), dt = (Y + 0.5 - top) * ct, db = (base - Y - 0.5) * cb, a = clamp(Math.min(dt, db) + 0.5, 0, 1);
        if (dark && db < 0.5) { const v = -db / s, k = dark * (1 - a) * (1 / (1 + Math.exp((v - 2.5) * 0.85))) * (1 - clamp(v / 6.5, 0, 1) ** 3); if (k > 0.004) put(p, 0, 0, 4, k); }
        if (a <= 0) continue;
        const k = clamp(0.5 + (db - dt) / soft, 0, 1), qt = Math.min(1, Math.max(dt, 0) / R), qb = Math.min(1, Math.max(db, 0) / R);
        const gt = k * Math.min(2.4, (1 - qt) / Math.sqrt(Math.max(0.03, qt * (2 - qt)))), gb = (1 - k) * Math.min(2.4, (1 - qb) / Math.sqrt(Math.max(0.03, qb * (2 - qb))));
        const b = 2 * (((((Y + oy) / s) * 2) & (FINE - 1)) * FINE + ((tx * 2) & (FINE - 1))), gx = -gt * st * ct + gb * sb * cb + BUMPS[b], gy = gt * ct - gb * cb + BUMPS[b + 1];
        const l = 3 * Math.floor(255 * clamp(0.10 + (1.04 * (LAMP[0] * gx + LAMP[1] * gy + LAMP[2])) / Math.sqrt(1 + gx * gx + gy * gy), 0, 1));
        put(p, INK[l], INK[l + 1], INK[l + 2], a);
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
