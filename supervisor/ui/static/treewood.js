// The wood and the leaves of the tree view, made from the lines treelayout.js gives, as raw wood: treeknots.js parts it
// around the steps, treepaint.js draws it. No DOM.
//
// The tree is built the way a real one is: strands lie side by side in the trunk, a limb holds a few of them and loses
// them one after another, twigs grow from a strand towards the places where its leaves should be (space colonization:
// Runions, Lane and Prusinkiewicz, 2007), and roots branch the same way under the ground. A strand is a dark body with
// fine lines (fibres) running along its surface; where a line faces the light, up and to the left, it is bright.
//
// Everything is worked out in three dimensions (x right, y down, z towards the viewer) from random sources named after
// the part of the tree, so the same run always grows the same tree. Every point of a strand has a time: 0 where it
// begins, 1 where a limb has reached its end step, 2 when the last leaf is out. A part that grows is drawn up to a time.

import { Rng, STEP, clamp, curve, ease, resample, smooth, wiggle } from './treemath.js';
import { axisAt, coreAt } from './treeform.js';

const LIGHT = [-0.4488, -0.6982, 0.5586];
const DENSITY = 0.64;              // lines for each px around a strand
const TWIST = 0.010;               // how fast a line winds round its strand, for each px along it
const HIDDEN = -0.25;              // a line further round than this is behind its strand
const CORE = 16;                   // strands in the trunk
const CORE_Q = 0.70;               // how far from the trunk's middle they lie, of its half width
const PACK = 4.93;                 // the trunk's half width over a strand's radius: 16 strands side by side

// ---- twigs -------------------------------------------------------------------------------------------------------
// Points inside a leaf clump {x, y, z, rx, ry, rz}, denser towards its surface, where the light is.
function scatter(c, rng, spacing) {
  const n = Math.floor((4.19 * c.rx * c.ry * c.rz) / spacing ** 3), out = new Float64Array(n * 3);
  const k = [rng.range(0, 6.28), rng.range(0, 6.28), rng.range(0, 6.28)];
  for (let i = 0; i < n; i++) {
    let x = rng.n(), y = rng.n(), z = rng.n();
    const L = Math.hypot(x, y, z) || 1;
    x /= L; y /= L; z /= L;
    // an uneven surface, so a clump never reads as an ellipse
    const a = Math.atan2(y, x);
    const r = rng.u() ** (1 / 4.2) * (1 + 0.16 * Math.sin(3 * a + k[0]) + 0.11 * Math.sin(5 * a + k[1]) + 0.07 * Math.sin(9 * a + k[2]));
    out[3 * i] = c.x + x * r * c.rx; out[3 * i + 1] = c.y + y * r * c.ry; out[3 * i + 2] = c.z + z * r * c.rz;
  }
  return out;
}

// Space colonization from the nodes `from`..`to` of a strand towards the points: the new nodes, each with the node it
// grew from. Every point pulls its nearest node; a node grows one step towards the points that pull it.
function grow(st, from, to, attr, rng, { di = 58, dk = 8.5, pull = [0.2, 0], jitter = 0.12 } = {}) {
  const X = [], Y = [], Z = [], par = [];
  for (let i = from; i < to; i++) { X.push(st.x[i]); Y.push(st.y[i]); Z.push(st.z[i]); par.push(-1); }
  const seeds = X.length, kids = new Map();
  let A = attr.length / 3;
  const near = new Int32Array(A), dist = new Float64Array(A).fill(Infinity), P = Float64Array.from(attr);
  const look = (first) => {
    for (let a = 0; a < A; a++) {
      const x = P[3 * a], y = P[3 * a + 1], z = P[3 * a + 2];
      for (let i = first; i < X.length; i++) {
        const d = (x - X[i]) ** 2 + (y - Y[i]) ** 2 + (z - Z[i]) ** 2;
        if (d < dist[a]) { dist[a] = d; near[a] = i; }
      }
    }
  };
  look(0);
  for (let round = 0; round < 160 && A; round++) {
    const sums = new Map();
    for (let a = 0; a < A; a++) {
      if (dist[a] >= di * di) continue;
      const i = near[a], L = Math.max(Math.sqrt(dist[a]), 1e-6);
      let s = sums.get(i);
      if (!s) sums.set(i, s = [0, 0, 0]);
      s[0] += (P[3 * a] - X[i]) / L; s[1] += (P[3 * a + 1] - Y[i]) / L; s[2] += (P[3 * a + 2] - Z[i]) / L;
    }
    if (!sums.size) break;
    const before = X.length;
    for (const [i, s] of sums) {
      let L = Math.hypot(s[0], s[1], s[2]);
      if (L < 1e-6) { s[0] = rng.n(); s[1] = rng.n(); s[2] = rng.n(); L = Math.hypot(s[0], s[1], s[2]); }
      const v = [s[0] / L + pull[0] + rng.n() * jitter, s[1] / L + pull[1] + rng.n() * jitter, s[2] / L + rng.n() * jitter];
      L = Math.hypot(v[0], v[1], v[2]) || 1;
      const x = X[i] + (v[0] / L) * STEP, y = Y[i] + (v[1] / L) * STEP, z = Z[i] + (v[2] / L) * STEP;
      const own = kids.get(i) || [];
      if (own.some((c) => Math.hypot(x - X[c], y - Y[c], z - Z[c]) < STEP * 0.45)) continue;
      own.push(X.length);
      kids.set(i, own);
      X.push(x); Y.push(y); Z.push(z); par.push(i);
    }
    if (X.length === before) break;
    look(before);
    let kept = 0;  // a point that a node has come close to is reached: it pulls no more
    for (let a = 0; a < A; a++) {
      if (dist[a] <= dk * dk) continue;
      if (kept !== a) { P[3 * kept] = P[3 * a]; P[3 * kept + 1] = P[3 * a + 1]; P[3 * kept + 2] = P[3 * a + 2]; near[kept] = near[a]; dist[kept] = dist[a]; }
      kept++;
    }
    A = kept;
  }
  return { X, Y, Z, par, seeds };
}

