// What the mascot leaves in the snow of the tree (treewinter.js): prints of its feet along the trunk and the branches, and
// the places a limb has shed its snow from when it lands there. They fill up again after a while. They are cut out of the
// snow as it lies on its canvas; the snow itself is kept beside it as long as something is missing from it.

import { clamp, ease } from './treemath.js';

const PRINTS = 90, PRINT_S = 16, FILLS = 5;     // prints kept on a piece of wood, s until one has gone, and s until it begins to fill
const HOLES = 44, HOLE_S = 15;                  // the same for the places snow fell from
const SHED = 26, OF = 9;                         // lumps that fall when it lands hard, and at most one for so many places where snow lies
const TAU = 2 * Math.PI, some = (a, b) => a + (b - a) * Math.random();
const stays = (t, all) => 1 - ease(clamp((t - FILLS) / (all - FILLS), 0, 1));

export class Marks {
  constructor(winter) { this.winter = winter; this.on = new Map(); this.since = 0; }   // piece → { prints, holes }

  at(key) { let m = this.on.get(key); if (!m) this.on.set(key, m = { prints: [], holes: [] }); return m; }
  clear() { if (!this.on.size) return; this.on.clear(); for (const c of this.winter.covers.values()) this.lay(c); }

  // A foot comes down at x on a piece of wood, the edge of which lies at y there.
  press(key, x, y, size = 1) {
    const { prints } = this.at(key);
    prints.push({ x, y, size, t: 0 });
    if (prints.length > PRINTS) prints.shift();
    this.redraw(key, x);
  }

  // It lands on a limb, `hard` from 0 to 1: snow falls off it in some places.
  shed(key, hard, drop) {
    const { holes } = this.at(key), covers = this.winter.seen(key), spots = covers.map((c) => this.spots(c)), all = spots.reduce((s, q) => s + q.length, 0), n = Math.min(HOLES - holes.length, Math.round(SHED * hard), Math.ceil(all / OF));
    if (!all) return;
    for (let i = 0; i < n; i++) {
      let j = Math.floor(Math.random() * all), l = 0;
      while (j >= spots[l].length) j -= spots[l++].length;
      const [x, y, up] = spots[l][j], late = some(0, 0.24), r = some(1.6, 4.3);
      holes.push({ x, y, up, r: r * 1.9 + 2.2, t: -late, tall: 0.9 * some(0.7, 1.3), a: some(0, 3) });
      drop(x, y, r, late);
    }
  }
  // Where snow lies in one of its canvases: the middle of it, and how far it is from there to its surface.
  spots(c) {
    if (c.spots) return c.spots;
    c.spots = [];
    for (const q of c.piles) for (let i = 1; i < q.n; i += 2) if (q.h[i] > 1.2 && (!q.own || q.own[i] === 1)) c.spots.push([q.x0 + i, q.y[i] - q.h[i] / 2, q.h[i] / 2 + 1]);
    return c.spots;
  }

  step(dt) {
    if (!this.on.size) return;
    this.since += dt;
    const due = this.since > 0.3;
    if (due) this.since = 0;
    for (const [key, m] of this.on) {
      let news = due;
      for (const p of m.prints) p.t += dt;
      for (const h of m.holes) { if (h.t < 0 && h.t + dt >= 0) news = true; h.t += dt; }
      if (!news) continue;
      m.prints = m.prints.filter((p) => p.t < PRINT_S); m.holes = m.holes.filter((h) => h.t < HOLE_S);
      if (!m.prints.length && !m.holes.length) this.on.delete(key);
      this.redraw(key);
    }
  }

  // Its canvases, or only the ones round x, once more.
  redraw(key, x = null) { for (const c of this.winter.seen(key)) if (x == null || (c.at && Math.abs((c.at[0] + c.at[2] / 2) / this.winter.stage.o.k - x) < c.at[2] / 2 / this.winter.stage.o.k + 12)) this.lay(c); }

  // A canvas with its snow (`fresh`: just drawn, without marks) gets the marks that lie in it.
  lay(c, fresh = false) {
    const m = this.on.get(c.key), { canvas } = c;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (fresh) c.whole = null;
    if (!m) {
      if (c.whole) { this.copy(ctx, c.whole); c.whole = null; }
      return;
    }
    if (c.whole) this.copy(ctx, c.whole);
    else { c.whole = document.createElement('canvas'); c.whole.width = canvas.width; c.whole.height = canvas.height; c.whole.getContext('2d').drawImage(canvas, 0, 0); }
    const { k, dpr, y0 } = this.winter.stage.o, s = k * dpr;
    ctx.setTransform(s, 0, 0, s, -c.at[0] * dpr, (y0 - c.at[1]) * dpr);
    ctx.globalCompositeOperation = 'destination-out'; ctx.fillStyle = '#000';
    // (a hole fills from below: the last of it is a notch in the surface)
    for (const h of m.holes) { const left = h.t < 0 ? 0 : stays(h.t, HOLE_S), r = h.r * left; if (r > 0.4) { ctx.beginPath(); ctx.ellipse(h.x, h.y - (1 - left) * h.up, r * 1.12, r * h.tall, h.a, 0, TAU); ctx.fill(); } }
    // a print: its shade in the snow, the dent, and the light on its rim
    const list = m.prints.map((p) => { const q = this.winter.snowAt(c, p.x, p.y); return q && q.h > 1.5 ? { x: p.x, y: q.y - q.h, left: stays(p.t, PRINT_S), r: 3.5 * p.size, d: 2.4 + 1.5 * p.size } : null; }).filter((p) => p && p.left > 0);
    const oval = (p, x, y, a = 0, b = TAU, dy = 0) => { ctx.beginPath(); ctx.ellipse(p.x, p.y + dy, x, y, 0, a, b); };
    ctx.globalCompositeOperation = 'source-atop';
    for (const p of list) { ctx.fillStyle = `rgba(74,98,140,${(0.62 * p.left).toFixed(2)})`; oval(p, p.r + 1.5, p.d * p.left + 1.7, 0, TAU, 0.6); ctx.fill(); }
    ctx.globalCompositeOperation = 'destination-out'; ctx.fillStyle = '#000';
    for (const p of list) { oval(p, p.r, p.d * p.left, 0, TAU, -0.7); ctx.fill(); }
    ctx.globalCompositeOperation = 'source-atop'; ctx.lineWidth = 0.9;
    for (const p of list) { ctx.strokeStyle = `rgba(255,255,255,${(0.75 * p.left).toFixed(2)})`; oval(p, p.r + 1.4, p.d * p.left + 1.3, 0.2, 1.25, -0.4); ctx.stroke(); }
    ctx.globalCompositeOperation = 'source-over';
  }
  copy(ctx, from) { ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.globalCompositeOperation = 'copy'; ctx.drawImage(from, 0, 0); ctx.globalCompositeOperation = 'source-over'; }
}
