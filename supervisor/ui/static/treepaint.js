// Draws the wood of the tree view (treewood.js, dressed by treeknots.js) on a 2D canvas: the soft light behind the leaves,
// the leaves behind the wood, each strand's dark body with the lines on it in five steps of brightness, the leaves before
// it and the dark holes of the steps. A part that grows is drawn up to a time.

import { LEVELS } from './treeknots.js';
import { clamp, ease } from './treemath.js';

// The colours of the tree: each role its own (the coder blue, the completion review green, the adversary red, the
// findings checker yellow, the supervisor and triage amber, a helper a lighter blue), and the leaves of the crown.
export const TREE = { bg: '#0a0a0a', coder: '#57c1ff', completion: '#59d499', adversary: '#ff6161', checker: '#ffc533', amber: '#ff9d47',
  helper: '#8ed3ff', crown: '#cfe6fb', white: '#ffffff', fail: '#ff6161', ink: '#ffffff', body: '#dadbdf', mute: '#7d8187', line: '#212327' };
export const WOOD_COLORS = [TREE.coder, TREE.completion, TREE.adversary, TREE.checker, TREE.amber, TREE.helper, TREE.crown];
export const COLOR = { coder: 0, revision: 0, completion: 1, adversary: 2, checker: 3, runtime: 4, triage: 4, subagent: 5, crown: 6 };

const LINE_ALPHA = [0.13, 0.27, 0.46, 0.70, 0.98], LINE_WHITE = [0, 0.04, 0.10, 0.18, 0.45];
const LEAF_ALPHA = [0.16, 0.32, 0.54, 0.80, 1.0], LEAF_WHITE = [0, 0, 0.06, 0.16, 0.40];
const BARK = '#0a0b0d', HOLE = '#0a0b0e';
export const LINE = 1.05;       // px a line is wide
const GLOW = 0.125;             // how strong the soft light behind a clump is

const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
export function blend(a, b, t) { const A = rgb(a), B = rgb(b); return 'rgb(' + A.map((v, i) => Math.round(v + (B[i] - v) * t)).join(',') + ')'; }
export function alpha(hex, a) { return 'rgba(' + rgb(hex).join(',') + ',' + a + ')'; }

const inks = (dress, glow, leaf = null) => WOOD_COLORS.map((c) => ({
  bark: dress(blend(BARK, c, 0.10)),
  line: LINE_ALPHA.map((a, k) => ({ color: dress(blend(c, '#ffffff', LINE_WHITE[k])), alpha: a })),
  leaf: LEAF_ALPHA.map((a, k) => ({ color: leaf && c === TREE.crown ? blend(leaf, '#ffffff', LEAF_WHITE[k]) : dress(blend(c, '#ffffff', LEAF_WHITE[k])), alpha: a })),
  glow: c, strong: GLOW * glow,
}));
// The colours as they are, and in a winter's night (treewinter.js): a little darker and colder. (The leaves of the crown stay
// bright and are light blue then: the white is the snow on them.)
const COLDER = [0.791, 0.826, 0.86];
export function atNight(color) { const c = color[0] === '#' ? rgb(color) : color.match(/\d+/g).map(Number); return 'rgb(' + c.map((v, i) => Math.round(v * COLDER[i])).join(',') + ')'; }
export const DAY = inks((c) => c, 1), NIGHT = inks(atNight, 0.6, '#a6cdf0');

// A run of points as a smooth line: the points steer a quadratic spline.
function trace(path, pts, n = pts.length / 2, ex = null, ey = 0) {
  path.moveTo(pts[0], pts[1]);
  for (let i = 1; i + 1 < n; i++) {
    const x = pts[2 * i], y = pts[2 * i + 1];
    path.quadraticCurveTo(x, y, (x + pts[2 * i + 2]) / 2, (y + pts[2 * i + 3]) / 2);
  }
  if (ex != null) path.lineTo(ex, ey);
  else path.lineTo(pts[2 * n - 2], pts[2 * n - 1]);
}