// ---- a strand ----------------------------------------------------------------------------------------------------
// Its nodes lie about STEP apart from the trunk outwards: `main` of them on its own line, the rest on its twigs, each
// with its radius, the node it grew from and its time.
class Strand {
  constructor(path, radii) {
    const n = this.main = path.length;
    this.x = path.map((p) => p[0]); this.y = path.map((p) => p[1]); this.z = path.map((p) => p[2]);
    this.r = Array.from(radii);
    this.par = Array.from({ length: n }, (_, i) => i - 1);
    this.t = new Array(n).fill(0);
    this.arc = new Float64Array(n);
    for (let i = 1; i < n; i++) this.arc[i] = this.arc[i - 1] + Math.hypot(this.x[i] - this.x[i - 1], this.y[i] - this.y[i - 1], this.z[i] - this.z[i - 1]);
    this.side = null;    // [ny, nz, weight] of the trunk's own surface at each node, where the strand lies in it
    this.tips = [];
  }

  // Twigs from its nodes `from`..`to` (all of them by default) towards the points.
  twigs(from, to, attr, rng, opts, thick = 0.56) {
    const g = grow(this, from, to, attr, rng, opts), base = this.x.length, m = g.seeds;
    const count = new Int32Array(g.X.length), last = new Uint8Array(g.X.length).fill(1);
    for (let i = m; i < g.X.length; i++) if (g.par[i] >= m) last[g.par[i]] = 0;
    for (let i = m; i < g.X.length; i++) if (last[i]) for (let k = i; k >= m; k = g.par[k]) count[k]++;
    for (let i = m; i < g.X.length; i++) {
      const p = g.par[i] < m ? g.par[i] + from : g.par[i] - m + base;
      this.x.push(g.X[i]); this.y.push(g.Y[i]); this.z.push(g.Z[i]); this.par.push(p);
      this.r.push(Math.min(thick * count[i] ** 0.52, this.r[p] * 0.9));  // a twig is never thicker than what it grows from
      this.t.push(0);
      if (last[i]) this.tips.push(base + i - m);
    }
  }

  // The wood of its twigs as short pieces [x, y, x, y, half its width, time]: what the snow lies on (treewinter.js).
  thin() { const out = []; for (let i = this.main; i < this.x.length; i++) { const p = this.par[i]; out.push([this.x[p], this.y[p], this.x[i], this.y[i], this.r[i], this.t[i]]); } return out; }

  // The nodes of a twig, from where it leaves the strand's own line to its tip.
  twig(tip) {
    const out = [];
    let i = tip;
    while (i >= this.main) { out.push(i); i = this.par[i]; }
    return { at: i, nodes: out.reverse() };
  }

  // The lines on its surface: one pass from its end to its beginning. Every twig brings a line that goes on down the strand; where the strand gets thicker there is room for more, where a line too many comes it
  // sinks into the bark. `slots`: {at, phi: []} the lines that stand in the trunk at node `at`, which these go on as.
  fibres(rng, { sigma = 2.6, dir = 1, dim = null, slots = null } = {}) {
    const n = this.main, starts = new Map();
    for (const tip of this.tips) {
      const w = this.twig(tip);
      if (!starts.has(w.at)) starts.set(w.at, []);
      starts.get(w.at).push(w.nodes);
    }
    const want = (k) => Math.max(2, Math.round(DENSITY * Math.PI * this.r[k]));
    const active = [], done = [];
    const drop = (k) => { const f = active.splice(rng.int(0, active.length), 1)[0]; f.lo = k; done.push(f); };
    let g = 0;
    for (let k = n - 1; k >= 0; k--) {
      for (const nodes of starts.get(k) || []) active.push({ up: nodes, hi: k, lo: 0, phi: rng.range(0, 6.283) });
      const most = slots && k <= slots.at ? slots.phi.length : want(k);
      while (active.length < most) active.push({ up: [], hi: Math.min(n - 1, k + rng.int(0, 10)), lo: 0, phi: (g++ * 2.39996) % 6.283 });
      while (active.length > most) drop(k);
      if (slots && k === slots.at) active.forEach((f, i) => { f.phi = slots.phi[i] - dir * TWIST * this.arc[k]; f.keep = true; });
    }
    done.push(...active);
    const lines = [];
    for (const f of done) {
      const lo = f.lo ? Math.max(0, f.lo - rng.int(3, 12)) : 0, idx = [];
      for (let k = lo; k <= f.hi; k++) idx.push(k);
      idx.push(...f.up);
      if (idx.length > 2) lines.push(this.line(idx, f, { sigma, dir, dim }));
    }
    return lines;
  }

  // One line over the nodes `idx`: its points on the surface, each with its brightness (below 0: it runs behind the strand
  // there) and its time.
  line(idx, f, { sigma, dir, dim }) {
    const m = idx.length, P = new Array(m), bright = new Float32Array(m), n = this.main;
    let far = 0;
    for (let i = 0; i < m; i++) {
      const k = idx[i], a = idx[Math.max(0, i - 1)], b = idx[Math.min(m - 1, i + 1)];
      const tx = this.x[b] - this.x[a], ty = this.y[b] - this.y[a], L = Math.max(Math.hypot(tx, ty), 1e-6);
      far = k < n ? this.arc[k] : far + STEP;
      const phi = f.phi + dir * TWIST * far, sin = Math.sin(phi), nz = Math.cos(phi);
      const nx = (-ty / L) * sin * dir, ny = (tx / L) * sin * dir, R = this.r[k] * 0.94;
      P[i] = [this.x[k] + nx * R, this.y[k] + ny * R, this.t[k]];
      let lx = nx, ly = ny, lz = nz;
      const s = k < n && this.side ? this.side[k] : null;
      if (s && s[2] > 0) { const w = s[2]; lx *= 1 - 0.52 * w; ly = ly * (1 - 0.52 * w) + s[0] * 0.95 * w; lz = lz * (1 - 0.52 * w) + s[1] * 0.95 * w; }
      const lit = (lx * LIGHT[0] + ly * LIGHT[1] + lz * LIGHT[2]) / Math.max(Math.hypot(lx, ly, lz), 1e-6);
      let v = 0.14 + 0.86 * clamp(lit, 0, 1);
      if (dim) v *= dim(this.x[k], this.y[k]);
      bright[i] = nz < HIDDEN ? -1 : v;
    }
    const Q = smooth(P, sigma);   // (the third number is the time: it is not a place, and stays as it is)
    return { x: Float32Array.from(Q, (p) => p[0]), y: Float32Array.from(Q, (p) => p[1]), b: bright, t: Float32Array.from(P, (p) => p[2]) };
  }

