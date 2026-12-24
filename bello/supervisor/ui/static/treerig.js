// The body of the mascot in the tree view (treejumper.js says where it goes): the pixel brain, lit from the upper left like
// the wood is, with weight. Its feet stay where they stand until their turn comes, its hands lag behind on springs, and a
// squash swings back. Drawn on a canvas, `u` px for each pixel of the brain.

import { MASK, ZZ } from './mascot.js';
import { clamp, mix } from './treemath.js';
import { Hat } from './treehat.js';

const SKIN = ['#2b6d99', '#3f9fc6', '#6fd3e6', '#a4eef5', '#d9fbfd', '#f6ffff'], INK = '#082029', DARK = 'rgba(6,20,27,.86)';
// Where the hands are, from the middle of the body, in units.
const ARMS = { down: [9.2, 3.2], up: [8.6, -6.4], wide: [10.6, -1.5], lap: [6.6, 5.0], hold: [6.0, 6.6] };
const LEG = 3.7;                   // units from the feet to the body
const EACH = 1 / 60;               // s: the springs are worked out in steps no longer than this

const isPx = (x, y) => y >= 0 && y < 10 && x >= 0 && x < 13 && MASK[y][x] === 'x';

// How bright a pixel of the body is: a round body, lit by the way its surface looks.
function shade(x, y) {
  const nx = (x - 6) / 7.2, ny = (y - 4.6) / 6.2, nz = Math.sqrt(Math.max(0, 1 - nx * nx - ny * ny));
  let l = 0.10 + 0.98 * Math.max(0, -0.42 * nx - 0.60 * ny + 0.68 * nz);
  if (!isPx(x, y - 1)) l += 0.16;
  if (!isPx(x - 1, y)) l += 0.05;
  if (!isPx(x, y + 1)) l -= 0.14;
  if (x === 6 && y <= 3) l -= 0.30; else if (x === 6 && y === 9) l -= 0.06;   // the crease between the two halves
  if ((x === 3 || x === 9) && y === 2) l += 0.05;
  return clamp(l, 0, 0.9999);
}
function skin(l) {
  const at = l * (SKIN.length - 1), i = Math.floor(at), rgb = (h) => [1, 3, 5].map((k) => parseInt(h.slice(k, k + 2), 16)), a = rgb(SKIN[i]), b = rgb(SKIN[i + 1]);
  return `rgb(${a.map((v, k) => Math.round(mix(v, b[k], at - i))).join(',')})`;
}

// The body with its dark outline, without eyes: 17 by 14 units, its middle at (8.5, 7).
function bodyPicture(u, dpr) {
  const k = u * dpr, c = document.createElement('canvas'), g = c.getContext('2d');
  c.width = Math.ceil(17 * k); c.height = Math.ceil(14 * k);
  const at = (v) => Math.round((v + 2) * k), box = (x, y, color) => { g.fillStyle = color; g.fillRect(at(x), at(y), at(x + 1) - at(x), at(y + 1) - at(y)); };
  for (let y = -1; y <= 10; y++) for (let x = -1; x <= 13; x++) if (!isPx(x, y) && (isPx(x - 1, y) || isPx(x + 1, y) || isPx(x, y - 1) || isPx(x, y + 1))) box(x, y, DARK);
  for (let y = 0; y < 10; y++) for (let x = 0; x < 13; x++) if (isPx(x, y)) box(x, y, skin(shade(x, y)));
  return c;
}

export class Rig {
  constructor(u, dpr) {
    this.x = 0; this.y = 0;                              // between the feet
    this.phi = 0; this.vphi = 0; this.phiT = 0;          // how far it leans, and wants to
    this.q = 0; this.qv = 0;                             // how far it is squashed (stretched below 0)
    this.low = 0; this.lowT = 0;                         // how far it has sat down, in units
    this.vx = 0; this.vy = 0;
    this.f = [{ x: 0, y: 0, on: true }, { x: 0, y: 0, on: true }];
    this.h = [{ x: 0, y: 0, vx: 0, vy: 0 }, { x: 0, y: 0, vx: 0, vy: 0 }];
    this.arm = 'down'; this.swing = 0;
    this.eye = { x: 0, y: 0, tx: 0, ty: 0 }; this.blink = 2; this.mood = 'open';   // open, shut, joy
    this.sheet = 0; this.sheetT = 0;                     // the sheet it reads: how much of it is there
    this.zs = false;
    this.hat = null;                                     // (in winter: treehat.js)
    this.size(u, dpr);
  }
  size(u, dpr) { if (u === this.u && dpr === this.dpr) return; this.u = u; this.dpr = dpr; this.pic = bodyPicture(u, dpr); if (this.hat) this.wear(true); }
  wear(hat) { this.hat = hat ? new Hat(this, isPx) : null; if (hat) this.hat.put(); }

