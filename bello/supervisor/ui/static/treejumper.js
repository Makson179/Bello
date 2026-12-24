// The mascot of the tree view: a small body with weight (treerig.js) that belongs to the newest step of the run. As soon
// as one appears it goes there: it runs along the upper edge of the trunk and of the helpers' branches, and jumps from step
// to step on the limbs of the checks, a thrown body under gravity (treeways.js says which way). In a fast replay it takes
// the direct way and skips steps, so it is never far behind. Where it is, the wood shines. What it does at a step, asking
// it, its line in the details and the setting that hides it are mascot.js's, the mascot of the view in rows.
//
// It asks for frames only while something of it moves. While it sits it breathes, twenty pictures a second; asleep, out of
// sight or on a page that shows no motion it asks for none.

import { Mascot, activity } from './mascot.js';
import { run, still, stop } from './motion.js';
import { roleColor } from './treenodes.js';
import { Rig, poseRig, rigPicture } from './treerig.js';
import { Ways } from './treeways.js';
import { clamp, ease, mix } from './treemath.js';

const UNIT = 2.5;                              // px each of its pixels has, on a tree with steps of their own size
const GRAVITY = 1500, FAST = 215, MOST = 1100; // px/s², px/s: how fast it runs at least, and at most on a far way
const TAKES = 2.6;                             // s a far run takes
const HURRY = 10;                              // a replay this many times as fast: the direct way
const WINDOW = 420, REST = 170;                // px: the canvas it is drawn on while it moves and while it sits
const LIGHT = 92, LIT = 0.8;                   // px around it in which the wood shines, and how much
const BREATH = 50;                             // ms between two pictures of it while it sits
const NAP_PAUSED = 5000, NAP_ENDED = 6500, GLAD = 2400, READS = 6000;   // ms until it sleeps, how long it is glad, how long it reads
const SPARK = '190,240,255', DUST = '170,225,255';
const TAU = 2 * Math.PI, frac = (v) => v - Math.floor(v), some = (a, b) => a + (b - a) * Math.random();

export class Jumper extends Mascot {
  constructor(graph) {
    super(graph);
    this.hat = false;
    this.R = null; this.ways = null;
    this.moves = []; this.cur = null;          // what is left of its way, and the move it is at
    this.spot = null;                          // the place it stands on (treeways.js)
    this.then = '';                            // where to go on to when it has landed
    this.speed = 0; this.gait = 0; this.rested = 0; this.quick = false;
    this.bits = [];                            // the leaves and sparks that fly off
    this.lull = 0; this.odd = false; this.litAt = '';
    document.addEventListener('visibilitychange', () => { if (!document.hidden) this.breathe(); });
  }

  unit() { const k = this.geo ? this.geo.ks : 1; return Math.round(UNIT * (k > 0.88 && k < 1.12 ? 1 : clamp(k, 0.45, 1.35)) * 20) / 20; }
  heightAt() { return 14.2 * this.unit(); }
  picture(pose) { return rigPicture(pose, 2, 46, 38); }

  // ---- its canvases ----------------------------------------------------------------------------------------------------------
  // The light on the wood lies under the steps, it itself over them; both in the tree's px, so they scroll with it.
  ensure() {
    const svg = this.graph.svg, host = svg && svg.parentNode;
    if (!host) return false;
    if (!this.root) {
      const make = (cls) => { const c = document.createElement('canvas'); c.className = cls; c.setAttribute('aria-hidden', 'true'); c.width = c.height = 1; return c; };
      this.root = make('mascot tJumper'); this.root.id = 'mascot';
      this.light = make('tJumperLight');
      this.mover = this.root;
      this.graph.scroll.addEventListener('scroll', () => { if (this.away && this.inView()) this.breathe(); }, { passive: true });
    }
    const lid = (this.graph.stage && this.graph.stage.lid) || svg;
    if (this.light.nextSibling !== lid) host.insertBefore(this.light, lid);
    if (this.root.previousSibling !== svg) svg.after(this.root);
    for (const c of [this.root, this.light]) c.style.display = this.show ? '' : 'none';
    return true;
  }

  // ---- where it belongs ---------------------------------------------------------------------------------------------------------
  // The newest step that is there: a check counts once it has decided, until then its own steps do.
  target(geo) {
    let best = null;
    for (const n of geo.nodes) if (!n.step.live && (!best || n.step.t >= best.step.t)) best = n;
    return (best || geo.nodes[geo.nodes.length - 1] || { id: '' }).id;
  }

