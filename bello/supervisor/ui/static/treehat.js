// The red hat the mascot of the tree wears in winter (treerig.js): drawn with the same pixels and the same light as its
// body, and with a weight of its own. It stays behind when the body moves on, lifts when it falls, and its pompom hangs from
// its tip on a spring.

import { clamp, mix } from './treemath.js';

const RED = ['#7a1c1b', '#ab2b28', '#dc4139', '#f4695c', '#ffa596'], FUR = ['#8fa6c2', '#c3d2e3', '#e9f0f8', '#ffffff', '#ffffff'], DARK = '6,20,27';
// Its pixels, over those of the body: row TOP is its uppermost one, row 0 the body's. r: cloth, f: fur.
const TOP = -5, ROWS = ['......rrrr...', '.....rrrrrrr.', '....rrrrrrrrr', '...rrrrrrr.rr', '..rrrrrrrrr..', '.fffffffffff.', '.fffffffffff.'];
const BALL = { x: 13.1, y: -1.2, r: 1.5 };          // where the pompom hangs, and how large it is

const at = (x, y) => (y >= TOP && y < TOP + ROWS.length && x >= 0 && x < 13 && ROWS[y - TOP][x] !== '.' ? ROWS[y - TOP][x] : '');
function tone(cloth, l) {
  const k = clamp(l, 0, 0.9999) * (cloth.length - 1), i = Math.floor(k), rgb = (h) => [1, 3, 5].map((c) => parseInt(h.slice(c, c + 2), 16)), a = rgb(cloth[i]), b = rgb(cloth[i + 1]);
  return `rgb(${a.map((v, c) => Math.round(mix(v, b[c], k - i))).join(',')})`;
}
// A small picture of w by h units, painted pixel by pixel: box(x, y, colour), from (-1, -1) on.
function picture(w, h, k, paint) {
  const c = document.createElement('canvas'), g = c.getContext('2d'), p = (v) => Math.round((v + 1) * k);
  c.width = Math.ceil(w * k); c.height = Math.ceil(h * k);
  paint((x, y, color) => { g.fillStyle = color; g.fillRect(p(x), p(y), p(x + 1) - p(x), p(y + 1) - p(y)); });
  return c;
}
const lit = (nx, ny) => -0.44 * nx - 0.56 * ny + 0.68 * Math.sqrt(Math.max(0, 1 - nx * nx - ny * ny));

export class Hat {
  constructor(rig, isPx) {
    this.rig = rig;
    this.up = 0; this.vUp = 0; this.lean = 0; this.vLean = 0; this.was = 0;      // how far it has lifted (px) and leans, against the head
    this.ball = null;
    this.draws(isPx);
  }

  draws(isPx) {
    const { u, dpr } = this.rig, H = ROWS.length;
    this.u = u; this.dpr = dpr;
    this.pic = picture(15, H + 2, u * dpr, (box) => {
      for (let y = TOP - 1; y <= TOP + H; y++) {
        for (let x = -1; x <= 13; x++) {
          const c = at(x, y);
          if (!c) { if (at(x - 1, y) || at(x + 1, y) || at(x, y - 1) || at(x, y + 1)) box(x, y - TOP, `rgba(${DARK},${isPx(x, y) ? 0.34 : 0.86})`); continue; }
          let l = 0.16 + 0.92 * Math.max(0, lit((x - 6) / 7.4, (y - TOP - H * 0.55) / (H * 0.78)));
          l += (at(x, y - 1) ? 0 : 0.15) + (at(x - 1, y) ? 0 : 0.06) - (at(x, y + 1) ? 0 : 0.10) - (at(x + 1, y) ? 0 : 0.06);
          box(x, y - TOP, tone(c === 'r' ? RED : FUR, l));
        }
      }
    });
    const n = Math.round(BALL.r * 2), m = (n - 1) / 2, on = (x, y) => x >= 0 && y >= 0 && x < n && y < n && Math.hypot(x - m, y - m) <= BALL.r + 0.15;
    this.fluff = picture(n + 2, n + 2, u * dpr, (box) => {
      for (let y = -1; y <= n; y++) for (let x = -1; x <= n; x++) { if (on(x, y)) box(x, y, tone(FUR, 0.18 + 0.95 * lit((x - m) / (BALL.r + 0.5), (y - m) / (BALL.r + 0.5)))); else if (on(x - 1, y) || on(x + 1, y) || on(x, y - 1) || on(x, y + 1)) box(x, y, `rgba(${DARK},.7)`); }
    });
    this.fluffAt = (n + 2) * u;
  }

  // Where its tip is, on the page.
  tip() {
    const R = this.rig, u = R.u, [bx, by] = R.mid(), a = R.phi + this.lean, ox = (BALL.x - 6.5) * u * (1 + R.q * 0.75), oy = (BALL.y - 5) * u * (1 - R.q) + this.up;
    return [bx + ox * Math.cos(a) - oy * Math.sin(a), by + ox * Math.sin(a) + oy * Math.cos(a)];
  }

  // At rest where the body is.
  put() { this.up = this.vUp = this.lean = this.vLean = 0; this.was = this.rig.vx; const [x, y] = this.tip(); this.ball = { x, y: y + 0.7 * this.rig.u, vx: 0, vy: 0 }; }

  step(dt) {
    const R = this.rig, u = R.u, gain = (R.vx - this.was) / Math.max(dt, 0.004), s = u / 2.5;
    this.was = R.vx;
    this.vUp += ((-clamp((R.vy / s) * 0.010, -1.5, 5.2) * s - this.up) * 330 - this.vUp * 19) * dt; this.up = clamp(this.up + this.vUp * dt, -2.6 * u, 0.5 * u);
    this.vLean += ((-clamp((R.vx * 0.00042 + gain * 0.00006) / s, -0.16, 0.16) - this.lean) * 300 - this.vLean * 17) * dt; this.lean += this.vLean * dt;
    const [x, y0] = this.tip(), y = y0 + 0.7 * u, p = this.ball, most = 1.7 * u;
    p.vx += ((x - p.x) * 420 + (R.vx - p.vx) * 17) * dt; p.vy += ((y - p.y) * 420 + (R.vy - p.vy) * 17) * dt;
    p.x += p.vx * dt; p.y += p.vy * dt;
    const d = Math.hypot(p.x - x, p.y - y);
    if (d > most) { p.x = x + ((p.x - x) / d) * most; p.y = y + ((p.y - y) / d) * most; }
  }

  draw(c) {
    const R = this.rig, u = R.u, [bx, by] = R.mid();
    c.save();
    c.translate(bx, by); c.rotate(R.phi + this.lean); c.translate(0, this.up); c.scale(1 + R.q * 0.75, 1 - R.q);
    c.drawImage(this.pic, -7.5 * u, (TOP - 6) * u, 15 * u, (ROWS.length + 2) * u);
    c.restore();
    c.drawImage(this.fluff, this.ball.x - this.fluffAt / 2, this.ball.y - this.fluffAt / 2, this.fluffAt, this.fluffAt);
  }
}