  put(x, y) {
    this.x = x; this.y = y;
    this.phi = this.vphi = this.phiT = this.q = this.qv = this.vx = this.vy = 0;
    this.low = this.lowT; this.sheet = this.sheetT;
    this.stand(2.6);
    this.hands(0);
    if (this.hat) this.hat.put();
  }
  stand(wide) { this.f.forEach((f, i) => { f.x = this.x + (i ? 1 : -1) * wide * this.u; f.y = this.y; f.on = true; }); }

  // The middle of the body.
  mid() { const h = (LEG - this.low + 5) * this.u * (1 - this.q); return [this.x + Math.sin(this.phi) * h, this.y - Math.cos(this.phi) * h]; }

  // The hands follow the body on springs (dt 0: they are there).
  hands(dt) {
    const u = this.u, [bx, by] = this.mid(), arm = ARMS[this.arm] || ARMS.down, ca = Math.cos(this.phi), sa = Math.sin(this.phi);
    this.h.forEach((h, i) => {
      const s = i ? 1 : -1;
      let ax = s * arm[0] * u, ay = arm[1] * u;
      if (this.swing) { ay += s * Math.sin(this.swing) * 2.6 * u; ax -= s * Math.abs(Math.sin(this.swing)) * 0.6 * u; }
      const tx = bx + ax * ca - ay * sa, ty = by + ax * sa + ay * ca;
      if (!dt) { h.x = tx; h.y = ty; h.vx = h.vy = 0; return; }
      h.vx += ((tx - h.x) * 260 + (this.vx * 0.82 - h.vx) * 21) * dt; h.vy += ((ty - h.y) * 260 + (this.vy * 0.82 - h.vy) * 21) * dt;
      h.x += h.vx * dt; h.y += h.vy * dt;
      const dx = h.x - bx, dy = h.y - by, d = Math.hypot(dx, dy), most = 13.5 * u;
      if (d > most) { h.x = bx + (dx / d) * most; h.y = by + (dy / d) * most; }
    });
  }

  // What swings, goes on for `dt` seconds.
  step(dt) {
    for (let left = dt; left > 1e-6; left -= EACH) {
      const d = Math.min(left, EACH), e = this.eye;
      this.qv += (-this.q * 420 - this.qv * 19) * d; this.q = clamp(this.q + this.qv * d, -0.30, 0.42);
      this.vphi += ((this.phiT - this.phi) * 190 - this.vphi * 20) * d; this.phi += this.vphi * d;
      this.low += (this.lowT - this.low) * Math.min(1, d * 14);
      this.sheet += clamp(this.sheetT - this.sheet, -d * 6, d * 6);
      e.x += (e.tx - e.x) * Math.min(1, d * 16); e.y += (e.ty - e.y) * Math.min(1, d * 16);
      this.blink -= d;
      if (this.blink < -0.12) this.blink = 1.6 + Math.random() * 3;
      this.hands(d);
      if (this.hat) this.hat.step(d);
    }
  }

  draw(c) {
    const u = this.u, [bx, by] = this.mid(), ph = this.phi, cp = Math.cos(ph), sp = Math.sin(ph), sy = 1 - this.q, sx = 1 + this.q * 0.75;
    const from = (ox, oy) => [bx + ox * cp - oy * sp, by + ox * sp + oy * cp];
    c.save();
    c.lineCap = 'butt';
    // legs, from the hip to where the foot stands
    for (const pass of [0, 1]) {
      this.f.forEach((f, i) => {
        const [hx, hy] = from((i ? 1 : -1) * 2.6 * u * sx, 4.2 * u * sy), dx = f.x - hx, dy = f.y - hy, d = Math.hypot(dx, dy) || 1, k = Math.min(1, (6 * u) / d);
        c.beginPath(); c.moveTo(hx, hy); c.lineTo(hx + dx * k, hy + dy * k);
        c.lineWidth = pass ? 2 * u : 4 * u; c.strokeStyle = pass ? (i ? '#3d9fc4' : '#58bfd8') : DARK;
        c.stroke();
      });
    }
    c.save();
    c.translate(bx, by); c.rotate(ph); c.scale(sx, sy);
    c.drawImage(this.pic, -8.5 * u, -7 * u, 17 * u, 14 * u);
    this.face(c);
    if (this.sheet > 0.02) this.paper(c);
    c.restore();
    // arms: a wire and an open square hand
    for (const pass of [0, 1]) {
      this.h.forEach((h, i) => {
        const s = i ? 1 : -1, [x0, y0] = from(s * 6.2 * u * sx, 0.6 * u), a = Math.atan2(h.y - y0, h.x - x0);
        c.beginPath(); c.moveTo(x0, y0);
        c.quadraticCurveTo((x0 + h.x) / 2 + s * 0.8 * u, (y0 + h.y) / 2 + 0.8 * u, h.x - Math.cos(a) * 1.4 * u, h.y - Math.sin(a) * 1.4 * u);
        c.lineWidth = pass ? u * 0.95 : u * 2.6; c.strokeStyle = pass ? '#8fdcec' : DARK;
        c.stroke();
        c.save();
        c.translate(h.x, h.y); c.rotate(ph * 0.6 + (this.arm === 'hold' ? 0 : (s > 0 ? a : a - Math.PI) * 0.25));
        c.lineWidth = pass ? u : u * 2.6; c.lineJoin = 'miter'; c.strokeStyle = pass ? '#d9fbfd' : DARK;
        c.strokeRect(-u, -u, 2 * u, 2 * u);
        c.restore();
      });
    }
    if (this.hat) this.hat.draw(c);
    if (this.zs) { c.fillStyle = '#9FDDE6'; for (const [x, y] of ZZ) c.fillRect(this.x + (x - 7) * u * 0.8, this.y + (y - 13) * u * 0.8, u * 0.8 + 0.2, u * 0.8 + 0.2); }
    c.restore();
  }

