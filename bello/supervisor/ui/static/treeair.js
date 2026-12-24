// What is in the air of the tree view in winter (treewinter.js): slow flakes in three depths, small ones far away, big soft
// ones close by, and the lumps of snow that fall off a limb (treemarks.js). All of it keeps off the words.
//
// The flakes belong to the view, not to the tree: when that is panned they move along a little, the close ones more than
// the far ones. They are drawn thirty times a second on two canvases that stay where the view is: one over the tree and
// its snow, under the steps, and one over the ground, under the names.

import { Rng, clamp, ease } from './treemath.js';

const HZ = 30;                              // pictures a second
const MANY = 128 / (1540 * 688), MOST = 220;   // flakes for each px of the view, and at most
const SHARES = [58 / 128, 116 / 128];       // of them far away, and up to the middle
const ALONG = [0.55, 0.8, 1.2];             // how far they move along when the tree is panned
const STRIP = 48;                           // px beside the ground where the tree has faded out before it (treestage.js drawVeil)
const QUIET = 0.12, ROUND = 14;             // how much of a flake is left over words, and px round them where it fades
const TAU = 2 * Math.PI, { sin, cos } = Math, some = (a, b) => a + (b - a) * Math.random();

function picture(n, draw) { const c = document.createElement('canvas'); c.width = c.height = n; draw(c.getContext('2d')); return c; }
const dot = (n, rgb, a, soft) => picture(n, (g) => { const h = n / 2, q = g.createRadialGradient(h, h, 0, h, h, h); q.addColorStop(0, `rgba(${rgb},${a})`); q.addColorStop(soft, `rgba(${rgb},${a * 0.86})`); q.addColorStop(1, `rgba(${rgb},0)`); g.fillStyle = q; g.fillRect(0, 0, n, n); });

export class Air {
  // `over`: the canvas over the tree, `aside`: the one over the ground.
  constructor(over, aside) {
    this.over = over; this.aside = aside;
    this.flakes = []; this.lumps = []; this.words = [];
    this.t = 0; this.due = 0; this.last = 0; this.size = ''; this.left = 0; this.top = 0; this.panned = false;
    this.far = dot(16, '222,234,252', 0.95, 0.3); this.near = dot(48, '236,243,255', 0.8, 0.12);
    // a flake is a clump of a few soft lumps
    const rng = new Rng('flakes');
    this.clumps = Array.from({ length: 7 }, (_, i) => picture(48, (g) => {
      const n = 5 + (i % 3);
      for (let j = 0; j < n; j++) {
        const a = (j / n) * TAU + rng.range(-0.4, 0.4), d = j ? rng.range(4, 9) : 0, r = rng.range(6, 10), x = 24 + cos(a) * d, y = 24 + sin(a) * d, q = g.createRadialGradient(x - 1.5, y - 2, 0, x, y, r);
        q.addColorStop(0, 'rgba(255,255,255,.95)'); q.addColorStop(0.55, 'rgba(238,245,255,.72)'); q.addColorStop(1, 'rgba(214,229,250,0)');
        g.fillStyle = q; g.beginPath(); g.arc(x, y, r, 0, TAU); g.fill();
      }
    }));
  }

  // The view: W by H px, the ground `ground` px wide with its edge at edge(y), `words` the boxes of the words over the tree in
  // px of the scrolled content and `names` those over the ground; `seed`: the run's own, for where the flakes are at first.
  fit({ W, H, ground, edge, y0, words, names, seed }) {
    Object.assign(this, { W, H, ground, edge, y0, words, names });
    const key = [W, H, ground].join();
    if (key === this.size) return;
    this.size = key;
    const set = (c, w) => { c.width = Math.max(1, Math.round(w)); c.height = Math.max(1, Math.round(H)); Object.assign(c.style, { width: c.width + 'px', height: c.height + 'px' }); };
    set(this.over, W - ground); set(this.aside, ground + STRIP);
    const rng = new Rng('air' + seed), n = Math.min(MOST, Math.round(MANY * W * H));
    this.flakes = Array.from({ length: n }, (_, i) => this.flake(i / n < SHARES[0] ? 0 : i / n < SHARES[1] ? 1 : 2, (a, b) => rng.range(a, b), true));
  }

  flake(z, range, any = false) {
    const f = z === 0 ? { r: range(1, 1.8), v: range(10, 17), a: range(0.35, 0.65), s: range(4, 9) }
      : z === 1 ? { r: 2.2 + 2.5 * range(0, 1) ** 1.7, v: range(18, 29), a: range(0.72, 0.96), s: range(9, 18) }
        : { r: range(7, 12), v: range(34, 48), a: range(0.15, 0.25), s: range(14, 26) };
    return { z, ...f, x: range(-30, this.W + 30), y: any ? range(-20, this.H + 12) : range(-60, -14), p: range(0, TAU), w: range(0.35, 0.8), pic: Math.floor(range(0, 6.99)), turn: range(0, TAU), spin: range(-0.5, 0.5) };
  }

  // The tree is panned: `left` and `top` px of it are out of view.
  look(left, top) {
    if (left === this.left && top === this.top) return;
    const round = this.W + 60;
    for (const f of this.flakes) { f.x -= (left - this.left) * ALONG[f.z]; f.x -= Math.floor((f.x + 30) / round) * round; f.y -= (top - this.top) * ALONG[f.z]; }
    this.left = left; this.top = top; this.panned = true;
  }