  // The place at a step where it sits: over the step on a level piece of wood, a little to its left when a number stands at
  // its right, and free of words.
  seatOf(id) {
    const p = this.ways.stand(id);
    if (!p || p.on !== 'wood') return p;
    const u = this.unit(), k = this.geo.k, w = this.ways.wood(p.way), words = this.geo.captions, look = this.ways.nodes.get(id).look;
    const free = (box, list) => !list.some((c) => c.x0 < box[2] && c.x1 > box[0] && c.y0 < box[3] && c.y1 > box[1]), rows = this.geo.winter ? words.flatMap((c) => this.rowsOf(c)) : [];
    for (const off of [look.count ? -4.5 : 0, -9, 9, -13, 13, -18, 18, ...(rows.length ? [-21, 21] : []), -24, 24, -30, 30]) {
      const q = { ...p, x: p.x + (off * u) / k };
      if (q.x < w.from || q.x > w.to + 30) continue;
      const [x, y] = this.ways.spot(q);
      if (free([x - 11 * u, y - 14.5 * u, x + 11 * u, y - u], words) && free([x - 7 * u, y - 20 * u, x + 8.5 * u, y - 13 * u], rows)) return q;   // (its hat too)
    }
    return p;
  }
  // The words of a caption and the time under them, as boxes of their own: the time takes less room.
  rowsOf(c) {
    const { k } = this.geo, y = c.y0 + 20 * c.lines.length * k, w = 7.4 * c.time.length * k, x = c.align === 'right' ? c.x1 - w : c.align === 'left' ? c.x0 : (c.x0 + c.x1 - w) / 2;
    return c.time ? [{ x0: c.x0, x1: c.x1, y0: c.y0, y1: y }, { x0: x, x1: x + w, y0: y, y1: c.y1 }] : [c];
  }

  nodeAt(id, now) {
    const n = this.net && this.net.byId.get(id), rec = n && this.graph.nodeRecs.get(id);
    if (!n) return null;
    return rec ? { n, x: rec.n.x + (rec.dx ? rec.dx.at(now) : 0), y: rec.n.y + (rec.track ? rec.track.d : 0) } : { n, x: n.x, y: n.y };
  }
  // A place on the page as things are drawn just now (a step on its way with its branch).
  spotAt(p, now) {
    if (p.on === 'step') { const at = this.nodeAt(p.id, now); return at ? [at.x, at.y - at.n.r] : null; }
    return this.ways.spot(p);
  }
  hurries() { return (this.graph.speed ? this.graph.speed() : 1) >= HURRY; }

  // ---- the run goes on -----------------------------------------------------------------------------------------------------------
  // A new layout (graph.js, before its frame): the ways are new, what it stands on may have moved, and there may be a newer step.
  sync(now) {
    const geo = this.graph.geo;
    if (!geo || !geo.nodes.length || !this.ensure()) { if (geo && this.mode) { this.halt(); this.mode = ''; for (const c of [this.root, this.light]) if (c) c.style.display = 'none'; } return; }
    if (geo !== this.geo) {
      const was = this.geo, same = was && was.k === geo.k && was.y0 === geo.y0;
      this.geo = geo;
      this.ways = new Ways(geo);
      this.ways.height = (L, x) => this.graph.stage.heightOf(L, x, performance.now());
      this.ways.snow = geo.winter ? (way, x, y) => { const w = this.winter(); return w ? w.under(way, x, y) : 0; } : null;
      this.net = { byId: this.ways.nodes };
      const dpr = Math.min(2, Math.max(1, window.devicePixelRatio || 1));
      if (this.R) this.R.size(this.unit(), dpr); else this.R = new Rig(this.unit(), dpr);
      if (!!this.R.hat !== !!geo.winter) { this.R.wear(geo.winter); if (this.mode === 'sit') this.draw(); }
      this.litAt = '';
      if (this.mode && this.goal && this.net.byId.has(this.goal)) this.moved(same);
    }
    if (this.ask) this.ask.synced();
    if (!this.show) return;
    const to = this.target(geo);
    if (!this.mode) { this.main = to; this.settle(to, true); return; }
    if ((to !== this.main && !this.asking) || !this.net.byId.has(this.goal)) { this.main = to; this.wake(to, now); }
  }

  // The tree is laid out anew: at another size it is at once where it was going; else it goes on, by a new way when the
  // old one leads to what is no longer there.
  moved(same) {
    const seat = this.seatOf(this.goal), off = (p) => !p || p.on !== seat.on || (p.on === 'wood' && (p.way !== seat.way || Math.abs(p.x - seat.x) > 1));
    if (this.mode === 'sit') {
      // (words may have come to where it sits: it goes aside)
      if (!same || !this.ways.holds(this.spot) || (off(this.spot) && (still() || this.graph.jumped))) this.settle(this.home, true, true);
      else if (off(this.spot)) this.head(this.home); else this.follow(performance.now());
      return;
    }
    if (!same) { this.settle(this.goal, true); return; }
    const left = [this.cur, ...this.moves].filter(Boolean), last = left[left.length - 1], gone = left.some((m) => (m.jump && !this.ways.holds(m.jump)) || (m.way && !this.ways.wood(m.way)));
    if (gone || off(last.jump || { on: 'wood', way: last.way, x: last.run })) this.head(this.goal);
  }

