// The sky of the tree view in winter (treewinter.js): a polar night with stars that stand still, the same ones for the same
// run, thin snow on the edge of the ground, and northern lights: slow folds of thin upright rays behind the tree.
//
// The night is painted once for a size of the map. The northern lights are drawn 24 times a second on a canvas a third of
// the size. They are weaker behind words, and round the wood and the leaves lies a soft dark hem, so no light runs together
// with a branch: both belong to the tree and go along with it when it is panned.

import { Rng, clamp, ease } from './treemath.js';
import { axisAt, coreAt } from './treeform.js';
import { COLD, SNOW_EDGE, drawSnow, pile } from './treesnow.js';

const HZ = 24;                      // pictures a second
const SMALL = 1 / 3;                // px of its canvas for each px of the map
const TALL = 688, WIDE = 1540;      // px of the map the lights are made for: the height goes along with the map's, a fold keeps its width
const STAR = 1500 / (1290 * 688);   // stars for each px of the sky
const HEM = 0.66, HUSH = 0.80;      // how much of the lights the hem takes, and the words
const SOFT = 12.6, NEAR = 6;        // px the hem fades out over, and how far outside the wood it begins to
const ROOM = [84, 62];              // px round words that are quieter too

// The two curtains: the colours of a ray from its top to its foot; where its foot lies and how long it is, how strong, how
// its line waves (px, how often, how fast), how wide a fold is, how fast it moves on and how far it stands out.
const CURTAINS = [
  { ray: [[0, '70,58,206', 0], [0.16, '84,64,222', 0.20], [0.38, '112,74,236', 0.38], [0.60, '152,86,240', 0.56], [0.77, '194,104,238', 0.72], [0.88, '228,136,238', 0.92], [0.935, '244,176,244', 0.95], [0.972, '206,124,234', 0.46], [1, '160,92,222', 0]],
    y: 214, h: 240, a: 1.06, s: 0, wave: [34, 13], often: [5.3, 12.1], fast: [-0.075, 0.11], wide: 172, on: 0.052, out: 15 },
  { ray: [[0, '74,62,208', 0], [0.24, '90,72,226', 0.36], [0.52, '120,84,236', 0.48], [0.77, '162,100,236', 0.60], [0.91, '192,120,234', 0.56], [1, '150,92,222', 0]],
    y: 112, h: 160, a: 0.70, s: 7.3, wave: [24, 9], often: [4.4, 10.3], fast: [0.06, -0.085], wide: 214, on: -0.041, out: 10 },
];

function picture(w, h, draw) { const c = document.createElement('canvas'); c.width = Math.max(1, Math.round(w)); c.height = Math.max(1, Math.round(h)); if (draw) draw(c.getContext('2d'), c.width, c.height); return c; }

// ---- the night ----------------------------------------------------------------------------------------------------------------
// The colour of the ground at night, from the edge inwards.
export const GROUND_INK = ['#0d0e19', '#0b0d15', '#0a0b11'];

// Deep blue, a little lighter over the edge of the ground (`edge(y)`: where that is): for each px, with a little noise, so
// that no band shows. W, H: the map; y0: the trunk's level.
function blue(W, H, y0, edge) {
  return picture(W, H, (ctx, w, h) => {
    const img = ctx.createImageData(w, h), D = img.data, rng = new Rng('night'), noise = Float32Array.from({ length: 4096 }, () => rng.u()), glow = [];
    for (let d = 0; d <= 480; d++) { const a = 0.42 * (1 - d / 480) ** 2.2, b = 0.20 * clamp(1 - d / 34, 0, 1) ** 2; glow.push([28 * a + 143 * b, 38 * a + 155 * b, 88 * a + 224 * b]); }
    for (let j = 0; j < h; j++) {
      const t = (j + 0.5) / h, x0 = edge(j + 0.5 - y0), r = 10 - 5 * t, g = 16 - 9 * t, b = 48 - 33 * t;
      for (let i = 0; i < w; i++) {
        const p = 4 * (j * w + i), q = glow[clamp(Math.floor(i + 0.5 - x0), 0, 480)], n = noise[(i * 7 + j * 131 + ((i * j) & 63)) & 4095];
        D[p] = r + q[0] + n; D[p + 1] = g + q[1] + n; D[p + 2] = b + q[2] + n; D[p + 3] = 255;
      }
    }
    ctx.putImageData(img, 0, 0);
  });
}