  // Its dark body: points on both its edges, with their times. `more` px wider than the strand, so nothing shows through.
  body(more = 1.1, lo = 0, hi = this.main - 1) {
    const out = { x: [], y: [], nx: [], ny: [], r: [], t: [] };
    for (let k = lo; ; k = Math.min(hi, k + 2)) {
      const a = Math.max(lo, k - 1), b = Math.min(hi, k + 1), tx = this.x[b] - this.x[a], ty = this.y[b] - this.y[a], L = Math.max(Math.hypot(tx, ty), 1e-6);
      out.x.push(this.x[k]); out.y.push(this.y[k]); out.nx.push(-ty / L); out.ny.push(tx / L); out.r.push(this.r[k] + more); out.t.push(this.t[k]);
      if (k === hi) break;
    }
    return out;
  }

  // Three leaves at each twig's tip and a few along it: {x, y, z, a: its direction, L: its length, tip}.
  leaves(rng, { size = [5.0, 8.6], perTip = 3, along = 2, down = 0.22 } = {}) {
    const out = [];
    for (const tip of this.tips) {
      const w = this.twig(tip), N = [w.at, ...w.nodes], e = N.length - 1;
      const dirAt = (i) => Math.atan2(this.y[N[i + 1]] - this.y[N[i]], this.x[N[i + 1]] - this.x[N[i]]);
      const x = this.x[tip], y = this.y[tip], z = this.z[tip], base = dirAt(e - 1);
      for (let q = 0; q < perTip; q++) {
        const a = base + (q - (perTip - 1) / 2) * rng.range(0.65, 1.1) + rng.n() * 0.22;
        out.push({ x, y, z: z + rng.range(-3, 5), a: a + down * Math.cos(a), L: rng.range(size[0], size[1]), tip });
      }
      for (let q = 0; q < Math.min(along, e - 1); q++) {
        const j = e - 1 - rng.int(0, Math.max(1, e - 1)), k = N[j];
        const a = dirAt(j) + (rng.u() < 0.5 ? -1 : 1) * rng.range(0.55, 1.25);
        out.push({ x: this.x[k], y: this.y[k], z: this.z[k] + rng.range(-4, 4), a: a + down * Math.cos(a), L: rng.range(size[0] * 0.8, size[1] * 0.92), tip });
      }
    }
    return out;
  }
}

// ---- the light on the leaves ----------------------------------------------------------------------------------------
// How much light a leaf gets: from its place on the surface of the clump it is in.
function leafLight(clumps) {
  return (x, y, z) => {
    let best = Infinity, n = [0, 0, 1], rim = 0;
    for (const c of clumps) {
      const dx = (x - c.x) / c.rx, dy = (y - c.y) / c.ry, dz = (z - c.z) / c.rz, d = dx * dx + dy * dy + dz * dz;
      if (d >= best) continue;
      best = d; rim = Math.min(1, Math.sqrt(d)); n = [dx / c.rx, dy / c.ry, dz / c.rz];
    }
    const L = Math.max(Math.hypot(n[0], n[1], n[2]), 1e-6);
    return 0.10 + 0.90 * Math.max(0, (n[0] * LIGHT[0] + n[1] * LIGHT[1] + n[2] * LIGHT[2]) / L) * (0.45 + 0.55 * rim);
  };
}

// The leaves of some strands: those behind the wood and those before it, each with its brightness and its time.
function foliage(strands, clumps, color, rng, opts) {
  const light = leafLight(clumps), back = [], front = [];
  for (const st of strands) {
    const list = st.leaves(rng, opts);
    if (!list.length) continue;
    let z0 = Infinity, z1 = -Infinity;
    for (const q of list) { z0 = Math.min(z0, q.z); z1 = Math.max(z1, q.z); }
    for (const q of list) {
      const near = q.z >= -6;
      let b = (light(q.x, q.y, q.z) + rng.n() * 0.075) * (0.70 + (0.30 * (q.z - z0)) / (z1 - z0 + 1e-6));
      if (!near) b *= 0.62;
      (near ? front : back).push({ x: q.x, y: q.y, a: q.a, L: q.L, level: clamp(Math.floor(b * 5.6), 0, 4), color, t: Math.min(1.92, st.t[q.tip] + 0.05) });
    }
  }
  return { back, front };
}

// Raw wood: its strands from the back to the front, its leaves, and the soft light behind them.
function woodOf(parts, leaves, glows) { return { parts, back: leaves.back, front: leaves.front, glows }; }
const NO_LEAVES = { back: [], front: [] };

// ---- the trunk ------------------------------------------------------------------------------------------------------
// One line's place on a strand that never ends: every few hundred px the line sinks into the bark and another one comes.
class Slot {
  constructor(name) { this.rng = new Rng(name); this.from = [-1000]; this.phi = [this.rng.range(0, 6.283)]; }
  // Which of its lines is there at x.
  piece(x) {
    while (this.from[this.from.length - 1] < x + 60) { this.from.push(Math.max(0, this.from[this.from.length - 1]) + this.rng.range(190, 760)); this.phi.push(this.rng.range(0, 6.283)); }
    let i = this.from.length - 1;
    while (i > 0 && this.from[i] > x) i--;
    return i;
  }
  end(i) { while (this.from[i + 1] == null) this.piece(this.from[this.from.length - 1] + 1); return this.from[i + 1]; }
  at(x) { return this.phi[this.piece(x)] + TWIST * x; }   // how far round the strand it lies at x
}

// The trunk's strands go on for as long as the run does, so they are functions of x: where strand i lies, how thick it
// is and which lines run on it never depend on how long the trunk is.
const coreStrands = [];
for (let i = 0; i < CORE; i++) {
  const rng = new Rng('core' + i);
  const s = { th: (i + 0.5 + rng.range(-0.25, 0.25)) * ((2 * Math.PI) / CORE) - Math.PI, q: CORE_Q * rng.range(0.94, 1.04), fat: rng.range(0.93, 1.08),
    a: rng.range(0.22, 0.38), la: rng.range(150, 230), pa: rng.range(0, 6.28), b: rng.range(0.08, 0.14), lb: rng.range(52, 80), pb: rng.range(0, 6.28), ends: rng.range(0, 0.55), slots: [] };
  s.z = Math.cos(s.th);
  for (let j = 0; j < 9; j++) s.slots.push(new Slot('core' + i + ':' + j));
  coreStrands.push(s);
}
coreStrands.sort((p, q) => p.z - q.z);  // from the back to the front