// A run up to a time: its points that are there by then, and the place between two of them where it has got to.
function traceTo(path, run, time) {
  const t = run.t, n = t.length;
  if (t[0] >= time) return;
  if (t[n - 1] <= time) { trace(path, run.pts); return; }
  let i = 1;
  while (t[i] <= time) i++;
  const f = (time - t[i - 1]) / Math.max(1e-6, t[i] - t[i - 1]), p = run.pts;
  trace(path, p, i, p[2 * i - 2] + (p[2 * i] - p[2 * i - 2]) * f, p[2 * i - 1] + (p[2 * i + 1] - p[2 * i - 1]) * f);
}

// A strand's body between its two edges; up to a time it ends in a point.
function traceBody(path, b, time) {
  const n = b.t.length, near = 0.09;
  let last = n - 1;
  if (time < WHOLE) { last = -1; while (last + 1 < n && b.t[last + 1] < time) last++; }
  if (last < 1) return;
  const put = (i, x, y, first) => {
    if (time < WHOLE) { const f = ease(clamp((time - b.t[i]) / near, 0, 1)); x = b.cx[i] + (x - b.cx[i]) * f; y = b.cy[i] + (y - b.cy[i]) * f; }
    if (first) path.moveTo(x, y); else path.lineTo(x, y);
  };
  for (let i = 0; i <= last; i++) put(i, b.lx[i], b.ly[i], !i);
  for (let i = last; i >= 0; i--) put(i, b.rx[i], b.ry[i], false);
  path.closePath();
}

// A pointed leaf from its stalk outwards; a dim one further back is a short stroke.
function traceLeaf(path, q, size) {
  const L = q.L * size, c = Math.cos(q.a), s = Math.sin(q.a), ex = c * L, ey = s * L;
  if (q.level <= 1) { path.moveTo(q.x, q.y); path.lineTo(q.x + ex * 0.72, q.y + ey * 0.72); return; }
  const b = L * 0.36;
  path.moveTo(q.x, q.y);
  path.quadraticCurveTo(q.x + ex * 0.45 - s * b, q.y + ey * 0.45 + c * b, q.x + ex, q.y + ey);
  path.quadraticCurveTo(q.x + ex * 0.45 + s * b, q.y + ey * 0.45 - c * b, q.x, q.y);
}

const LEAF_TIME = 0.16;   // of a limb's time a leaf takes to open

function leafPaths(list, time) {
  const out = new Map();
  for (const q of list) {
    if (time < 2 && q.t >= time) continue;
    const size = time < 2 ? ease(clamp((time - q.t) / LEAF_TIME, 0, 1)) : 1, key = q.color * LEVELS + q.level;
    let path = out.get(key);
    if (!path) out.set(key, path = new Path2D());
    traceLeaf(path, q, size);
  }
  return [...out].sort((a, b) => a[0] - b[0]);
}

// The leaves of wood that grows, in groups that open at about the same time: a frame makes new paths only for the groups that
// are opening just then.
const GROUP = 0.04;
function growing(list, time) {
  if (!list.groups) {
    const by = new Map();
    for (const q of list) { const i = Math.floor(q.t / GROUP); if (!by.has(i)) by.set(i, []); by.get(i).push(q); }
    list.groups = [...by].sort((a, b) => a[0] - b[0]).map(([i, leaves]) => ({ from: i * GROUP, leaves, paths: null }));
  }
  const out = [];
  for (const g of list.groups) {
    if (g.from >= time) break;
    if (time < g.from + GROUP + LEAF_TIME) { out.push(...leafPaths(g.leaves, time)); continue; }
    if (!g.paths) g.paths = leafPaths(g.leaves, 2);
    out.push(...g.paths);
  }
  return out.sort((a, b) => a[0] - b[0]);
}

function drawLeaves(ctx, paths, INKS) {
  ctx.lineCap = 'round';
  ctx.lineWidth = 2.7;
  for (const [key, path] of paths) {
    const level = key % LEVELS, ink = INKS[Math.floor(key / LEVELS)].leaf[level];
    ctx.globalAlpha = ink.alpha;
    if (level <= 1) { ctx.strokeStyle = ink.color; ctx.stroke(path); } else { ctx.fillStyle = ink.color; ctx.fill(path); }
  }
}