  // There is something newer: it goes there; it is there at once when the tree was too (another moment of a replay, a page
  // that shows no motion).
  wake(id, now, walk = false) {
    this.clearTimer();
    this.goal = id;
    if (still() || !this.show || (this.graph.jumped && !walk)) { this.halt(); this.settle(id, true); return; }
    this.head(id);
  }

  halt() {
    if (this.running) { stop(this.tickFn); this.running = false; }
    window.clearTimeout(this.lull); this.lull = 0;
    this.moves = []; this.cur = null; this.then = ''; this.speed = 0; this.bits = []; this.pending = false;
  }

  // On its way to a step, from where it is: on the edge of the wood while it runs, else from the place it stands on. In the
  // air it goes on from where it lands.
  head(id) {
    if (this.cur && this.cur.jump && this.cur.air) { this.then = id; return; }
    const R = this.R, k = this.geo.k, running = this.cur && this.cur.run != null, hurry = this.hurries();
    let from = running ? { on: 'wood', way: this.cur.way, x: R.x / k } : this.spot;
    if (!from || !this.ways.holds(from)) from = { on: 'wood', way: '', x: clamp(R.x / k, this.ways.wood('').from, this.ways.wood('').to) };
    const to = this.seatOf(id), v = this.view(), T = this.ways.spot(to), S = this.ways.spot(from), seen = (p) => !v || (p[0] > v.x0 - 60 && p[0] < v.x1 + 60);
    if (!seen(T) && !seen(S)) { this.halt(); this.settle(id, true); return; }
    if (!seen(S)) {
      // it comes in at the edge of the view
      const trunk = this.ways.wood(''), x = (S[0] < v.x0 ? v.x0 - 60 : v.x1 + 60) / k;
      if (x < trunk.from || x > trunk.to) { this.halt(); this.settle(id, true); return; }
      from = { on: 'wood', way: '', x };
      const [X, Y] = this.ways.spot(from);
      R.put(X, Y);
      this.speed = 0;
    }
    const calm = !hurry && this.lasts(this.ways.route(from, to)) < 5;
    this.moves = this.ways.route(from, to, !calm);
    this.home = ''; this.then = ''; this.quick = hurry;
    if (this.mode !== 'walk') { this.moves.unshift({ up: hurry ? 0.05 : 0.2, to: T[0] }); this.mode = 'walk'; this.refreshPanel(); }
    this.spot = from; this.cur = null;
    if (!running) this.speed = 0;
    this.start();
  }

  // About how long a way takes, in seconds.
  lasts(moves) {
    let t = 0, x = this.R.x;
    for (const m of moves) {
      if (m.jump) { const p = this.ways.spot(m.jump); t += 0.5; x = p[0]; } else { const X = m.run * this.geo.k, d = Math.abs(X - x); t += d / this.pace(d) + 0.4; x = X; }
    }
    return t;
  }
  pace(d) { return (this.quick || this.hurries() ? clamp(d / 0.8, 330, 2600) : clamp(d / TAKES, FAST, MOST)) * (this.unit() / UNIT); }

  start() {
    window.clearTimeout(this.lull); this.lull = 0;
    if (this.running) return;
    this.running = true; this.last = 0;
    run(this.tickFn);
  }

  // It is where it belongs. `keep`: it stays as it is (another size of the tree).
  settle(id, instant, keep = false) {
    const n = this.net && this.net.byId.get(id), R = this.R;
    if (!n || !R) return;
    this.moves = []; this.cur = null; this.then = ''; this.speed = 0;
    this.mode = 'sit'; this.home = this.goal = id;
    this.spot = this.seatOf(id);
    const [x, y] = this.ways.spot(this.spot), ended = this.ended();
    this.seatAt = { id, dx: x - n.x, dy: y - n.y, z: 1 };
    if (!keep) {
      const act = activity(n.step).pose, glad = act === 'happy' && !instant;
      this.setPose(this.asking ? (this.asking === 'ready' ? 'happy' : 'read') : glad ? 'happy' : act === 'read' && !instant ? 'read' : 'sit');
      this.rested = 0;
      if (this.asking) this.clearTimer(); else if (this.pose !== 'sit') this.later(glad ? GLAD : READS, 'sit'); else this.later(ended ? NAP_ENDED : NAP_PAUSED, 'nap');
    }
    if (instant) { R.put(x, y); this.halt(); this.draw(); }
    this.x = x; this.y = y;
    if (this.ask) this.ask.follow();
    this.breathe();
    this.refreshPanel();
  }