// Many faint stars and a few bright ones, half of them in a band from the lower left to the upper right.
function stars(ctx, W, H, y0, x0, edge, seed) {
  const rng = new Rng('stars' + seed), n = Math.round(STAR * Math.max(0, W - x0) * H);
  ctx.save();
  ctx.globalCompositeOperation = 'lighter';
  for (let i = 0; i < n; i++) {
    const u = rng.u(), band = i > n * 0.53, x = x0 - 6 + u * (W - x0 + 6), y = band ? H * (1.02 - 0.92 * u) + rng.n() * 60 : rng.range(0, H), m = rng.u() ** 5, s = 0.275 + 0.375 * m;
    const color = rng.u() < 0.75 ? [214 + Math.round(41 * rng.u()), 242 + Math.round(13 * rng.u()), 255] : [255, 237, 214], a = 0.92 * (0.10 + 0.90 * m) * ease((x - edge(y - y0) - 6) / 54);
    if (a < 0.01 || y < -2 || y > H + 2) continue;
    const g = ctx.createRadialGradient(x, y, 0, x, y, 3 * s);
    for (const d of [0, 0.2, 0.35, 0.5, 0.7]) g.addColorStop(d, `rgba(${color},${(a * Math.exp(-4.5 * d * d)).toFixed(4)})`);
    g.addColorStop(1, `rgba(${color},0)`);
    ctx.fillStyle = g;
    ctx.fillRect(x - 3 * s, y - 3 * s, 6 * s, 6 * s);
  }
  ctx.restore();
}

// The snow on the edge of the ground, worked out lying on its side: up is where the sky is, and under it is the soft pale light
// it throws into the ground. A picture, and how to lay it on the map: draw(ctx), with ctx in px of the map.
const INWARD = 26, PALE = [194, 204, 230];
export function edgeSnow(H, y0, edge, dpr) {
  const n = Math.ceil(H) + 1, line = Array.from({ length: n }, (_, j) => edge(j - y0)), right = Math.max(...line) + 12, high = Math.ceil(right - Math.min(...line) + INWARD);
  const one = (v) => new Array(n).fill(v), q = pile({ x0: 0, y: line.map((x) => right - x), t: one(0), w: one(20), room: one(99) }, SNOW_EDGE, { ends: [true, true] });
  const pic = picture(H * dpr, high * dpr, (ctx, w, h) => {
    const img = ctx.createImageData(w, h), D = img.data;
    drawSnow(D, w, h, { s: dpr, ox: 0, oy: 0 }, [q]);
    // lit most a third of the way down
    for (let i = 0; i < w; i++) {
      const t = clamp(1.10 - Math.abs(i / w - 0.30) * 1.1, 0.3, 1), ink = [0.88 * t + 0.50 * (1 - t), 0.93 * t + 0.56 * (1 - t), t + 0.70 * (1 - t)].map((v, c) => (0.74 * v) / COLD[c]);
      const y = right - line[Math.min(n - 1, Math.round(i / dpr))], pale = 0.13 * Math.min(1, t + 0.2);
      for (let j = 0; j < h; j++) {
        const p = 4 * (j * w + i), d = j / dpr - y, l = d > -1 ? pale * clamp(1 - d / INWARD, 0, 1) : 0, a = D[p + 3] / 255, all = a + l * (1 - a);
        if (all > 0) for (let c = 0; c < 3; c++) D[p + c] = (D[p + c] * ink[c] * a + PALE[c] * l * (1 - a)) / all;
        D[p + 3] = 255 * all;
      }
    }
    ctx.putImageData(img, 0, 0);
  });
  return (ctx) => { ctx.save(); ctx.transform(0, 1, -1, 0, right, 0); ctx.drawImage(pic, 0, 0, H, high); ctx.restore(); };
}

// The whole of it: the sky behind the tree, with the snow on the edge of the ground (`snow`: edgeSnow's).
export function paintNight(ctx, W, H, { y0, ground, edge, seed, snow }) {
  ctx.drawImage(blue(W, H, y0, edge), 0, 0, W, H);
  stars(ctx, W, H, y0, ground - 12, edge, seed);
  snow(ctx);
}

// ---- the northern lights -----------------------------------------------------------------------------------------------------------
// How dark the hem is at d px from the middle of something `half` px wide on each side.
const below = (x) => { const t = 1 / (1 + 0.33267 * Math.abs(x)), p = 1 - 0.39894 * Math.exp(-0.5 * x * x) * t * (0.43618 + t * (-0.12017 + t * 0.93730)); return x < 0 ? 1 - p : p; };
const hemAt = (d, half) => Math.min(1, 1.12 * (below((half + NEAR - d) / SOFT) - below((-half - NEAR - d) / SOFT)));