function coreAngle(s, x) { return s.th + s.a * Math.sin(x / s.la + s.pa) + s.b * Math.sin(x / s.lb + s.pb); }
// Where strand s of the trunk lies at x: [y, z, radius, the trunk's surface there (ny, nz)]. (The surface faces a little
// further up than a round trunk's would: its lower part is not its underside, the other roles' lanes lie there.)
function coreLine(s, x) {
  const W = coreAt(x), th = coreAngle(s, x), sin = Math.sin(th), cos = Math.cos(th), up = sin - 0.30, L = Math.hypot(up, cos) || 1;
  return [axisAt(x) + W * s.q * sin, W * s.q * cos, (W / PACK) * s.fat, up / L, cos / L];
}

// The trunk's upper edge at a whole px x, as its strands' bodies give it: for what lies on it (treewinter.js).
const upper = [];
export function trunkTop(x) {
  if (upper[x] == null) upper[x] = Math.min(...coreStrands.map((s) => { const p = coreLine(s, x); return p[0] - p[2] - 1.1; }));
  return upper[x];
}

// The lines on a strand given by at(x) → [y, z, r, ny, nz] in the piece from x0 to x1 and a little on either side of it, so
// that the pieces of a trunk fit together. `whole`: nothing of the strand is left of x0.
function straightLines(at, slots, x0, x1, { whole = false, dim = null, end = null, pad = 48 } = {}) {
  const lines = [], from = whole ? Math.floor(x0 / STEP) * STEP : Math.floor((x0 - pad) / STEP) * STEP, last = end != null ? Math.min(end, x1 + pad) : x1 + pad;
  const m = Math.floor((last - from) / STEP) + 2;
  if (m < 3) return lines;
  // (the points lie on the same grid in every piece; only the first and the last one are where the piece begins and ends)
  const G = new Float64Array(m), Y = new Float64Array(m), R = new Float64Array(m), NY = new Float64Array(m), NZ = new Float64Array(m);
  for (let i = 0; i < m; i++) { G[i] = Math.min(last, Math.max(from + i * STEP, whole ? x0 : -Infinity)); const p = at(G[i]); Y[i] = p[0]; R[i] = p[2] * 0.94; NY[i] = p[3]; NZ[i] = p[4]; }
  for (const slot of slots) {
    for (let p = slot.piece(from), more = true; more; p++) {
      const a = Math.max(from, slot.from[p]), next = slot.end(p);
      const i0 = Math.max(0, Math.ceil((a - from) / STEP)), i1 = Math.min(m - 1, Math.floor((next + 26 - from) / STEP));
      more = next < last;
      if (i1 - i0 < 1) continue;
      const w = i1 - i0 + 1, X = new Float32Array(w), Q = new Float32Array(w), B = new Float32Array(w);
      for (let i = i0; i <= i1; i++) {
        const x = G[i], phi = slot.phi[p] + TWIST * x, sin = Math.sin(phi), nz = Math.cos(phi), ly = 0.48 * sin + 0.95 * NY[i], lz = 0.48 * nz + 0.95 * NZ[i];
        const lit = (ly * LIGHT[1] + lz * LIGHT[2]) / Math.max(Math.hypot(ly, lz), 1e-6);
        X[i - i0] = x; Q[i - i0] = Y[i] + sin * R[i]; B[i - i0] = nz < HIDDEN ? -1 : (0.14 + 0.86 * clamp(lit, 0, 1)) * (dim ? dim(x) : 1);
      }
      lines.push({ x: X, y: Q, b: B, t: null });
    }
  }
  return lines;
}

function straightBody(at, x0, x1, more = 1.1) {
  const out = { x: [], y: [], nx: [], ny: [], r: [], t: [] };
  for (let x = x0; ; x = Math.min(x1, x + 12)) {
    const p = at(x), q = at(x + 1), L = Math.hypot(1, q[0] - p[0]);
    out.x.push(x); out.y.push(p[0]); out.nx.push(-(q[0] - p[0]) / L); out.ny.push(1 / L); out.r.push(p[2] + more * Math.min(1, p[2])); out.t.push(0);
    if (x >= x1) break;
  }
  return out;
}

// The trunk from x0 to x1: the lanes of the other roles under it, then its own strands from the back to the front.
// `lanes`: [{key, color, from, to, off(x)}]; `first`: nothing of the trunk is left of x0; `end`: it stops there.
export function trunkWood(x0, x1, lanes = [], { first = false, end = null } = {}) {
  const parts = [];
  for (const lane of lanes) {
    const a = Math.max(x0, lane.from), b = Math.min(x1, lane.to);
    if (b - a < STEP) continue;
    for (const s of laneStrands(lane)) {
      parts.push({ color: lane.color, bodies: [straightBody(s.at, Math.max(lane.from, a - 14), Math.min(lane.to, b + 14), 0.6)],
        lines: straightLines(s.at, s.slots, a, b, { whole: a === lane.from, end: Math.min(lane.to, end != null ? end : Infinity) }) });
    }
  }
  for (const s of coreStrands) {
    const at = (x) => coreLine(s, x);
    parts.push({ color: 0, bodies: [straightBody(at, first ? x0 : x0 - 14, end != null ? Math.min(end, x1 + 14) : x1 + 14)], lines: straightLines(at, s.slots, x0, x1, { whole: first, end }) });
  }
  return woodOf(parts, NO_LEAVES, []);
}

// The strands of a role on their way along the trunk to its limb: two thin ones under the trunk's edge (`off(x)` px from the
// trunk's middle), as bright as the trunk's own, or thicker ones that end `under` it. Named after the lane, so the limb's
// own strands go on as the same lines.
const laneMemo = new Map();
export function laneStrands(lane) {
  let list = laneMemo.get(lane.key);
  if (!list) {
    list = [];
    for (let i = 0; i < lane.n; i++) {
      const rng = new Rng(lane.key + ':' + i), slots = [];
      for (let j = 0; j < (lane.under ? 8 : 4); j++) slots.push(new Slot(lane.key + ':' + i + ':' + j));
      list.push({ rng, slots, fat: rng.range(0.93, 1.07), a: rng.range(0.8, 1.6), la: rng.range(60, 110), pa: rng.range(0, 6.28), at: null });
    }
    if (laneMemo.size > 400) laneMemo.clear();
    laneMemo.set(lane.key, list);
  }
  const gap = lane.gap != null ? lane.gap : lane.r * 1.05, wander = Math.min(1, lane.r / 4.3) * (lane.under ? 1 : 0.7);
  list.forEach((s, i) => {
    const f = lane.n > 1 ? i / (lane.n - 1) : 0.5, to = lane.to - (lane.under ? (i * 13) % 31 : 0);
    const [sin, cos] = lane.under ? [lane.side * (0.80 + 0.18 * f), 0.55 - 0.45 * f] : [-0.30, 0.90];
    s.at = (x) => [axisAt(x) + lane.side * (lane.off(x) + gap * i) + s.a * wander * Math.sin(x / s.la + s.pa), 4 - 8 * f, lane.r * s.fat * clamp((to - x) / 24, 0, 1), sin, cos];
  });
  return list.slice().reverse();  // the outermost strand lies furthest back
}