  // What it does next while it sits: it puts the sheet away, or falls asleep when the run is over or its replay stands.
  later(ms, pose = 'sit') {
    this.clearTimer();
    this.timer = window.setTimeout(() => {
      this.timer = 0;
      if (!this.show || this.asking || this.mode !== 'sit') return;
      if (pose === 'nap' && ((this.moving() && !this.ended()) || (this.openStep && this.openStep === this.home))) { this.later(NAP_PAUSED, 'nap'); return; }
      this.setPose(pose);
      if (pose === 'nap') { this.R.step(1); this.draw(); if (this.moving() || !this.ended()) this.later(1500, 'wake'); return; }
      if (pose === 'wake') { if (this.moving() && !this.ended()) this.setPose('sit'); else { this.setPose('nap'); this.later(1500, 'wake'); return; } }
      this.later(this.ended() ? NAP_ENDED : NAP_PAUSED, 'nap');
      this.breathe();
    }, ms);
  }

  setPose(name) {
    if (!this.R) return;
    this.pose = name;
    if (this.mode === 'sit') poseRig(this.R, name === 'wake' ? 'sit' : name);
    if (name !== 'nap' && this.mode === 'sit') this.breathe();
  }
  place() { this.breathe(); }

  // ---- asking it (mascot.js Ask) ---------------------------------------------------------------------------------------------------
  // It goes to the step the question is about and reads there until the answer comes; then it is glad.
  askGo(id) {
    this.asking = 'reading';
    this.clearTimer();
    if (id && this.net && this.net.byId.has(id) && id !== (this.home || this.goal)) this.wake(id, performance.now(), true);
    else if (this.mode === 'sit') this.setPose('read');
  }
  askReady() { this.asking = 'ready'; this.rested = 0; if (this.mode === 'sit') this.setPose('happy'); }
  askOpen() { this.asking = 'open'; this.clearTimer(); if (this.mode === 'sit') this.setPose('read'); }
  askDone() {
    this.asking = '';
    const to = this.geo ? this.target(this.geo) : '';
    if (to && to !== (this.home || this.goal)) { this.main = to; this.wake(to, performance.now(), true); return; }
    if (this.mode === 'sit') { this.setPose('sit'); this.later(this.ended() ? NAP_ENDED : NAP_PAUSED, 'nap'); }
  }

  setShow(on) {
    on = !!on;
    if (on === this.show) return;
    this.show = on;
    if (this.ask) this.ask.shown(on);
    for (const c of [this.root, this.light]) if (c) c.style.display = on ? '' : 'none';
    if (!on) { this.halt(); this.clearTimer(); this.mode = ''; } else if (this.geo) this.sync(performance.now());
    this.refreshPanel();
  }

  // Nothing of it is on its way (that it breathes is no news: nothing waits for it).
  settled() { return !this.show || !this.mode || (this.mode === 'sit' && !this.running); }

  arrive() {
    const id = this.goal || this.main;
    this.halt();
    if (id && this.net && this.net.byId.has(id)) this.settle(id, true);
  }

  // The graph's frame (graph.js step): what it sits on may be on its way.
  graphFrame(now) {
    if (!this.show || !this.geo || this.geo !== this.graph.geo) return;
    if (this.ask && this.ask.ringed.length) this.ask.placeRings(now);
    if (this.mode === 'sit' && !this.running) this.follow(now);
  }
  follow(now) {
    const p = this.spotAt(this.spot, now), R = this.R;
    if (!p || (Math.abs(p[0] - R.x) < 0.05 && Math.abs(p[1] - R.y) < 0.05)) return;
    const dx = p[0] - R.x, dy = p[1] - R.y;
    R.x = p[0]; R.y = p[1];
    for (const q of [...R.f, ...R.h]) { q.x += dx; q.y += dy; }
    this.x = R.x; this.y = R.y;
    this.draw();
    if (this.ask) this.ask.follow();
  }

  // ---- at rest ----------------------------------------------------------------------------------------------------------------------
  breathe() {
    window.clearTimeout(this.lull); this.lull = 0;
    if (this.running || this.mode !== 'sit' || !this.show || still()) return;
    this.away = !this.inView();
    if (this.away) return;                                   // (the view's scroll brings it back)
    if (this.pose === 'nap' && !this.bits.length) return;
    if (this.asking === 'ready' && this.rested > 9) return;  // glad, but not for ever
    this.lull = window.setTimeout(() => requestAnimationFrame(() => {
      this.lull = 0;
      if (this.running || this.mode !== 'sit' || still()) return;
      this.sit(BREATH / 1000);
      this.R.step(BREATH / 1000);
      this.fly(BREATH / 1000);
      this.draw();
      this.breathe();
    }), BREATH - 8);
  }