  face(c) {
    const u = this.u, ex = this.eye.x * u, ey = this.eye.y * u;
    for (const s of [-1, 1]) {
      const x = (s < 0 ? -4.5 : 1.5) * u + ex, y = -u + ey;
      c.fillStyle = INK;
      if (this.mood === 'joy') { c.fillRect(x, y + 2 * u, u, u); c.fillRect(x + u, y + u, u, u); c.fillRect(x + 2 * u, y + 2 * u, u, u); continue; }
      if (this.mood === 'shut' || this.blink < 0) { c.fillRect(x, y + 1.6 * u, 3 * u, u); continue; }
      c.fillRect(x, y, 3 * u, 3 * u);
      c.fillStyle = 'rgba(214,250,255,.9)';
      c.fillRect(x + (ex > 0.2 * u ? 1.7 : 0.3) * u, y + 0.3 * u, u * 0.9, u * 0.9);
    }
  }

  // The small sheet it reads, between its hands.
  paper(c) {
    const u = this.u, h = 6.2 * this.sheet, y0 = 3.6 * u, w = 5.2 * u;
    c.save();
    // (it leans away from it: narrower at its top)
    const page = (more) => { c.beginPath(); c.moveTo(-w * 0.86 - more, y0 - more); c.lineTo(w * 0.86 + more, y0 - more); c.lineTo(w + more, y0 + h * u + more); c.lineTo(-w - more, y0 + h * u + more); c.closePath(); c.fill(); };
    c.fillStyle = DARK; page(0.9 * u);
    c.fillStyle = '#f4fafb'; page(0);
    c.fillStyle = '#8aa1a8';
    for (const [k, x, l] of [[1.1, -3.3, 4.2], [2.5, -3.4, 6.8], [3.9, -3.6, 5.6], [5.1, -3.7, 3.2]]) if (k + 0.6 < h) c.fillRect(x * u, y0 + k * u, l * u, 0.6 * u);
    c.restore();
  }
}

// The mascot by itself, at rest in one of its poses, on a canvas of w by h px (the help, the details of a step).
export function rigPicture(pose, u, w, h, hat = false) {
  const c = document.createElement('canvas'), dpr = Math.min(3, window.devicePixelRatio || 1), g = c.getContext('2d'), rig = new Rig(u, dpr);
  c.width = Math.round(w * dpr); c.height = Math.round(h * dpr);
  c.className = 'mascotSprite'; c.setAttribute('aria-hidden', 'true');
  Object.assign(c.style, { width: w + 'px', height: h + 'px' });
  poseRig(rig, pose);
  if (hat) rig.wear(true);
  rig.put(w / 2, h - 1.2 * u);
  rig.blink = 9;
  rig.step(0.6);
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  rig.draw(g);
  return c;
}

// How it is at rest: `sit` looks round, `read` has the sheet, `happy` its arms up, `nap` sleeps.
export function poseRig(rig, pose) {
  rig.arm = { read: 'hold', happy: 'up' }[pose] || 'lap';
  rig.mood = pose === 'nap' ? 'shut' : pose === 'happy' ? 'joy' : 'open';
  rig.lowT = pose === 'happy' ? 0 : 1.4;
  rig.sheetT = pose === 'read' ? 1 : 0;
  rig.zs = pose === 'nap';
  rig.phiT = 0; rig.swing = 0;
  if (pose === 'read') { rig.eye.tx = 0; rig.eye.ty = 1; }
}