// ---- a limb -----------------------------------------------------------------------------------------------------------
// Which of a limb's strands lies before the others, from its left side to its right.
const FRONT = { 1: [0], 2: [0, 1], 3: [1, 0, 2], 4: [1, 2, 0, 3], 5: [2, 1, 3, 0, 4] };
// limb: {key, color, r, line: [[x, y, z]...] from the trunk on, sEnd: how far along it its end step stands, strands:
// [{order, depart (px along the line), clump}], lane, state}. Its strands begin in the trunk (on their lane), lie side by
// side along its line and leave it one by one for their own clumps.
export function limbWood(limb) {
  const parts = [], clumps = limb.strands.map((s) => s.clump).filter(Boolean), strands = [];
  const lane = limb.lane ? laneStrands(limb.lane) : null;
  const left = limb.strands.map((s) => s.order).sort((a, b) => a - b), front = FRONT[left.length];
  const L0 = limb.line[0], longest = Math.max(1, ...limb.strands.map((s) => (s.clump ? Math.hypot(s.clump.x - limb.end[0], s.clump.y - limb.end[1]) + s.clump.rx : 40)));
  limb.strands.forEach((sp, i) => {
    const rng = new Rng(limb.key + '/' + i), r0 = limb.r * (sp.fat || 1);
    const own = lane && (i < lane.length || limb.lane.under) ? lane[i % lane.length] : null, pre = [];
    // in the trunk: along its lane, or on the limb it leaves
    const back = limb.lane ? Math.min(66, L0[0] - limb.lane.from) : 0;
    for (let x = L0[0] - back; own && x < L0[0] - 8; x += STEP) { const p = own.at(x); pre.push([x, p[0], p[1]]); }
    const thin0 = own && !limb.lane.under ? limb.lane.r / r0 : 1;      // (a thin strand of a lane gets as thick as the limb's own where it leaves the trunk)
    if (!own && limb.from) for (const p of limb.from) pre.push([p[0] + (sp.order || 0) * 0.8, p[1], p[2] || 0]);
    // along the limb, side by side with its neighbours
    const line = limb.line, n = line.length, k = clamp(Math.round(sp.depart / STEP), 2, n - 1), along = [];
    for (let q = 0; q <= k; q++) {
      const a = line[Math.max(0, q - 1)], b = line[Math.min(n - 1, q + 1)], tx = b[0] - a[0], ty = b[1] - a[1], L = Math.max(Math.hypot(tx, ty), 1e-6);
      const side = sp.order * limb.r * 1.15 * (1 - 0.25 * (q / Math.max(1, k))) * (limb.tight ? limb.tight(q * STEP) : 1);
      along.push([line[q][0] - (ty / L) * side, line[q][1] + (tx / L) * side, line[q][2] + (1 - Math.abs(sp.order) * 0.4) * 2]);
    }
    // off to its own clump
    let out = [];
    const c = sp.clump;
    if (c && limb.state !== 'open') {
      const a = along[along.length - 1], b = along[Math.max(0, along.length - 5)];
      const tl = Math.max(Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]), 1e-6), d = Math.hypot(c.x - a[0], c.y - a[1], c.z - a[2]);
      const reach = (c.rx * (sp.reach || 0.55)) / Math.max(d, 1e-6);
      const jog = (s) => rng.n() * d * s;
      out = curve([a, [0, 1, 2].map((q) => a[q] + ((a[q] - b[q]) / tl) * d * 0.34 + jog(0.035)), [a[0] * 0.3 + c.x * 0.7 + jog(0.05), a[1] * 0.3 + c.y * 0.7 + jog(0.05), a[2] * 0.3 + c.z * 0.7 + jog(0.05)],
        [c.x + (c.x - a[0]) * reach, c.y + (c.y - a[1]) * reach, c.z + (c.z - a[2]) * reach]]).slice(1);
      if (out.length > 6) out = wiggle(out, rng, 2.6, 70, 0.1);
    }
    let path = resample([...pre, ...along.slice(pre.length ? 2 : 0), ...out]);
    path = smooth(path, 3.0);
    // how far along the strand it leaves the trunk, and where it leaves the limb
    const st = new Strand(path, new Array(path.length).fill(r0));
    let leave = 0, off = 0, bestL = Infinity, bestO = Infinity;
    const D = along[along.length - 1];
    for (let q = 0; q < path.length; q++) {
      const dl = Math.hypot(path[q][0] - along[0][0], path[q][1] - along[0][1]), dq = Math.hypot(path[q][0] - D[0], path[q][1] - D[1]);
      if (dl < bestL) { bestL = dl; leave = q; }
      if (dq < bestO) { bestO = dq; off = q; }
    }
    if (!out.length) off = path.length - 1;
    const sl = st.arc[leave], so = st.arc[off], S = st.arc[path.length - 1];
    const thin = (s) => Math.max(limb.least || 0.36, 1.08 - 0.66 * (Math.max(0, s) / (limb.taper || 215)) ** 0.8);
    for (let q = 0; q < path.length; q++) {
      const s = st.arc[q] - sl;
      let r = r0 * (s <= 0 ? 1.08 : thin(s)) * (thin0 < 1 ? thin0 + (1 - thin0) * ease(clamp((s + 40) / 58, 0, 1)) : 1);
      if (q > off) r = Math.max(0.55, r0 * thin(so - sl) * (1 - 0.9 * ((st.arc[q] - so) / Math.max(1, S - so)) ** 0.8));
      st.r[q] = r;
      st.t[q] = q <= off ? clamp((s + back) / (limb.sEnd + back), 0, 1) : 1 + 0.62 * clamp((st.arc[q] - so) / longest, 0, 1);
    }
    if (own) st.side = path.map((p, q) => [limb.lane.under ? limb.lane.side * 0.9 : -0.3, limb.lane.under ? 0.4 : 0.9, clamp(1 - (q - leave) / 9, 0, 1)]);
    st.off = off; st.leave = leave;
    if (c && limb.state === 'leaves') {
      const from = Math.min(path.length - 2, Math.round(leave + (path.length - leave) * (sp.bare || 0.45)));
      st.twigs(Math.max(from, off - 2), path.length, scatter(c, rng, limb.spacing || 11.6), rng, { pull: limb.pull || [0.2, 0] });
    } else if (c && limb.state === 'bare') {
      // no leaves: a few short twigs stand out at its end
      st.twigs(off, path.length, scatter({ ...c, rx: c.rx * 0.8, ry: c.ry * 0.8, rz: c.rz * 0.8 }, rng, 24), rng, { pull: [0.1, 0], di: 44, dk: 12 });
    }
    for (let q = path.length; q < st.x.length; q++) st.t[q] = Math.min(1.88, st.t[st.par[q]] + 0.011);
    strands.push(st);
    const lines = st.fibres(rng, { slots: own && pre.length ? { at: 1, phi: own.slots.map((s) => s.at(path[1][0])) } : null, dim: limb.dim });
    parts.push({ color: limb.color, bodies: [st.body()], lines, thin: st.thin(), order: front ? front[left.indexOf(sp.order)] : i });
  });
  parts.sort((p, q) => p.order - q.order);
  const rng = new Rng(limb.key + '/leaves');
  const leaves = limb.state === 'leaves' ? foliage(strands, clumps, limb.leafColor != null ? limb.leafColor : limb.color, rng, limb.leaf) : NO_LEAVES;
  const glows = limb.state === 'leaves' ? clumps.map((c) => ({ x: c.x, y: c.y, rx: c.rx * 1.35, ry: c.ry * 1.35, color: limb.leafColor != null ? limb.leafColor : limb.color, t: 1.45 })) : [];
  // what the check found, on its way back to the coder: behind its strands, before the leaves furthest back
  if (limb.back) parts.unshift(...bundle({ key: limb.key + '/back', color: limb.back.color, line: limb.back.line, r: 2, n: 4, end: 'back' }, 2.02, 3));
  return { ...woodOf(parts, leaves, glows), whole: limb.back ? 3 : 2 };
}