  // A lump falls from a place of the scrolled content, `late` s from now, with a few crumbs.
  drop(x, y, r, late) {
    this.lumps.push({ x, y, vx: some(-14, 14), vy: some(0, 26), r, t: -late, pic: Math.floor(some(0, 6.99)), a: some(0, TAU) });
    for (let i = 0; i < 2; i++) this.lumps.push({ x: x + some(-5, 5), y: y + some(-3, 3), vx: some(-20, 20), vy: some(0, 20), r: some(0.7, 1.3), t: -late - some(0, 0.1), pic: -1, a: 0 });
  }

  step(dt) {
    const wind = 9 + 7 * sin(this.t * 0.17) + 4 * sin(this.t * 0.43 + 1), { W, H } = this;
    this.t += dt;
    for (const f of this.flakes) {
      f.y += f.v * dt; f.x += (wind * (0.4 + f.z * 0.45) + cos(this.t * f.w + f.p) * f.s) * dt; f.turn += f.spin * dt;
      if (f.y > H + 16 || f.x > W + 40 || f.x < -40) { Object.assign(f, this.flake(f.z, some)); if (wind > 6 && Math.random() < 0.2) { f.x = -24; f.y = some(0, 0.8 * H); } }
    }
    for (const f of this.lumps) {
      f.t += dt;
      if (f.t < 0) continue;
      const small = f.pic < 0;
      f.vy += (400 - f.vy * (small ? 5.5 : 1.5)) * dt; f.vx += (wind - f.vx) * dt * (small ? 3 : 0.8);
      f.x += f.vx * dt; f.y += f.vy * dt;
    }
    if (this.lumps.length) this.lumps = this.lumps.filter((f) => f.t < (f.pic < 0 ? 1.7 : 1.5));
  }

  // How much is seen of something at a place: little over a word. (`boxes`: [x0, y0, x1, y1] in px of the view.)
  calm(boxes, x, y, r = 0) {
    let k = 1;
    for (const b of boxes) { const d = Math.max(b[0] - x, x - b[2], b[1] - y, y - b[3]) - r; if (d < ROUND) k = Math.min(k, QUIET + (1 - QUIET) * clamp(d / ROUND, 0, 1)); }
    return k;
  }

  paint() {
    const { ground, left, top, over, aside } = this, dx = ground - left, split = left > 20 ? ground + STRIP : ground, H = over.height, shift = [[over, ground, split, Infinity], [aside, 0, -Infinity, split]];
    const boxes = this.words.map((b) => [b.x0 + dx, b.y0 - top, b.x1 + dx, b.y1 - top]).filter((b) => b[2] > 0 && b[0] < this.W).concat(this.names.map((b) => [b[0], b[1] - top, b[2], b[3] - top]));
    for (const [canvas, x0, from, to] of shift) {
      const c = canvas.getContext('2d');
      c.setTransform(1, 0, 0, 1, 0, 0);
      c.clearRect(0, 0, canvas.width, H);
      c.save();
      c.beginPath(); c.rect(Math.max(from, x0) - x0, 0, Math.min(to, x0 + canvas.width) - Math.max(from, x0), H); c.clip();
      if (canvas === over) for (const f of this.lumps) {
        if (f.t < 0) continue;
        const x = f.x + dx, y = f.y - top, a = clamp(1.5 - f.t, 0, 1) * this.calm(boxes, x, y);
        if (f.pic < 0) { c.globalAlpha = a * 0.8; c.drawImage(this.far, x - x0 - f.r * 1.6, y - f.r * 1.6, f.r * 3.2, f.r * 3.2); continue; }
        const r = f.r * 1.75 * (1 + 0.25 * f.t);
        c.globalAlpha = a;
        this.turned(c, this.clumps[f.pic], x - x0, y, r, f.a + f.t * 2);
      }
      for (const f of this.flakes) {
        const r = f.z === 0 ? f.r * 1.5 : f.z === 1 ? f.r * 1.7 : f.r;
        if (f.x + 1.5 * r < from || f.x - 1.5 * r > to) continue;
        // (over the ground they are fainter)
        c.globalAlpha = f.a * this.calm(boxes, f.x, f.y, f.z === 2 ? 5 : 0) * (1 - (f.z ? 0.5 : 0.75) * ease((this.edge(f.y + top - this.y0) + 3 - f.x) / 6));
        if (f.z === 1) this.turned(c, this.clumps[f.pic], f.x - x0, f.y, r, f.turn); else c.drawImage(f.z ? this.near : this.far, f.x - x0 - r, f.y - r, 2 * r, 2 * r);
      }
      c.restore();
    }
    this.panned = false;
    this.painted = (this.painted || 0) + 1;
  }
  turned(c, pic, x, y, r, a) { c.setTransform(cos(a), sin(a), -sin(a), cos(a), x, y); c.drawImage(pic, -r, -r, 2 * r, 2 * r); c.setTransform(1, 0, 0, 1, 0, 0); }

  // Every frame: the next picture when it is due, or at once when the tree is panned.
  tick(now) {
    if (!this.size || (now < this.due && !this.panned)) return;
    const dt = this.last ? clamp((now - this.last) / 1000, 0, 0.08) : 0;
    this.last = now; this.due = Math.max(now - 500 / HZ, this.due) + 1000 / HZ;
    this.step(dt);
    this.paint();
  }
  // One picture that stands still.
  still() { if (!this.size) return; this.lumps = []; this.last = 0; this.paint(); }
}