export class NorthernLights {
  constructor(canvas) {
    this.canvas = canvas; this.ctx = canvas.getContext('2d');
    this.t = 40; this.due = 0; this.last = 0; this.size = '';
    this.raw = picture(1, 1); this.hem = picture(1, 1); this.hemAt = null;
    const rng = new Rng('lights');
    this.dice = Float32Array.from({ length: 512 }, () => rng.u());
    this.rays = CURTAINS.map((c) => picture(4, 256, (g) => { const q = g.createLinearGradient(0, 0, 0, 256); for (const [p, rgb, a] of c.ray) q.addColorStop(p, `rgba(${rgb},${a})`); g.fillStyle = q; g.fillRect(0, 0, 4, 256); }));
    this.hush = picture(96, 96, (g) => { g.scale(48, 48); g.translate(1, 1); const q = g.createRadialGradient(0, 0, 0, 0, 0, 1); for (const [p, a] of [[0, HUSH], [0.52, 0.68], [0.78, 0.26], [1, 0]]) q.addColorStop(p, `rgba(0,0,0,${a})`); g.fillStyle = q; g.fillRect(-1, -1, 2, 2); });
    this.puff = picture(96, 96, (g) => { g.scale(48, 48); g.translate(1, 1); const q = g.createRadialGradient(0, 0, 0, 0, 0, 1); for (const [p, a] of [[0, 1], [0.45, 0.97], [0.58, 0.85], [0.70, 0.60], [0.82, 0.28], [0.92, 0.07], [1, 0]]) q.addColorStop(p, `rgba(0,0,0,${a})`); g.fillStyle = q; g.fillRect(-1, -1, 2, 2); });
  }

  // Where it is: W by H px of the map, the ground `ground` px wide.
  fit(W, H, ground) {
    const key = [W, H, ground].join();
    if (key === this.size) return;
    this.size = key; this.W = W; this.H = H; this.ground = ground;
    for (const c of [this.canvas, this.raw]) { c.width = Math.ceil(W * SMALL); c.height = Math.ceil(H * SMALL); }
    Object.assign(this.canvas.style, { width: this.canvas.width / SMALL + 'px', height: this.canvas.height / SMALL + 'px' });
    this.hemAt = null; this.drawn = false;
  }

  noise(x) { const i = Math.floor(x), f = x - i, a = this.dice[i & 511], b = this.dice[(i + 1) & 511]; return a + (b - a) * f * f * (3 - 2 * f); }

  // The folds as they hang now, without the tree.
  curtains() {
    const c = this.raw.getContext('2d'), w = this.raw.width, t = this.t, tall = this.H / TALL, G = this.ground, { sin, min } = Math;
    c.setTransform(1, 0, 0, 1, 0, 0);
    c.globalAlpha = 1; c.globalCompositeOperation = 'source-over';
    c.clearRect(0, 0, w, this.raw.height);
    c.globalCompositeOperation = 'lighter';
    CURTAINS.forEach((o, n) => {
      const pic = this.rays[n];
      for (let i = Math.max(0, Math.floor((G - 18) * SMALL)); i < w; i++) {
        // (the lines are made for a ground of 262 px)
        const x = i / SMALL - G + 262, u = x / WIDE, f = this.noise(x / o.wide + t * o.on * 2 + o.s), F = f * f * (3 - 2 * f), far = ease((x - 250) / 210);
        const ray = 1 + 0.48 * (this.noise(x / 7.5 + t * 0.55 + o.s) - 0.5) + 0.30 * (this.noise(x / 21 - t * 0.33) - 0.5), a = o.a * (0.30 + 0.78 * F) * ray * (0.72 + 0.28 * sin(u * 4.1 - t * 0.10 + o.s * 2)) * far;
        if (a < 0.01) continue;
        const y = o.y + o.wave[0] * sin(u * o.often[0] + t * o.fast[0] + o.s) + o.wave[1] * sin(u * o.often[1] + t * o.fast[1] + o.s) + o.out * (2 * F - 1);
        const h = o.h * (0.78 + 0.30 * this.noise(x / 130 + t * 0.05 + 40) + 0.16 * F + 0.05 * this.noise(x / 9 + t * 0.4));
        c.globalAlpha = min(0.8, a);
        c.drawImage(pic, 0, 0, 4, 256, i, (y - h) * tall * SMALL, 1, h * 1.045 * tall * SMALL);
      }
    });
    c.globalCompositeOperation = 'destination-out'; c.globalAlpha = 1;
    const q = c.createLinearGradient((G - 26) * SMALL, 0, (G + 68) * SMALL, 0);
    q.addColorStop(0, 'rgba(0,0,0,1)'); q.addColorStop(1, 'rgba(0,0,0,0)');
    c.fillStyle = q;
    c.fillRect(0, 0, (G + 69) * SMALL, this.raw.height);
    c.globalCompositeOperation = 'source-over';
    this.drawn = true;
  }