  // It sits: it breathes, looks round, or reads line by line.
  sit(dt) {
    const R = this.R, u = R.u;
    this.rested += dt;
    R.vx = R.vy = 0;
    R.qv += (Math.sin(this.rested * 2.4) * 0.018 - R.q) * 60 * dt;
    R.f.forEach((f, i) => { const s = i ? 1 : -1, wide = R.lowT ? 3.4 : 2.6, far = Math.min(1, dt * 18); f.x += (R.x + s * wide * u - f.x) * far; f.y += (R.y + (R.lowT ? 0.6 * u : 0) - f.y) * far; });
    if (this.pose === 'read') { const k = this.rested % 2.2; R.eye.tx = k < 1.9 ? -0.7 + (1.4 * k) / 1.9 : 0.7 - (1.4 * (k - 1.9)) / 0.3; R.eye.ty = 1; return; }
    if (this.pose === 'happy') {
      // it bobs for joy, then stands with its arms up
      const beat = (t) => Math.floor(t / 0.42);
      R.eye.tx = R.eye.ty = 0; R.phiT = this.rested < 2 ? Math.sin(this.rested * 7.5) * 0.07 : 0;
      if (this.rested < 2 && beat(this.rested) !== beat(this.rested - dt)) R.qv += 4.5;
      return;
    }
    const k = this.rested % 6.5;
    R.eye.tx = k < 0.5 ? 0 : k < 2 ? 0.9 : k < 2.4 ? 0 : k < 3.6 ? -0.9 : 0;
    R.eye.ty = k > 4 && k < 5.4 ? 0.9 : 0;
  }

  // ---- on its way --------------------------------------------------------------------------------------------------------------------
  tick(now) {
    if (still() || !this.show) { this.running = false; this.arrive(); return false; }
    const dt = this.last ? Math.min(0.12, (now - this.last) / 1000) : 1 / 60;
    this.last = now;
    for (let left = dt; left > 1e-5 && this.running; left -= 0.017) { const d = Math.min(left, 0.017); this.update(d, now); this.R.step(d); this.fly(d); }
    if (!this.running) return false;
    this.x = this.R.x; this.y = this.R.y;
    this.draw();
    if (this.ask) this.ask.follow();
    if (this.mode === 'sit' && this.rested > 0.45 && !this.bits.length) { this.running = false; this.breathe(); return false; }
    return true;
  }

  next(now) {
    const m = this.cur = this.moves.shift() || null, R = this.R;
    if (!m) { this.land(now); return; }
    m.t = 0;
    if (m.up != null) { poseRig(R, 'stand'); R.lowT = 0; R.arm = 'down'; R.eye.tx = clamp((m.to - R.x) / 60, -1, 1); R.eye.ty = 0; }
    if (m.run != null) { m.fast = this.pace(Math.abs(m.run * this.geo.k - R.x)); m.push = Math.max(1, m.fast / 430); }
  }

  // It has come to its step.
  land(now) {
    const id = this.goal, v = this.R.qv;
    this.touch(id, 1.1);
    this.settle(id, false);
    this.R.qv = v;
  }

  update(dt, now) {
    const R = this.R, s = R.u / UNIT, u = R.u;
    if (this.mode === 'sit') { this.sit(dt); return; }
    if (!this.cur) { this.next(now); if (this.mode === 'sit') return; }
    const m = this.cur;
    R.swing = 0;
    m.t += dt;
    if (m.up != null) {
      const p = this.spotAt(this.spot, now);
      if (p) { R.x = p[0]; R.y = p[1]; }
      R.f.forEach((f, i) => { f.x += (R.x + (i ? 1 : -1) * 2.6 * u - f.x) * 0.3; f.y += (R.y - f.y) * 0.3; });
      if (m.t >= m.up) this.next(now);
    } else if (m.run != null) this.run(m, dt, now, s);
    else this.jump(m, dt, now, s);
  }