function drawGlow(ctx, g, size, ink) {
  ctx.save();
  ctx.translate(g.x, g.y);
  ctx.scale(1, g.ry / g.rx);
  const c = ink.glow, r = g.rx * 1.22, fill = ctx.createRadialGradient(0, 0, 0, 0, 0, r);
  for (let i = 0; i <= 8; i++) fill.addColorStop(i / 8, alpha(c, (ink.strong * size * (1 - (i / 8) ** 2) ** 2.4).toFixed(4)));   // (it falls off to nothing, without an edge)
  ctx.fillStyle = fill;
  ctx.fillRect(-r, -r, 2 * r, 2 * r);
  ctx.restore();
}

// Draw a piece of wood, whole or as far as it has grown (a time), in the colours of the day or the night. The context is
// already in the tree's own px.
export const WHOLE = 9;
// When the wood has come round a hole: the time of its strands a little way past its middle, Infinity when they end before that.
function reached(wood, h) {
  if (h.t != null) return h.t;
  h.t = Infinity;
  for (const part of wood.parts) for (const b of part.bodies) for (let i = 0; i < b.t.length; i++) {
    const dx = b.cx[i] - h.x, dy = b.cy[i] - h.y, a = dx * h.tx + dy * h.ty;
    if (a > 0.4 * h.L && a < 1.6 * h.L && Math.abs(dy * h.tx - dx * h.ty) < 1.5 * h.R + 10) h.t = Math.min(h.t, b.t[i]);
  }
  return h.t;
}

export function paintWood(ctx, wood, time = WHOLE, width = LINE, INKS = DAY) {
  const whole = time >= (wood.whole || 2);
  ctx.save();
  ctx.globalAlpha = 1;
  for (const g of wood.glows) { const size = whole ? 1 : ease(clamp((time - g.t) / 0.5, 0, 1)); if (size > 0) drawGlow(ctx, g, size, INKS[g.color]); }
  if (whole && !wood.paths) wood.paths = { back: leafPaths(wood.back, 2), front: leafPaths(wood.front, 2) };
  drawLeaves(ctx, whole ? wood.paths.back : growing(wood.back, time), INKS);
  for (const part of wood.parts) {
    let body = whole ? part.bodyPath : null, lines = whole ? part.linePaths : null;
    if (!body) {
      body = new Path2D();
      for (const b of part.bodies) traceBody(body, b, whole ? WHOLE : time);
      lines = Array.from({ length: LEVELS }, () => null);
      for (const run of part.runs) {
        const path = lines[run.level] || (lines[run.level] = new Path2D());
        if (whole) trace(path, run.pts); else traceTo(path, run, time);
      }
      if (whole) { part.bodyPath = body; part.linePaths = lines; }
    }
    const ink = INKS[part.color];
    ctx.globalAlpha = 1;
    ctx.fillStyle = ink.bark;
    ctx.fill(body);
    ctx.lineCap = 'butt';
    ctx.lineWidth = width;
    for (let k = 0; k < LEVELS; k++) {
      if (!lines[k]) continue;
      ctx.globalAlpha = ink.line[k].alpha;
      ctx.strokeStyle = ink.line[k].color;
      ctx.stroke(lines[k]);
    }
  }
  drawLeaves(ctx, whole ? wood.paths.front : growing(wood.front, time), INKS);
  // the holes: darkest in their middle
  for (const h of wood.holes) {
    // (against a winter's sky one can see a hole that is there before the wood round it. Until then one looks through it: the
    // dark of a strand that parts round it would lie there as a field with a straight end)
    const early = INKS === NIGHT && (!whole || wood.ends) && reached(wood, h) > time;
    if (early && whole) continue;
    const fill = ctx.createRadialGradient(h.x, h.y, 0, h.x, h.y, h.R * 1.34);
    fill.addColorStop(0, '#050608'); fill.addColorStop(1, HOLE);
    ctx.fillStyle = fill;
    ctx.globalCompositeOperation = early ? 'destination-out' : 'source-over';
    ctx.globalAlpha = early ? 1 : 0.97;
    ctx.beginPath();
    for (let i = 0; i < h.pts.length; i += 2) if (i) ctx.lineTo(h.pts[i], h.pts[i + 1]); else ctx.moveTo(h.pts[i], h.pts[i + 1]);
    ctx.fill();
  }
  ctx.restore();
}