  // The hem of the part of the tree from x0 on: `tree`: {lines: [{pts, half}], puffs: [{x, y, rx, ry, a}]} in px of the
  // scrolled content.
  drawHem(tree, x0, w) {
    const c = this.hem, W = Math.ceil(w * SMALL), H = this.raw.height, g = c.getContext('2d');
    if (c.width !== W || c.height !== H) { c.width = W; c.height = H; }
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.clearRect(0, 0, W, H);
    g.setTransform(SMALL, 0, 0, SMALL, -x0 * SMALL, 0);
    g.lineCap = g.lineJoin = 'round'; g.strokeStyle = '#000';
    for (const { pts, half } of tree.lines) {
      if (pts.length < 2) continue;
      const path = new Path2D();
      pts.forEach((p, i) => (i ? path.lineTo(p[0], p[1]) : path.moveTo(p[0], p[1])));
      // from the outside in, each stroke adds what is missing there
      let had = 0;
      for (let d = half + NEAR + 1.9 * SOFT; d > 0; d -= 5) {
        const want = hemAt(d - 2.5, half);
        if (want > had) { g.globalAlpha = had < 1 ? (want - had) / (1 - had) : 1; g.lineWidth = 2 * d; g.stroke(path); had = want; }
        if (had >= 0.995) break;
      }
    }
    for (const q of tree.puffs) { const rx = (q.rx + NEAR) * 1.12 + 1.4 * SOFT, ry = (q.ry + NEAR) * 1.12 + 1.4 * SOFT; g.globalAlpha = q.a; g.drawImage(this.puff, q.x - rx, q.y - ry, 2 * rx, 2 * ry); }
    g.globalAlpha = 1;
    this.hemAt = [x0, w];
  }

  // What is seen of it over the tree as it is panned: `left` px of the tree are past the edge of the ground, `words` the boxes
  // of the words in px of the scrolled content.
  show(left, words) {
    const c = this.ctx, w = this.canvas.width, h = this.canvas.height, dx = this.ground - left;
    c.setTransform(1, 0, 0, 1, 0, 0);
    c.globalCompositeOperation = 'copy'; c.globalAlpha = 1;
    c.drawImage(this.raw, 0, 0);
    c.globalCompositeOperation = 'destination-out';
    for (const b of words) {
      const rx = (b.x1 - b.x0) / 2 + ROOM[0], ry = (b.y1 - b.y0) / 2 + ROOM[1], x = (b.x0 + b.x1) / 2 + dx, y = (b.y0 + b.y1) / 2;
      if (x + rx < this.ground || x - rx > this.W) continue;
      c.drawImage(this.hush, (x - rx) * SMALL, (y - ry) * SMALL, 2 * rx * SMALL, 2 * ry * SMALL);
    }
    if (this.hemAt) { c.globalAlpha = HEM; c.drawImage(this.hem, (this.hemAt[0] + dx) * SMALL, 0); c.globalAlpha = 1; }
    c.globalCompositeOperation = 'source-over';
    this.painted = (this.painted || 0) + 1;
  }

  // Whether it is time for the next picture.
  turn(now) {
    if (this.drawn && now < this.due) return false;
    const dt = this.drawn ? Math.min(0.1, (now - this.last) / 1000) : 0;
    this.last = now; this.due = Math.max(now - 500 / HZ, this.due) + 1000 / HZ;
    this.t += 0.7 * dt;
    this.curtains();
    return true;
  }
}

// The trunk's own line for the hem, from x = a to b in the tree's px.
export function trunkLine(a, b) { const pts = []; for (let x = a; x < b; x += 24) pts.push([x, axisAt(x) - 2]); if (b > a) pts.push([b, axisAt(b) - 2]); return { pts, half: coreAt((a + b) / 2) + 6 }; }