  // Along the edge of the wood: a foot stands still until its turn comes, the body leans into the run, bobs and slows down
  // before it stops.
  run(m, dt, now, s) {
    const R = this.R, u = R.u, k = this.geo.k, X = m.run * k, top = (x) => this.geo.y0 + this.ways.top(m.way, x / k) * k;
    const w = Math.sign(X - R.x) || 1, left = Math.abs(X - R.x);
    if (left < 1.2) {
      R.x = X; R.y = top(X); this.speed = 0; R.vx = 0; R.phiT = 0;
      this.spot = { on: 'wood', way: m.way, x: m.run };
      this.next(now);
      return;
    }
    // (no further than the wood has grown)
    const room = w > 0 ? Math.max(0, this.graph.stage.front(m.way, now) * k - 12 - R.x) : Infinity;
    const stop = this.moves[0] && this.moves[0].jump ? 120 * s : 0, most = Math.min(m.fast, Math.sqrt(2 * 760 * s * m.push * Math.min(left, room) + stop * stop)), was = this.speed;
    this.speed = Math.min(most, was + 640 * s * m.push * dt);
    const gain = (this.speed - was) / dt, dx = Math.min(left, room, this.speed * dt) * w;
    R.x += dx; R.y = top(R.x); R.vx = this.speed * w; R.vy = 0;
    const slope = Math.atan2(top(R.x + 9 * s) - top(R.x - 9 * s), 18 * s), v = this.speed / s;
    R.phiT = slope * 0.6 + w * clamp(v * 0.00078 + clamp(gain / s, -700, 700) * 0.00016, -0.16, 0.26);
    const stride = (26 + v * 0.13) * s;
    this.gait += Math.abs(dx) / stride;
    R.arm = 'down'; R.swing = this.gait * TAU || 1e-6; R.eye.tx = w; R.eye.ty = 0;
    R.f.forEach((f, i) => {
      const p = frac(this.gait + i * 0.5), D = 0.56;
      if (p < D) { if (!f.on) { f.on = true; f.y = top(f.x); this.print(m.way, f.x, 1, w); } return; }
      if (f.on) { f.on = false; f.x0 = f.x; f.y0 = f.y; }
      const q = (p - D) / (1 - D), tx = R.x + w * stride * (D * 0.5 + (1 - D) * (1 - q));
      f.x = mix(f.x0, tx, ease(q)); f.y = mix(f.y0, top(tx), q) - Math.sin(q * Math.PI) * (2.4 * u + this.speed * 0.012);
    });
    R.q += (-0.05 * Math.abs(Math.sin(this.gait * TAU)) + 0.03 - R.q) * Math.min(1, dt * 10);
    if (!this.winter() && Math.random() < dt * v * 0.012) this.spark(R.x - w * 6 * s, R.y, 1, DUST, 40);
    // out of sight: it is where it was going
    const v2 = this.view();
    if (v2 && (w > 0 ? R.x > v2.x1 + 90 : R.x < v2.x0 - 90) && this.goal) { const id = this.goal; this.halt(); this.settle(id, true); }
  }

  // It gathers itself, flies in an arc and lands with a squash that swings back.
  jump(m, dt, now, s) {
    const R = this.R, u = R.u, T = this.spotAt(m.jump, now);
    if (!T) { this.next(now); return; }
    if (!m.air) {
      const pre = m.quick || this.quick ? 0.07 : 0.11, k = clamp(m.t / pre, 0, 1), p = this.spot && this.spotAt(this.spot, now);
      R.q = Math.max(R.q, 0.26 * ease(k)); R.qv = 0; R.arm = 'down';
      R.phiT = clamp((T[0] - R.x) * 0.0022, -0.16, 0.16);
      R.eye.tx = clamp((T[0] - R.x) / 24, -1, 1); R.eye.ty = clamp((T[1] - R.y) / 40, -1, 1);
      if (p) { R.x += (p[0] - R.x) * 0.5; R.y = p[1]; for (const f of R.f) f.y += (p[1] - f.y) * 0.5; }
      if (m.t < pre) return;
      const far = Math.abs(T[0] - R.x) / s, h = (m.h || (far > 170 ? clamp(24 + far * 0.16, 40, 96) : clamp(20 + far * 0.10, 18, 40))) * s, g = GRAVITY * s, top = Math.min(R.y, T[1]) - h;
      m.air = true; m.t = 0; m.p0 = [R.x, R.y]; m.g = g;
      m.vy = -Math.sqrt(2 * g * (R.y - top));
      m.T = -m.vy / g + Math.sqrt((2 * (T[1] - top)) / g);
      m.vx = (T[0] - R.x) / m.T;
      R.qv = -7.5; R.q = -0.02; R.arm = 'wide';
      return;
    }
    // in the air: a thrown body, nothing else
    const t = Math.min(m.t, m.T), k = t / m.T;
    R.x = m.p0[0] + mix(m.vx, (T[0] - m.p0[0]) / m.T, k) * t; R.y = m.p0[1] + m.vy * t + 0.5 * m.g * t * t;
    R.vx = m.vx; R.vy = m.vy + m.g * t;
    R.q += (-clamp(Math.abs(R.vy / s) * 0.00036, 0, 0.17) - R.q) * Math.min(1, dt * 22);
    R.phiT = clamp((m.vx / s) * 0.0011, -0.24, 0.24) * (k < 0.5 ? 1 : -0.5);
    R.arm = R.vy > 60 * s ? 'up' : 'wide'; R.eye.ty = R.vy > 0 ? 0.9 : -0.6;
    const [bx, by] = R.mid(), tuck = Math.sin(k * Math.PI);
    R.f.forEach((f, i) => {
      f.x += (bx + (i ? 1 : -1) * 2.6 * u - clamp((m.vx / s) * 0.016, -5, 5) * s * tuck - f.x) * Math.min(1, dt * 40);
      f.y += (by + (8 - 2.6 * tuck) * u - f.y) * Math.min(1, dt * 40);
      f.on = true;
    });
    if (m.t < m.T) return;
    const v = R.vy / s, limb = m.jump.on === 'wood' ? null : this.ways.limbs.get(this.ways.partOf(m.jump));
    R.x = T[0]; R.y = T[1]; R.vx = R.vy = 0; R.arm = 'down'; R.phiT = 0;
    R.stand(2.8);
    R.q = 0; R.qv = clamp(v * 0.0125, 2, 8);
    this.spot = m.jump; this.speed = 0;
    if (m.jump.id) this.touch(m.jump.id);
    if (this.winter()) this.thud(m.jump, v);
    else if (limb) this.leaf(R.x, R.y + 10 * s, roleColor(limb.role), 2, m.vx * 0.2, -20);
    this.spark(R.x, R.y, 6);
    if (this.then) { const id = this.then; this.cur = null; this.head(id); return; }
    if (this.moves[0] && this.moves[0].jump) this.moves[0].quick = true;
    this.next(now);
    if (this.cur && this.cur.run != null) this.speed = 60 * s;
  }