// ---- bundles -----------------------------------------------------------------------------------------------------------
// A helper's branch, or the way back of what a check found: strands that lie side by side along a line and turn slowly
// round each other. {key, color, line, r, n: how many, end: 'back' (both its ends are hidden in the trunk), 'open' (it goes
// on: its strands run out one after another, brightest at their tips) or 'bare' (it breaks off)}. What lies at a place
// along the line depends on how far along that is only, so a branch that gets longer stays as it was.
function bundle(b, t0 = 0, t1 = 1) {
  const L = b.line, n = L.length, S = (n - 1) * STEP, half = b.n * b.r * 0.65 + b.r, parts = [], fade = b.end === 'bare' ? 60 : 66;
  const N = L.map((_, i) => { const p = L[Math.max(0, i - 1)], q = L[Math.min(n - 1, i + 1)], T = Math.max(Math.hypot(q[0] - p[0], q[1] - p[1]), 1e-6); return [-(q[1] - p[1]) / T, (q[0] - p[0]) / T]; });
  for (let i = 0; i < b.n; i++) {
    const rng = new Rng(b.key + '/' + i), o = i - (b.n - 1) / 2, r0 = b.r * [1.12, 0.92, 1.05, 0.86, 1.0, 0.95][i % 6], ph = rng.range(0, 6.28), p1 = rng.range(0, 6.28), p2 = rng.range(0, 6.28), k = b.r / 2.55;
    const stop = b.end === 'back' ? S : S - rng.range(0, 0.7) * fade, m = Math.max(2, Math.min(n, Math.floor(stop / STEP) + 1));
    const lat = (s) => o * b.r * 1.3 + k * (1.7 * Math.sin(s / 86 + ph) + 0.8 * Math.sin(s / 15.3 + p1) + 0.35 * Math.sin(s / 6.6 + p2));
    const thick = (s) => r0 * (0.3 + 0.7 * clamp(s / 42, 0, 1)) * (b.end === 'back' ? 0.3 + 0.7 * clamp((S - s) / 42, 0, 1) : 1 - 0.86 * clamp((s - stop + fade) / fade, 0, 1) ** 1.3);
    // each line lies on its strand for a few hundred px, then it sinks in and another one comes
    const lines = [], slots = Math.max(3, Math.round(DENSITY * Math.PI * b.r));
    for (let j = 0; j < slots; j++) {
      const slot = new Slot(b.key + '/' + i + ':' + j);
      for (let p = 0, more = true; more; p++) {
        const next = slot.end(p), i0 = Math.max(0, Math.ceil(slot.from[p] / STEP)), i1 = Math.min(m - 1, Math.floor((next + 22) / STEP));
        more = next < stop;
        if (i1 - i0 < 2) continue;
        const w = i1 - i0 + 1, X = new Float32Array(w), Y = new Float32Array(w), B = new Float32Array(w), T = new Float32Array(w);
        for (let q = i0; q <= i1; q++) {
          const s = q * STEP, off = lat(s), phi = slot.phi[p] + TWIST * s, sin = Math.sin(phi), nz = Math.cos(phi), across = off + sin * thick(s) * 0.94;
          // the light on the bundle as on one round limb: a line high on it is bright
          const lean = clamp(off / half, -1, 1) * 0.72 - 0.14, u = 0.48 * sin + 0.95 * lean, z = 0.48 * nz + 0.95 * Math.sqrt(1 - lean * lean), [nx, ny] = N[q];
          const lit = (u * (nx * LIGHT[0] + ny * LIGHT[1]) + z * LIGHT[2]) / Math.max(Math.hypot(u, z), 1e-6);
          const tip = b.end === 'back' ? 0 : clamp((s - S + 130) / 100, 0, 1);
          X[q - i0] = L[q][0] + nx * across; Y[q - i0] = L[q][1] + ny * across; T[q - i0] = t0 + ((t1 - t0) * s) / S;
          B[q - i0] = nz < HIDDEN ? -1 : Math.min(1, (0.14 + 0.86 * clamp(lit, 0, 1)) * (b.end === 'open' ? 1 + 0.55 * tip : 1 - 0.55 * tip));
        }
        lines.push({ x: X, y: Y, b: B, t: T });
      }
    }
    const body = { x: [], y: [], nx: [], ny: [], r: [], t: [] };
    for (let q = 0; ; q = Math.min(m - 1, q + 2)) {
      const s = q * STEP, off = lat(s), [nx, ny] = N[q];
      body.x.push(L[q][0] + nx * off); body.y.push(L[q][1] + ny * off); body.nx.push(nx); body.ny.push(ny); body.r.push(thick(s) + 1); body.t.push(t0 + ((t1 - t0) * s) / S);
      if (q === m - 1) break;
    }
    parts.push({ color: b.color, bodies: [body], lines, order: -Math.abs(o) });
  }
  return parts.sort((p, q) => p.order - q.order);
}
export function bundleWood(b) { return { ...woodOf(bundle(b), NO_LEAVES, []), whole: 1 }; }

