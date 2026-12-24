// Numbers for the tree view (treelayout.js, treewood.js): a random source that gives the same numbers for the same
// name, so a run always grows the same tree, and smooth lines through a few points. No DOM.

export const STEP = 6;   // px between two points of a line of wood

// A number for a name (FNV-1a).
export function seedOf(text) {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) { h ^= text.charCodeAt(i); h = Math.imul(h, 16777619); }
  return h >>> 0;
}

// The random source of one part of the tree: u() from 0 to 1, range(a, b), n() around 0 with deviation 1 (mulberry32).
export class Rng {
  constructor(name) { this.s = typeof name === 'string' ? seedOf(name) : name >>> 0; this.spare = null; }
  u() {
    this.s = (this.s + 0x6D2B79F5) >>> 0;
    let t = this.s;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  }
  range(a, b) { return a + (b - a) * this.u(); }
  int(a, b) { return a + Math.floor((b - a) * this.u()); }   // from a up to b, b left out
  n() {
    if (this.spare != null) { const v = this.spare; this.spare = null; return v; }
    const r = Math.sqrt(-2 * Math.log(1 - this.u())), a = 2 * Math.PI * this.u();
    this.spare = r * Math.sin(a);
    return r * Math.cos(a);
  }
}

// All the work of a generator at once: what it comes to.
export function allOf(work) { for (;;) { const step = work.next(); if (step.done) return step.value; } }

export const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
export const ease = (t) => { t = clamp(t, 0, 1); return t * t * (3 - 2 * t); };
export const mix = (a, b, t) => a + (b - a) * t;

// Points about `step` px apart along a line of [x, y, z].
export function resample(P, step = STEP) {
  const n = P.length, d = new Float64Array(n);
  for (let i = 1; i < n; i++) d[i] = d[i - 1] + Math.hypot(P[i][0] - P[i - 1][0], P[i][1] - P[i - 1][1], P[i][2] - P[i - 1][2]);
  const len = d[n - 1], m = Math.max(2, Math.round(len / step) + 1), out = new Array(m);
  for (let k = 0, i = 1; k < m; k++) {
    const s = (len * k) / (m - 1);
    while (i < n - 1 && d[i] < s) i++;
    const a = P[i - 1], b = P[i], f = d[i] > d[i - 1] ? clamp((s - d[i - 1]) / (d[i] - d[i - 1]), 0, 1) : 0;
    out[k] = [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f];
  }
  return out;
}

// A smooth line through its control points (Catmull-Rom), as points about `step` px apart.
export function curve(ctrl, step = STEP) {
  const P = ctrl.map((p) => [p[0], p[1], p[2] || 0]), n = P.length;
  if (n < 2) return P;
  const at = (i) => (i < 0 ? [0, 1, 2].map((k) => 2 * P[0][k] - P[1][k]) : i >= n ? [0, 1, 2].map((k) => 2 * P[n - 1][k] - P[n - 2][k]) : P[i]);
  const out = [];
  for (let i = 0; i + 1 < n; i++) {
    const p0 = at(i - 1), p1 = P[i], p2 = P[i + 1], p3 = at(i + 2);
    const m = Math.max(4, Math.floor(Math.hypot(p2[0] - p1[0], p2[1] - p1[1], p2[2] - p1[2]) / 2));
    for (let j = 0; j < m; j++) {
      const t = j / m, t2 = t * t, t3 = t2 * t, q = [0, 0, 0];
      for (let k = 0; k < 3; k++) {
        q[k] = 0.5 * (2 * p1[k] + (p2[k] - p0[k]) * t + (2 * p0[k] - 5 * p1[k] + 4 * p2[k] - p3[k]) * t2 + (3 * p1[k] - p0[k] - 3 * p2[k] + p3[k]) * t3);
      }
      out.push(q);
    }
  }
  out.push(P[n - 1]);
  return resample(out, step);
}

// A line smoothed along its length, its ends kept.
const KERNELS = new Map();
export function smooth(P, sigma) {
  const n = P.length;
  if (n < 4 || !(sigma > 0)) return P;
  const h = Math.min(Math.floor(3 * sigma), n - 1);
  let w = KERNELS.get(sigma);
  if (!w || w.length !== 2 * h + 1) {
    w = new Float64Array(2 * h + 1);
    let sum = 0;
    for (let i = -h; i <= h; i++) sum += (w[i + h] = Math.exp(-0.5 * (i / sigma) ** 2));
    for (let i = 0; i < w.length; i++) w[i] /= sum;
    KERNELS.set(sigma, w);
  }
  const a = P[0], b = P[n - 1], out = new Array(n);
  for (let i = 0; i < n; i++) {
    let x = 0, y = 0, z = 0;
    for (let j = -h; j <= h; j++) {
      const k = i + j, f = w[j + h];
      // past an end the line goes on as its mirror image about that end
      if (k < 0) { const q = P[-k]; x += f * (2 * a[0] - q[0]); y += f * (2 * a[1] - q[1]); z += f * (2 * a[2] - q[2]); }
      else if (k >= n) { const q = P[2 * (n - 1) - k]; x += f * (2 * b[0] - q[0]); y += f * (2 * b[1] - q[1]); z += f * (2 * b[2] - q[2]); }
      else { const q = P[k]; x += f * q[0]; y += f * q[1]; z += f * q[2]; }
    }
    out[i] = [x, y, z];
  }
  return out;
}

// A limb is never a clean curve: bent a little to its sides, more towards its end. `lock` keeps its first part as it is.
export function wiggle(P, rng, amp = 4, lam = 95, lock = 0.12) {
  const n = P.length, a = rng.range(0, 6.28), b = rng.range(0, 6.28), out = new Array(n);
  for (let i = 0; i < n; i++) {
    const s = i * STEP, env = clamp((i / Math.max(1, n - 1) - lock) / 0.25, 0, 1);
    const off = amp * env * (Math.sin((2 * Math.PI * s) / lam + a) + 0.5 * Math.sin((2 * Math.PI * s) / (lam * 0.43) + b));
    const p = P[Math.max(0, i - 1)], q = P[Math.min(n - 1, i + 1)];
    const tx = q[0] - p[0], ty = q[1] - p[1], L = Math.max(Math.hypot(tx, ty), 1e-6);
    out[i] = [P[i][0] - (ty / L) * off, P[i][1] + (tx / L) * off, P[i][2]];
  }
  return out;
}