  // The step it lands on answers with a short swell.
  touch(id, big = 1.16) {
    const rec = this.graph.nodeRecs.get(id), el = rec && rec.g.querySelector('.tStep');
    if (el && el.animate && !still()) el.animate([{ transform: 'scale(1)' }, { transform: `scale(${big})`, offset: 0.35 }, { transform: 'scale(1)' }], { duration: 420, easing: 'cubic-bezier(.3,.7,.3,1)' });
  }

  // ---- in the snow (treewinter.js) -----------------------------------------------------------------------------------------------------
  winter() { return this.graph.stage ? this.graph.stage.winter : null; }
  // A foot comes down in it at X on the page.
  print(way, X, size, w = 0) {
    const winter = this.winter(), { k, y0 } = this.geo, x = X / k;
    if (!winter) return;
    const y = this.ways.edge(way, x);
    winter.marks.press(way || ' ', x, y, size);
    if (w && Math.random() < 0.55 && winter.under(way, x, y) > 0) this.crumb(X, y0 + (y - winter.under(way, x, y)) * k, 1, -w * 34, -46, 1.5, 2);
  }
  // It lands: crumbs fly up, a limb sheds snow and a key step its cap.
  thud(p, v) {
    const R = this.R, u = R.u / UNIT, hard = clamp(v / 420, 0.35, 1);
    if (p.on === 'wood') {
      for (const d of [-6, 6]) this.print(p.way, R.x + d * u, 1.5);
      this.crumb(R.x, R.y - 1, Math.floor(12 * hard), 0, -120 * hard, 2.3, 9);
      return;
    }
    this.crumb(R.x, R.y, 7, 0, -90 * hard, 1.9, 8);
    if (p.id && this.uncap(p.id)) this.crumb(R.x, R.y + 2, 12, 0, -30, 2.4, 15);
    this.winter().shed(this.ways.partOf(p), hard);
  }
  // The cap of snow on a step falls off, and after a while there is a new one.
  uncap(id) {
    const rec = this.graph.nodeRecs.get(id), cap = rec && rec.g.querySelector('.tCap');
    if (!cap || !cap.animate || still()) return false;
    for (const a of cap.getAnimations()) a.cancel();
    cap.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'translateY(9px)', offset: 0.016 }, { opacity: 0, transform: 'none', offset: 0.58 }, { opacity: 1, transform: 'none' }], { duration: 12000 });
    return true;
  }
  crumb(x, y, n, vx, vy, r, w) {
    const s = this.R.u / UNIT;
    for (let i = 0; i < n; i++) this.bits.push({ crumb: true, x: x + some(-w, w) * s, y: y + some(-2, 1) * s, vx: (vx + some(-70, 70)) * s, vy: vy * some(0.3, 1.5) * s, t: 0, T: some(0.4, 0.85), r: some(0.5, 1) * r * s, color: '240,247,255' });
  }

  // ---- what flies off ------------------------------------------------------------------------------------------------------------------
  leaf(x, y, color, n, vx, vy) {
    for (let i = 0; i < n; i++) this.bits.push({ leaf: true, x: x + some(-9, 9), y: y + some(-6, 6), vx: vx + some(-46, 46), vy: vy + some(-70, -10), a: some(0, TAU), w: some(-5, 5), t: 0, T: some(0.9, 1.7), r: some(3.4, 5.4), color });
  }
  spark(x, y, n, color = SPARK, v = 90) {
    for (let i = 0; i < n; i++) { const a = some(-Math.PI, 0), s = some(0.3, 1) * v; this.bits.push({ leaf: false, x, y, vx: Math.cos(a) * s, vy: Math.sin(a) * s * 0.8, t: 0, T: some(0.25, 0.5), r: some(0.8, 1.5), color }); }
  }
  fly(dt) {
    if (!this.bits.length) return;
    for (const b of this.bits) {
      b.t += dt; b.x += b.vx * dt; b.y += b.vy * dt;
      if (b.leaf) { b.vx += (-b.vx * 1.6 + 34 * Math.sin(b.t * 5 + b.a)) * dt; b.vy += (58 - b.vy * 1.5) * dt; b.a += b.w * dt; } else if (b.crumb) { b.vx *= 1 - 1.3 * dt; b.vy += (380 - b.vy * 1.1) * dt; } else { b.vx *= 1 - 3 * dt; b.vy += 260 * dt; }
    }
    this.bits = this.bits.filter((b) => b.t < b.T);
  }

  // ---- drawing ----------------------------------------------------------------------------------------------------------------------------
  draw() {
    const R = this.R, c = this.root, d = R.dpr, moving = this.running || this.bits.length > 0, ready = this.asking === 'ready', size = moving ? WINDOW : REST, g = c.getContext('2d'), [mx, my] = R.mid(), x = Math.round(mx - size / 2), y = Math.round(my - size / 2);
    if (c.width !== size * d) { c.width = c.height = size * d; c.style.width = c.style.height = size + 'px'; } else { g.setTransform(1, 0, 0, 1, 0, 0); g.clearRect(0, 0, c.width, c.height); }
    g.setTransform(d, 0, 0, d, -x * d, -y * d);
    this.shine(mx, my + 10);
    this.glow(g, R.x, R.y, 30 * (R.u / UNIT), '180,240,255', 0.22);
    if (ready) this.glow(g, mx, my, 21 * R.u, '255,214,90', 0.62);
    R.draw(g);
    if (ready) this.mark(g, mx + 6.5 * R.u, my - 11 * R.u);
    for (const b of this.bits) {
      const a = 1 - b.t / b.T;
      if (b.leaf) {
        g.save(); g.translate(b.x, b.y); g.rotate(b.a); g.scale(1, 0.45 + 0.55 * Math.abs(Math.sin(b.t * 6 + b.a)));
        g.globalAlpha = Math.min(1, a * 1.8); g.fillStyle = b.color;
        g.beginPath(); g.moveTo(-b.r, 0); g.quadraticCurveTo(0, -b.r * 0.8, b.r, 0); g.quadraticCurveTo(0, b.r * 0.8, -b.r, 0); g.fill();
        g.restore();
      } else { g.fillStyle = `rgba(${b.color},${a.toFixed(2)})`; g.beginPath(); g.arc(b.x, b.y, b.r, 0, TAU); g.fill(); }
    }
    c.style.transform = `translate(${x}px, ${y}px)`;
  }

  glow(g, x, y, r, rgb, a) {
    const q = g.createRadialGradient(x, y, 0, x, y, r);
    for (const [at, k] of [[0, 1], [0.4, 0.38], [1, 0]]) q.addColorStop(at, `rgba(${rgb},${(a * k).toFixed(3)})`);
    g.fillStyle = q; g.fillRect(x - r, y - r, 2 * r, 2 * r);
  }

  // An answer waits: a small "!" beside its head.
  mark(g, x, y) {
    g.fillStyle = '#0a0a0a'; g.fillRect(x - 2, y - 2, 17, 17);
    g.fillStyle = '#f5d76e'; g.fillRect(x, y, 13, 13);
    g.fillStyle = '#1b1a12'; g.fillRect(x + 5.5, y + 2.5, 2, 5); g.fillRect(x + 5.5, y + 9, 2, 2);
  }

  // The wood shines around it: its own picture once more, twice as bright, through a soft round hole, under the steps. Every
  // second frame is enough for a soft light.
  shine(x, y) {
    const o = this.light, r = Math.round(LIGHT * (this.R.u / UNIT)), n = 2 * r, x0 = Math.round(x - r), y0 = Math.round(y - r), key = x0 + ' ' + y0, stage = this.graph.stage;
    if (!stage || (key === this.litAt && !this.graph.growing)) return;
    this.odd = !this.odd;
    if (this.odd && this.litAt && this.running) return;
    this.litAt = key;
    const g = o.getContext('2d');
    if (o.width !== n) {
      o.width = o.height = n; Object.assign(o.style, { width: n + 'px', height: n + 'px', opacity: LIT });
      this.hole = g.createRadialGradient(r, r, 0, r, r, r);
      for (const [at, a] of [[0, 1], [0.35, 0.72], [0.7, 0.2], [1, 0]]) this.hole.addColorStop(at, `rgba(0,0,0,${a})`);
    }
    g.globalCompositeOperation = 'source-over';
    g.clearRect(0, 0, n, n);
    stage.copy(g, x0, y0, n);
    g.globalCompositeOperation = 'lighter'; g.drawImage(o, 0, 0);
    g.globalCompositeOperation = 'destination-in'; g.fillStyle = this.hole; g.fillRect(0, 0, n, n);
    o.style.transform = `translate(${x0}px, ${y0}px)`;
  }
}