// ---- the crown ---------------------------------------------------------------------------------------------------------
// The end of the trunk: from x0 on its strands leave it for the crown's limbs, the uppermost for the uppermost limb.
// crown: {key, x0, limbs: [{leave, line, clumps: [{..., depart}]}], leafColor}.
export function crownWood(crown) {
  const x0 = crown.x0, parts = [], strands = [], clumps = [], jobs = [];
  for (const L of crown.limbs) L.clumps.forEach((c, i) => jobs.push({ L, c, i, n: L.clumps.length }));
  // the trunk's strands by where they lie when the crown begins, given to the limbs from the top to the bottom
  const order = coreStrands.map((s, i) => ({ s, i, at: Math.sin(coreAngle(s, crown.limbs[0].leave)) })).sort((p, q) => p.at - q.at);
  const total = crown.length || 420;
  order.forEach(({ s, i }, q) => {
    const job = jobs[q % jobs.length], { L, c } = job, rng = new Rng(crown.key + '/' + i), path = [];
    for (let x = x0; x < L.leave; x += STEP) { const p = coreLine(s, x); path.push([x, p[0], p[1]]); }
    const line = L.line, n = line.length, k = Math.max(2, Math.floor(c.depart * (n - 1))), ord = job.i - (job.n - 1) / 2, r0 = coreLine(s, L.leave)[2], along = [];
    for (let j = 0; j <= k; j++) {
      const a = line[Math.max(0, j - 1)], b = line[Math.min(n - 1, j + 1)], tx = b[0] - a[0], ty = b[1] - a[1], T = Math.max(Math.hypot(tx, ty), 1e-6);
      const side = ord * r0 * 1.15 * (1 - (0.25 * j) / k);
      along.push([line[j][0] - (ty / T) * side, line[j][1] + (tx / T) * side, line[j][2] + (1 - Math.abs(ord) * 0.4) * 2]);
    }
    const a = along[along.length - 1], b = along[Math.max(0, along.length - 5)];
    const tl = Math.max(Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]), 1e-6), d = Math.hypot(c.x - a[0], c.y - a[1], c.z - a[2]), reach = (c.rx * 0.55) / Math.max(d, 1e-6);
    const jog = (f) => rng.n() * d * f;
    let out = curve([a, [0, 1, 2].map((m) => a[m] + ((a[m] - b[m]) / tl) * d * 0.34 + jog(0.035)), [a[0] * 0.3 + c.x * 0.7 + jog(0.05), a[1] * 0.3 + c.y * 0.7 + jog(0.05), a[2] * 0.3 + c.z * 0.7 + jog(0.05)],
      [c.x + (c.x - a[0]) * reach, c.y + (c.y - a[1]) * reach, c.z + (c.z - a[2]) * reach]]).slice(1);
    if (out.length > 6) out = wiggle(out, rng, 2.6, 70, 0.1);
    const inTrunk = path.length, P = smooth(resample([...path, ...along.slice(1), ...out]), 3.0), st = new Strand(P, new Array(P.length).fill(r0));
    const li = Math.min(P.length - 2, inTrunk), sl = st.arc[li], S = st.arc[P.length - 1];
    for (let j = 0; j < P.length; j++) {
      const far = st.arc[j];
      st.r[j] = j <= li ? coreLine(s, P[j][0])[2] : Math.max(0.55, r0 * (1 - 0.92 * clamp((far - sl) / Math.max(1, S - sl), 0, 1) ** 0.8));
      st.t[j] = 1.5 * clamp(far / total, 0, 1.12);
    }
    st.side = P.map((p, j) => { const w = clamp(1 - (j - li) / 9, 0, 1), v = coreLine(s, Math.min(p[0], L.leave)); return [v[3], v[4], w]; });
    st.twigs(Math.round(li + (P.length - li) * 0.45), P.length, scatter(c, rng, 11.6), rng, { pull: [0.2, 0] });
    for (let j = P.length; j < st.x.length; j++) st.t[j] = Math.min(1.88, st.t[st.par[j]] + 0.012);
    strands.push(st);
    clumps.push(c);
    const lines = st.fibres(rng, { slots: { at: 1, phi: s.slots.map((slot) => slot.at(P[1][0])) } });
    parts.push({ color: 0, bodies: [st.body()], lines, thin: st.thin(), order: s.z });
  });
  parts.sort((p, q) => p.order - q.order);
  const leaves = foliage(strands, clumps, crown.leafColor, new Rng(crown.key + '/leaves'), { along: 2 });
  return woodOf(parts, leaves, clumps.map((c) => ({ x: c.x, y: c.y, rx: c.rx * 1.35, ry: c.ry * 1.35, color: crown.leafColor, t: 1.4 })));
}

// The trunk's end while the run goes on, or where it broke off: from x0 on its strands run out to a brush that ends at
// `end`. They are the trunk's own strands and lines, so the brush can move on without a line of it changing.
// `fray`: how long the brush is; `spread`: how far it opens; `dim`: how much of their light the lines keep at its end.
export function tipWood(x0, end, { fray = 74, dim = 1, spread = 0.5 } = {}) {
  const parts = [];
  for (const s of coreStrands) {
    const stop = Math.max(x0 + 2 * STEP, end - (s.ends + 0.12 * (1 - Math.abs(s.z))) * fray);
    const at = (x) => {
      const p = coreLine(s, x), f = clamp((x - (end - fray)) / fray, 0, 1), mid = axisAt(x);
      const thin = 1 - 0.9 * clamp((x - (stop - fray)) / fray, 0, 1) ** 1.3;
      return [mid + (p[0] - mid) * (1 + spread * f * f), p[1], Math.max(0.55, p[2] * thin), p[3], p[4]];
    };
    parts.push({ color: 0, bodies: [straightBody(at, x0, stop)], lines: straightLines(at, s.slots, x0, stop, { whole: true, end: stop, dim: dim < 1 ? (x) => 1 - (1 - dim) * clamp((x - x0) / 60, 0, 1) : null }) });
  }
  return woodOf(parts, NO_LEAVES, []);
}

// ---- the roots -----------------------------------------------------------------------------------------------------------
// rows: [{key, color, y, spread, core, lane, n: how many roots, r: how thick they are}], reach: how far left they go, bend(y): how far the edge of the ground lies to
// the left at y, all in px of the screen; k: the size of the tree that stands on them, for the ground keeps its size when
// the tree is drawn smaller. The coder's roots are the trunk's own strands (`core`); another role's join the trunk at its
// upper or lower edge. Each strand goes from inside the trunk (x = ROOT_IN) out to its tip in the ground.
export const ROOT_IN = 104;

// The strands of a role's roots: as many as it has roots, side by side where they come out of the ground and one with the
// strands of its lane a little further on.
function joined(row) {
  const own = laneStrands(row.lane), side = row.lane.side;
  if (row.lane.under) return own.map((s, i) => ({ i, at: s.at, slots: s.slots, z: -2 - i, v: 0 }));
  return Array.from({ length: row.n }, (_, i) => {
    const s = own[i % own.length];
    return { i, slots: s.slots, z: -2 - i, v: 0, at: (x) => { const p = s.at(x), f = ease(clamp(1 - (x - 6) / 62, 0, 1)); return [p[0] + side * (i * 2.6 - 1) * f, p[1], p[2] + (row.r - p[2]) * f, p[3], p[4]]; } };
  });
}
export function rootWood(rows, reach, bend, k = 1) {
  const parts = [], scale = reach / 236, thick = Math.max(k, 0.66);
  for (const row of rows) {
    const list = row.core ? coreStrands.map((s, i) => ({ s, i, at: (x) => coreLine(s, x), slots: s.slots, z: s.z, v: Math.sin(coreAngle(s, 40)) }))
      : joined(row);
    const N = list.length, side = Math.sign(row.y) || 1;
    list.slice().sort((p, q) => p.v - q.v).forEach((st, j) => { st.f = N > 1 ? (((N > 6 ? (j * 5) % N : j) - (N - 1) / 2) / ((N - 1) / 2)) : 0; });
    for (const it of list) {
      const rng = new Rng(row.key + '/root' + it.i), f = it.f, spread = row.spread;
      const tip = (-128 - 104 * (1 - 0.5 * Math.abs(f)) + rng.range(-26, 26)) * scale;
      const inner = [];
      for (let x = ROOT_IN; x > 40; x -= STEP / k) { const p = it.at(x); inner.push([x * k, p[0] * k, p[1]]); }
      const b = it.at(40), by = b[0] * k;
      const R = row.core
        ? [[-20 * scale, by * 0.5 + f * 14], [-74 * scale, row.y * 0.48 + f * 34], [tip * 0.72, row.y * 0.92 + f * spread * 0.9], [tip, row.y + f * spread]]
        : [[(-6 - 6 * (1 - Math.abs(f))) * scale, row.y * 0.24 + f * 9], [(-19 - 9 * f * side) * scale, row.y * 0.56 + f * 12],
          [(-78 - 10 * f * side) * scale, row.y * 0.91 + f * spread * 0.62], [tip * 0.8, row.y + f * spread * 0.85], [tip, row.y + f * spread * 1.05]];
      const ctrl = [[40 * k, by, b[1]], [12 * k, by * 0.62 + R[0][1] * 0.38, b[1] * 0.8], ...R.map(([x, y]) => [x - bend(y), y, 0])];
      let root = curve(ctrl).slice(1);
      root = wiggle(root, rng, 6.5 * Math.min(1, scale + 0.2), 84, 0.22);
      const path = smooth(resample([...inner, ...root]), 3.6), n = path.length, st = new Strand(path, new Array(n).fill(1));
      let g = 0;
      while (g < n - 1 && path[g][0] > 0) g++;
      const sg = st.arc[g], S = st.arc[n - 1], r0 = (row.core ? b[2] : row.r) * 1.02;
      for (let q = 0; q < n; q++) {
        const out = clamp((st.arc[q] - sg) / 90, 0, 1);
        st.r[q] = q <= g ? it.at(clamp(path[q][0] / k, 0, ROOT_IN))[2] * 1.02 * k
          : Math.max(0.55, r0 * (k + (thick - k) * out) * (0.10 + 0.95 * ((S - st.arc[q]) / Math.max(1, S - sg)) ** 0.8));
        st.t[q] = clamp(st.arc[q] / S, 0, 1) * 0.94;
      }
      st.side = path.map((q) => { const p = it.at(clamp(q[0] / k, 0, ROOT_IN)); return [p[3], p[4], clamp((q[0] + 30) / 40, 0, 1)]; });
      const mid = R[R.length - 2], end = R[R.length - 1];
      const attr = scatter({ x: (mid[0] + end[0]) / 2 - bend(end[1]), y: end[1], z: 0, rx: 40 * scale, ry: 15, rz: 14 }, rng, 15);
      const last = Math.round(g + (n - g) * 0.2);
      st.twigs(last, n, attr.filter((_, q, all) => all[q - (q % 3)] < -8), rng, { di: 60, dk: 10, pull: [-0.05, 0] });
      for (let q = n; q < st.x.length; q++) st.t[q] = Math.min(1, st.t[st.par[q]] + 0.01);
      // darker in the ground; a role whose strands end here goes in under the trunk
      const dim = (x) => (x < 0 ? 0.62 : 1 - 0.38 * clamp(1 - x / 26, 0, 1)) * (row.core || !row.lane.under ? 1 : 1 - 0.62 * ease(clamp((x / k - 8) / 58, 0, 1)));
      const phi = it.slots.map((slot) => slot.at(ROOT_IN - STEP / k));
      parts.push({ color: row.color, key: row.key, bodies: [st.body()], lines: st.fibres(rng, { dir: -1, dim, slots: { at: 1, phi } }), order: row.core ? 100 + it.z : it.z, line: path });
    }
  }
  parts.sort((p, q) => p.order - q.order);
  return woodOf(parts, NO_LEAVES, []);
}
