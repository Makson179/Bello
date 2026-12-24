// The tree view: the run as a tree that lies along the time axis (treelayout.js says where everything stands, treestage.js
// paints the wood, treenodes.js the steps). What both views of the run have in common, how a view follows the run, is
// panned, shows its card and keeps what is selected, is GraphView's (graph.js, the view in rows); here is what a tree
// does its own way: its layout, its steps and words, and which step the pointer means.

import { GraphView } from './graph.js';
import { Off, still } from './motion.js';
import { storyOf } from './story.js';
import { PLATE, clockText, layoutTree, rootRows } from './treelayout.js';
import { axisAt, coreAt } from './treeform.js';
import { drawCap, drawStep, lookOf, REACH } from './treenodes.js';
import { clamp } from './treemath.js';
import { COLOR, TREE } from './treepaint.js';
import { GROUND, Stage, bend } from './treestage.js';
import { treeStory } from './treesteps.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const TALL = 688;                 // px of height the tree is made for: with more it grows, up to K_MAX, with less it is drawn a little smaller
const K_MAX = 1.35, K_MIN = 0.82, LOWEST = 480;
const SHRINK = 0.64;              // a tree a little wider than the area is drawn this much smaller at most, when all of it fits then
const STEPS = 1.5, WORDS = 1.35;  // in a tree drawn smaller the steps and the words keep their size, up to so many times what they would have
const TRUNK_AT = 0.474;           // how far down the trunk lies
const PHONE_GROUND = 112;
const BEND = 700;                 // ms a branch takes to another place, or back into the trunk

const f1 = (v) => (Math.round(v * 10) / 10).toString();
function S(tag, attrs, parent) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const key of Object.keys(attrs || {})) if (attrs[key] != null) node.setAttribute(key, attrs[key]);
  if (parent) parent.appendChild(node);
  return node;
}
export class TreeView extends GraphView {
  // The steps are picked by the nearest one to the pointer, so a near miss counts; the rest of the input is GraphView's.
  wire() {
    this.pointer = null;
    // (the fonts may come after the first drawing: then the words are measured anew, and what they need room for moves once)
    if (document.fonts) document.fonts.addEventListener('loadingdone', () => { this.measureCache.clear(); this.key = this.viewKey = ''; if (this.geo) this.schedule(true); });
    const track = (event) => { this.pointer = { x: event.clientX, y: event.clientY, over: !(event.target.closest && event.target.closest('button,input,.askBubble,.gHeads')), name: this.nameAt(event.target) }; };
    this.scroll.addEventListener('pointermove', (event) => { track(event); if (!this.drag || !this.drag.moved) this.setHover(); }, { passive: true });
    this.scroll.addEventListener('pointerleave', () => { this.pointer = null; this.setHover(); });
    this.scroll.addEventListener('scroll', () => { if (this.stage && this.geo) { this.stage.look(this.scroll.scrollLeft, this.scroll.clientWidth - this.headWidth(), this.scroll.scrollTop); this.dawn(); } if (this.hover) this.setHover(); }, { passive: true });
    // (before GraphView's own click, which takes the step under the pointer)
    this.canvas.addEventListener('click', (event) => {
      if (this.dragged) return;
      const name = event.target.closest ? event.target.closest('.tName') : null, rec = name && this.capRecs.get(name.dataset.step);
      if (rec) { this.handlers.onAgent(rec.c.agent); return; }
      if (event.target.closest && event.target.closest('[data-step],button,input')) return;
      track(event);
      const id = this.pick();
      if (id) this.open(id);
    }, true);
    super.wire();
  }

  // The branch whose name an element is.
  nameAt(target) {
    const el = target.closest ? target.closest('.tName') : null, rec = el && this.capRecs.get(el.dataset.step);
    return rec ? rec.c.limb : '';
  }

  // The step nearest to the pointer, within REACH px of it.
  pick() {
    const p = this.pointer, geo = this.geo;
    if (!p || !p.over || !geo) return '';
    const box = this.svg.getBoundingClientRect(), x = p.x - box.left, y = p.y - box.top;
    let best = '', near = Infinity;
    for (const n of geo.nodes) {
      const d = Math.max(0, Math.hypot(n.x - x, n.y - y) - Math.max(0, n.r - 10));
      if (d < near && d <= REACH) { near = d; best = n.id; }
    }
    return best;
  }

  setHover() {
    const id = this.pick(), was = this.hover;
    super.setHover(id);
    this.scroll.classList.toggle('onStep', !!id);
    if (id !== was) this.lift();
    // (over the wood alone it takes a moment, so that nothing flickers under a pointer that only passes)
    const key = this.limbAt(id);
    if (key === this.limbSoon) return;
    this.limbSoon = key;
    clearTimeout(this.limbTimer);
    this.limbTimer = setTimeout(() => this.lightLimb(key), key && !id ? 90 : key ? 0 : 60);
  }

  // The limb or the branch the pointer is on: the one its step stands on, whose name it is over, or whose wood or leaves
  // lie under it.
  limbAt(id) {
    const p = this.pointer, geo = this.geo, n = id && geo.nodes.find((q) => q.id === id), { tree, k, y0 } = geo;
    if (n) return n.limb && tree.limbOf.get(n.limb) ? tree.limbOf.get(n.limb).key : '';
    if (!p || !p.over || (this.drag && this.drag.moved)) return '';
    if (p.name) return p.name;
    const box = this.svg.getBoundingClientRect(), x = (p.x - box.left) / k, y = (p.y - box.top - y0) / k, near = 11 / Math.min(1, k);
    if (x < 0 || Math.abs(y - axisAt(x)) < coreAt(x) + 8) return '';
    let best = '', least = near;
    for (const L of tree.limbs) {
      if (L.state === 'leaves' && L.clumps.some((c) => ((x - c.x) / c.rx) ** 2 + ((y - c.y) / c.ry) ** 2 < 1.1)) return L.key;
      if (x < L.x - near || x > L.line[L.line.length - 1][0] + near) continue;
      for (const q of L.line) { const d = Math.hypot(q[0] - x, q[1] - y); if (d < least) { least = d; best = L.key; } }
    }
    return best;
  }

  // The whole of it stands out, with its steps and words, and the other ones step back.
  lightLimb(key = this.limbLit || '') {
    const { tree } = this.geo, of = (id) => { const n = tree.byId.get(id), L = n && n.limb ? tree.limbOf.get(n.limb) : null; return L ? L.key : ''; };
    if (key && !tree.limbs.some((L) => L.key === key)) key = '';
    if (!key && !this.limbLit) return;
    if (key !== this.limbLit) { this.svg.classList.add('tSoft'); clearTimeout(this.softTimer); this.softTimer = setTimeout(() => this.svg.classList.remove('tSoft'), 260); }
    this.limbLit = key;
    this.stage.focus(key);
    for (const rec of this.nodeRecs.values()) { const own = of(rec.n.id); rec.g.classList.toggle('tFaint', !!key && !!own && own !== key); }
    for (const rec of this.capRecs.values()) { const own = rec.c.limb || of(rec.c.id); rec.g.classList.toggle('tFaint', !!key && !!own && own !== key); }
  }

  // The step the pointer means comes forward at once: drawn once more over the others, there it grows.
  lift() {
    const rec = this.hover && this.nodeRecs.get(this.hover), was = this.lifted;
    if (was && (!rec || was.id !== this.hover)) { was.el.classList.remove('on'); setTimeout(() => was.el.remove(), 180); this.lifted = null; }
    if (this.ringEl) this.ringEl.classList.toggle('on', !!rec && rec === this.ringOf);
    if (!rec || this.lifted) return;
    const own = rec.g.querySelector('.tPlace');
    if (!own) return;
    const el = S('g', { class: 'tLift', 'aria-hidden': 'true' }, this.layers.over);
    el.appendChild(own.cloneNode(true));
    this.lifted = { id: this.hover, el };
    void el.getBoundingClientRect();
    el.classList.add('on');
  }

  winter() { return !!this.handlers.settings().winter; }
  headWidth() { return this.headW || GROUND; }
  headFor() { return this.headWidth(); }
  captions() { return this.fit && this.fitK < 0.8 ? 'hover' : this.handlers.settings().captions; }
  setLift() {}                       // the words of a tree stand beside its steps: none has to make room for the mascot
  fitCaps() {}                       // (the switch for the words has no word of its own here)

  // ---- the layout ------------------------------------------------------------------------------------------------------------
  update(force) {
    const model = this.model, box = this.scroll, now = this.handlers.nowSeconds(), moving = this.handlers.moving(), run = model.run;
    const key = [model.graphVersion, model.narr.v, model.showNarr, this.handlers.settings().captions, this.fit, box.clientWidth, box.clientHeight, this.phone(), model.timeMode, window.devicePixelRatio,
      moving ? Math.floor(now) : 'still', run.status, run.ended, run.alive].join('|');
    if (!force && key === this.key && this.geo) return false;
    this.key = key;
    // another view of the run or another moment of it is there at once; only what happens while somebody watches grows
    const view = [this.handlers.settings().captions, this.fit, box.offsetWidth, box.offsetHeight, this.phone(), model.timeMode, model.showNarr, window.devicePixelRatio].join('|');
    if (view !== this.viewKey) this.instant = true;
    this.leapt();
    this.viewKey = view;
    this.story = treeStory(storyOf(model, now));
    this.lay(box.clientWidth || 1200, box.clientHeight || 600);
    return true;
  }

  // The tree at the size that suits the area: as large as its height has room for, but no larger than fits the width; one
  // that is wider at its normal size scrolls. A tree that grows keeps the size its height gives it, also when it has come
  // to its end before somebody's eyes: what stands does not move. Nor does the size change when the details take a part of
  // the width. "Fit" shows all of it in the width there is.
  lay(W, H) {
    const phone = this.phone(), full = this.fit ? W : Math.max(W, window.innerWidth - this.scroll.getBoundingClientRect().left), tall = Math.max(H, LOWEST), keep = (k, most) => (k < 1 ? Math.min(1 / k, most) : 1);
    const make = (k, ground) => {
      const up = (tall * TRUNK_AT) / k;
      return { k, ground, tree: layoutTree(this.story, { up, down: tall / k - up, measure: this.measure, label: this.handlers.timeLabel, plates: !this.fit || k >= 0.8, brief: phone, step: keep(k, STEPS), say: keep(k, WORDS) }) };
    };
    const groundAt = (k) => (phone ? PHONE_GROUND : Math.round(GROUND * Math.max(0.86, Math.min(k, 1.2))));
    // the whole of it in the width, if it need not be smaller than `least` for that
    const whole = (g, least) => {
      const room = (k) => full - Math.min(g.ground, groundAt(k)) - 6;
      let k = Math.min(g.k, room(g.k) / g.tree.right), own = g;
      for (let i = 0; i < 4 && k < g.k && k >= least; i++) { own = make(k, Math.min(g.ground, groundAt(k))); const fits = room(k) / own.tree.right; if (fits >= k - 0.001) break; k = fits; }
      return k >= least ? { ...own, k } : null;
    };
    const kh = Math.min(K_MAX, Math.max(K_MIN, tall / TALL)), area = [full, H, this.fit, phone].join('|');
    let g = make(kh, groundAt(kh));
    const grown = this.grewIn === area && !this.instant;
    this.grewIn = g.tree.live || grown ? area : '';
    if (!this.grewIn) {
      if (g.k > 1 && g.ground + g.tree.right * g.k > full) { const k = Math.max(1, (full - groundAt(1)) / g.tree.right); g = make(k, groundAt(k)); }
      if (!phone) g = whole(g, SHRINK * Math.min(1, g.k)) || g;
    }
    this.fitK = 1;
    if (this.fit) { g = whole(g, 0.04) || g; this.fitK = g.k; }
    const { k, tree, ground } = g, y0 = Math.round(this.fit ? tall * TRUNK_AT : Math.max(tall * TRUNK_AT, 8 - tree.top * k)), low = Math.max(tall, Math.ceil(y0 + (tree.bottom + 10) * k));
    const live = tree.live, winter = this.winter(), words = this.captions() !== 'hover', X = (x) => x * k, Y = (y) => y0 + y * k;
    const ks = k * tree.z;
    const order = tree.nodes.slice().sort((p, q) => p.x - q.x), roots = rootRows(tree.acted, tree.roles, y0, low - y0), rows = roots.map((r) => ({ agent: r.agent, depth: 0, y: y0 + r.name + 20, color: roleInk(r.agent.role) }));
    this.headW = ground;
    this.geo = {
      level: 0, hover: !words, fit: this.fit, k, R: 11 * k, pitch: 100, lines: 3, head: 0, FS: { cap: 14.5 * k * tree.w, time: 12 * k * tree.w, tag: 10.5 * k }, tree, y0, ks, rows, roots, winter, nameSize: phone ? 11 : 15,
      nodes: order.map((n, i) => {
        const agent = this.story.agentById.get(n.step.agent), look = lookOf(n.step, agent ? agent.role : 'coder', n);
        return { id: n.id, step: n.step, x: X(n.x), y: Y(n.y), r: n.r * k, row: rows.length + i, col: i, color: look.color, rowColor: [look.sign, look.count, look.open, look.full, look.size, winter].join('|'), look, inline: null, limb: n.limb };
      }),
      cols: order.map((n) => ({ t0: n.step.t, x: X(n.x), steps: [n.id] })),
      captions: [...(words ? tree.captions.map((c) => ({ ...c, x0: X(c.x0), x1: X(c.x1), y0: Y(c.y0), y1: Y(c.y1), side: c.align, tag: null, color: '#fff', weight: 400 })) : []),
        ...tree.plates.map((n) => ({ id: n.id, plate: true, limb: n.limb, agent: n.agent, lines: n.lines, time: '', tag: null, align: 'center', side: 'plate', x0: X(n.box[0]), x1: X(n.box[2]), y0: Y(n.box[1]), y1: Y(n.box[3]), color: '#fff', weight: 600 })),
        ...(words ? tree.names : []).map((n) => ({ id: n.id, name: true, limb: n.limb, agent: n.agent, lines: [n.text], time: '', tag: null, align: 'left', side: 'name',
          x0: X(n.box[0]), x1: X(n.box[2]), y0: Y(n.box[1]), y1: Y(n.box[3]), color: '#b9e2ff', weight: 400, free: n.free.map((r) => r.map(X)), span: n.span.map(X), after: n.plate == null ? null : X(n.plate) }))],
      connectors: [], lineSegs: [], ruler: [], main: rows.length, headWidth: ground,
      now: live ? { x: this.reach(tree, k), ya: Y(-74), yb: Y(60), label: '', cuts: [], next: this.story.next && tree.tip && !this.fit ? { x: X(tree.tip) + 16, y: Y(axisOf(tree)), text: 'next: ' + this.story.next } : null } : null,
      svgW: Math.max(W - ground, Math.ceil(X(tree.right))), totalH: low, contentRight: X(tree.right),
    };
  }

  // Where Follow has to see to: the end of the trunk with what comes next beyond it, and the words of the checks at work.
  reach(tree, k) {
    const next = this.story.next && !this.fit ? this.measure('next: ' + this.story.next, '400 11px sans-serif') + 10 : 0, busy = new Set(tree.limbs.filter((L) => L.live && L.node).map((L) => L.node.id));
    return Math.max(tree.front, ...tree.captions.filter((c) => busy.has(c.id)).map((c) => c.x1 + 10 - next / k)) * k;
  }

  // ---- drawing ------------------------------------------------------------------------------------------------------------------
  // (The steps of a tree belong to no row: each has a track of its own, on which it goes along when its branch bends to
  // another place, in step with the wood: treestage.js.)
  syncRows(moves, now) {
    super.syncRows(moves, now);
    const rows = this.geo.rows.length, tracks = this.stepTracks = this.stepTracks || new Map(), seen = new Set();
    this.geo.nodes.forEach((n, i) => {
      seen.add(n.id);
      let t = tracks.get(n.id);
      if (!t) tracks.set(n.id, t = { d: 0, off: null, from: 0, born: 0, row: 0, y: n.y });
      else if (t.y !== n.y) {
        if (moves && this.inView(n.x) && Math.abs(t.y + t.d - n.y) > 0.5) {
          t.off = (t.off || new Off()).push(now, t.y - n.y, BEND * this.pace());
          t.d = t.off.at(now);
          this.live.rows.add(t);
        } else if (t.off) { t.off.snap(); t.d = 0; }
        t.y = n.y;
      }
      this.rowTracks[rows + i] = t;
    });
    for (const id of tracks.keys()) if (!seen.has(id)) tracks.delete(id);
  }

  place(n, parent) { return S('g', { class: 'tPlace', transform: `translate(${f1(n.x)} ${f1(n.y)})${this.geo.ks === 1 ? '' : ` scale(${this.geo.ks.toFixed(3)})`}` }, parent); }
  drawNode(g, n) { const step = S('g', { class: 'tStep' }, this.place(n, g)); drawStep(step, n.look); if (this.geo.winter) drawCap(step, n.look, n.id); }

  // The step that is open has a white ring outside its own.
  ring(n) {
    const g = S('g', { class: 'dSel' + (this.lifted && this.lifted.id === n.id ? ' on' : '') });
    S('circle', { class: 'tStep', r: f1(n.look.size / 2 + 4), fill: 'none', stroke: '#fff', 'stroke-width': '2' }, this.place(n, g));
    return g;
  }

  syncNodes(moves, now) {
    super.syncNodes(moves, now);
    if (this.lifted) { this.lifted.el.remove(); this.lifted = null; this.lift(); }   // (it may look different now, or stand elsewhere)
    // a step comes a moment later, and not before the wood has grown as far as it (comeWithWood)
    if (!moves) return;
    for (const rec of this.live.nodes) if (rec.born === this.pass && rec.e) rec.e.t0 = rec.due = now + (rec.n.step.kind === 'end' ? 420 : rec.n.look.size >= 40 ? 260 : 140) * this.pace();
  }

  capBuild(rec) {
    const c = rec.c, into = rec.slide = c.name ? S('g', { class: 'tSlide' }, rec.g) : null;
    const text = (content, attrs) => { const node = S('text', { 'text-anchor': c.align === 'right' ? 'end' : c.align === 'center' ? 'middle' : 'start', ...attrs }, into || rec.g); node.textContent = content; return node; };
    rec.slid = 0;
    rec.g.classList.toggle('tName', !!c.limb);
    rec.g.classList.toggle('tPlate', !!c.plate);
    rec.box = c.plate ? S('rect', { class: 'tPlateBox' }, rec.g) : null;
    rec.lines = c.lines.map((line, i) => text(line, { class: c.plate ? (i ? 'tPlateDoes' : 'tPlateWho') : c.name ? 'tNameText' : 'tCapText', fill: c.plate ? null : c.color }));
    rec.timeEl = c.time ? text(c.time, { class: 'tCapTime', fill: rec.nrec && rec.nrec.n.step.kind === 'task' ? '#f1e8e3' : TREE.mute }) : null;
    rec.tagEl = null;
  }

  capPlace(rec, x0, y0) {
    const c = rec.c, k = this.geo.k * this.geo.tree.w, x = f1(c.align === 'right' ? x0 + c.x1 - c.x0 : c.align === 'center' ? x0 + (c.x1 - c.x0) / 2 : x0);
    if (c.plate) {
      const w = c.x1 - c.x0, h = c.y1 - c.y0, two = rec.lines.length > 1;
      for (const [key, v] of [['x', x0], ['y', y0], ['width', w], ['height', h], ['rx', Math.min(h / 2, 13 * k)]]) rec.box.setAttribute(key, f1(v));
      rec.lines.forEach((line, i) => { line.setAttribute('x', x); line.setAttribute('y', f1(y0 + h / 2 + (two ? (i ? 11.6 : -2.6) : 4.4) * k)); line.setAttribute('font-size', f1(parseFloat((i ? PLATE.does : PLATE.who).slice(4)) * k)); });
      rec.px = x0; rec.py = y0; rec.pk = k;
      return;
    }
    rec.lines.forEach((line, i) => { line.setAttribute('x', x); line.setAttribute('y', f1(y0 + (15 + 20 * i) * k)); line.setAttribute('font-size', f1((c.name ? 13 : 14.5) * k)); });
    if (rec.timeEl) { rec.timeEl.setAttribute('x', x); rec.timeEl.setAttribute('y', f1(y0 + (20 * c.lines.length + 13) * k)); rec.timeEl.setAttribute('font-size', f1(12 * k)); }
    rec.px = x0; rec.py = y0; rec.pk = k;
  }

  syncCaps(moves, now) {
    super.syncCaps(moves, now);
    this.dawn();
  }

  // The words as the view has them: while the plate of a helper's branch is out of view its name stands over the middle of
  // what is seen of the branch, and words that come to the edge of the ground go as a whole, before they are cut. (A plate
  // stands in the wood and goes with it.)
  dawn() {
    const left = this.scroll.scrollLeft, view = this.scroll.clientWidth - this.headWidth(), { y0 } = this.geo, near = 44 * clamp(left / 40, 0, 1);
    for (const rec of this.capRecs.values()) {
      const c = rec.c;
      if (c.plate) continue;
      let dx = 0;
      if (rec.slide && c.free.length && (c.span[0] < left || c.span[1] > left + view)) {
        const w = c.x1 - c.x0, a = Math.max(c.span[0], left + near + 6), b = Math.min(c.span[1], left + view - 12);
        if (b - a > w * 0.6) {
          const want = clamp((a + b - w) / 2, a, Math.max(a, b - w));
          let best = c.x0;
          for (const [p, q] of c.free) { const x = clamp(want, p, q); if (Math.abs(x - want) < Math.abs(best - want)) best = x; }
          dx = best - c.x0;
        }
      }
      if (rec.slide && Math.abs(dx - rec.slid) > 0.2) {
        rec.slide.classList.toggle('hop', Math.abs(dx - rec.slid) > 28);      // (over a step in its way it goes with a small jump)
        rec.slide.style.transform = `translateX(${f1(dx)}px)`;
        rec.slid = dx;
      }
      rec.g.classList.toggle('tOut', (c.name && c.after != null && c.after - left > 20) || (left > 1 && c.x0 + dx - left < near - bend((c.y0 + c.y1) / 2 - y0) * 0.4));
    }
  }

  // The light round the end of a run that completed. (Nothing else is drawn between the steps: what goes from one to
  // another goes through the wood.)
  syncLinks(moves) {
    const { tree, k, y0 } = this.geo, layer = this.layers.links, end = tree.crown && tree.end, sig = end ? [k, y0, end.x].join('|') : '';
    if (sig === this.sunSig) return;
    this.sunSig = sig;
    layer.replaceChildren();
    if (!end) return;
    const defs = S('radialGradient', { id: 'tSun' }, S('defs', {}, layer));
    for (let i = 0; i <= 10; i++) { const p = i / 10; S('stop', { offset: p, 'stop-color': p < 0.3 ? '#ffffff' : '#cfe6ff', 'stop-opacity': (0.19 * (1 - p) ** 2.6).toFixed(4) }, defs); }
    S('circle', { class: moves ? 'tRise' : null, cx: f1(end.x * k), cy: f1(y0 + end.y * k), r: f1(190 * k), fill: 'url(#tSun)' }, layer);
  }

  syncSegs(moves, now) {
    const geo = this.geo, box = this.scroll;
    if (!this.stage) this.stage = new Stage({ area: box.parentNode, canvas: this.canvas, heads: this.heads, svg: this.svg });
    this.stage.set(geo.tree, { k: geo.k, dpr: Math.min(3, window.devicePixelRatio || 1), y0: geo.y0, ground: this.headWidth(), rows: geo.roots, width: geo.svgW, height: geo.totalH, area: box.clientWidth, left: box.scrollLeft, view: box.clientWidth - this.headWidth(), top: box.scrollTop, tall: box.clientHeight,
      words: geo.captions, names: geo.rows.map((r) => [20, r.y - 24, geo.headWidth - 24, r.y + 26]), winter: geo.winter, seed: String(this.story.start || '') }, moves, now, this.pace());
    if (moves) this.comeWithWood(now);
    this.lightLimb();
  }

  // The steps that are still to come wait for the wood they stand in, and their words for them. (Asked again at every
  // drawing: the wood may have further to go by then.)
  comeWithWood(now) {
    const { byId } = this.geo.tree;
    for (const rec of this.live.nodes) {
      if (!rec.e || !rec.e.on || (rec.born !== this.pass && rec.e.t0 <= now)) continue;
      rec.e.t0 = Math.max(rec.due, this.stage.reaches(byId.get(rec.id), now));
      this.stage.openFor(rec.id, rec.e.t0, now);
    }
    for (const rec of this.live.caps) {
      const c = rec.c;
      if (c.plate && rec.pass === this.pass && rec.e && rec.e.on && rec.e.t0 >= now) {
        const L = this.geo.tree.limbs.find((q) => q.key === c.limb), x = c.x1 / this.geo.k;
        rec.e.t0 = Math.max(now, this.stage.reaches({ limb: L.id, x, y: ((c.y0 + c.y1) / 2 - this.geo.y0) / this.geo.k, r: 0 }, now));
        for (const q of L.knots) if (q.id.startsWith('plate:')) this.stage.openFor(q.id, rec.e.t0, now);
        continue;
      }
      const e = rec.nrec && rec.nrec.e;
      if (e && e.on && e.t0 > now && rec.e && rec.e.on && rec.e.t0 >= now) rec.e.t0 = e.t0;
    }
  }

  // Where the run goes on: a soft glow at the ends that are at work, and what comes next beyond the trunk's end.
  syncNow(moves, now) {
    const geo = this.geo, tree = geo.tree, want = [];
    if (tree.live) {
      if (tree.tip) want.push(['tip', tree.tip - 26, axisOf(tree), 46, TREE.coder]);
      for (const L of tree.limbs) if (L.live && L.node) want.push([L.key, L.end[0], L.end[1], 44, roleInk(L.role)]); else if (L.live && L.role === 'subagent') want.push([L.key, L.end[0], L.end[1], 30, TREE.helper]);
    }
    this.glows = this.glows || new Map();
    const seen = new Set();
    for (const [id, x, y, r, color] of want) {
      seen.add(id);
      let el = this.glows.get(id);
      if (!el) { el = document.createElement('div'); el.className = 'tGlow'; el.setAttribute('aria-hidden', 'true'); this.canvas.insertBefore(el, (this.stage && this.stage.lid) || this.svg); this.glows.set(id, el); }
      el.place = [x, y, r];
      Object.assign(el.style, { width: f1(2 * r * geo.k) + 'px', height: f1(2 * r * geo.k) + 'px', color });
    }
    for (const [id, el] of this.glows) if (!seen.has(id)) { el.remove(); this.glows.delete(id); }
    this.placeGlows(now);
    const next = geo.now && geo.now.next;
    if (!next) { if (this.nextEl) this.nextEl.remove(); this.nextEl = null; return []; }
    if (!this.nextEl) this.nextEl = S('text', { class: 'dNext tNext' });
    if (this.nextEl.textContent !== next.text) this.nextEl.textContent = next.text;
    this.nextEl.setAttribute('x', f1(next.x)); this.nextEl.setAttribute('y', f1(next.y + 4));
    return [this.nextEl];
  }

  // They go along with the wood while it grows.
  placeGlows(now) {
    const { k, y0 } = this.geo;
    for (const [id, el] of this.glows || []) {
      const [x, y, r] = el.place, end = id === 'tip' ? [Math.min(x, this.stage.front('', now) - 26), y] : this.stage.endOf(id, now) || [x, y];
      el.style.left = f1((end[0] - r) * k) + 'px'; el.style.top = f1(y0 + (end[1] - r) * k) + 'px';
    }
  }

  // One frame: what grows, the light along the fibres, then all that GraphView moves.
  step(now) {
    let on = false;
    if (this.stage && this.geo && this.layers) {
      if (now === Infinity) this.stage.finish();
      else on = this.stage.frame(now);
      if (on || this.growing) this.placeGlows(now);
      this.growing = on;
      const shines = now !== Infinity && this.handlers.moving() && !still();
      this.stage.shine(now, shines);
      if (shines) on = true;
    }
    return super.step(now) || on;
  }

  // (the light that runs while the run goes on is no news: nothing waits for it)
  settled() {
    const live = this.live;
    return !this.frame && !this.growing && !(this.stage && !this.stage.ready()) && !this.scrollOff.on && !this.tipLive && !this.fading.size
      && !['rows', 'heads', 'nodes', 'caps'].some((name) => live[name].size);
  }

  // The card says for a step that stands for several actions what they were.
  renderTip() {
    super.renderTip();
    const rec = this.hover && this.geo ? this.nodeRecs.get(this.hover) : null, tip = this.tip;
    if (!rec) return;
    const s = rec.n.step, list = s.kind === 'activity' && s.list.length > 1 ? s.list : s.kind === 'batch' ? s.members || [] : [];
    tip.style.setProperty('--ink', rec.n.look.color);
    tip.style.setProperty('--gap', f1(rec.n.r * 1.42 + 14) + 'px');
    const sig = this.tipSig + list.length, was = tip.querySelector('.tTipList');
    if (was && was.dataset.sig === sig) return;
    if (was) was.remove();
    if (!list.length) return;
    const ul = document.createElement('ul');
    ul.className = 'tTipList';
    ul.dataset.sig = sig;
    for (const x of list.length > 7 ? list.slice(0, 6) : list) ul.appendChild(document.createElement('li')).textContent = x.title;
    if (list.length > 7) Object.assign(ul.appendChild(document.createElement('li')), { className: 'more', textContent: `and ${list.length - 6} more` });
    tip.insertBefore(ul, tip.querySelector('.gTipMeta'));
  }

  // ---- what stays in view ------------------------------------------------------------------------------------------------------------
  // Follow goes no further than keeps the step that is open in view; in a run that is over the view then moves only as far
  // as it takes to show that step.
  followNow(instant) {
    const n = this.chosen(), geo = this.geo;
    if (!n || this.fit) { super.followNow(instant); return; }
    if (!geo.now) { this.keepChosen(instant); return; }
    const glide = this.glideTo;
    this.glideTo = (left, now, here) => glide.call(this, Math.min(left, Math.max(0, n.x - 60)), now, here);
    try { super.followNow(instant); } finally { delete this.glideTo; }
  }
  chosen() { return (this.sel && this.geo && this.geo.nodes.find((n) => n.id === this.sel)) || null; }
  keepChosen(instant) {
    const n = this.chosen(), box = this.scroll;
    if (!n || this.fit) return;
    const view = this.viewWidth() - this.headWidth() - this.cover, side = Math.min(90, view / 4), at = this.aim(), to = clamp(at, n.x - view + side, n.x - Math.min(60, view / 4));
    if (Math.abs(to - at) > 1) this.glideTo(to, instant);
    if (n.y - 60 < box.scrollTop || n.y + 60 > box.scrollTop + box.clientHeight) { box.scrollTop = Math.max(0, n.y - box.clientHeight / 2); this.own.top = box.scrollTop; }
  }
  render(force) {
    const resized = this.resized;
    super.render(force);
    if (resized && !this.follow) this.keepChosen(true);     // (the details take a part of the width)
  }

  // ---- the keyboard -----------------------------------------------------------------------------------------------------------------
  // Left and right along the part of the tree a step stands on and on to the next step in time, up and down to the nearest
  // step on another part.
  onKey(event) {
    if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key) || event.altKey || event.ctrlKey || event.metaKey) { super.onKey(event); return; }
    const target = event.target.closest ? event.target.closest('[data-step]') : null, nodes = this.geo ? this.geo.nodes : [];
    const cur = target && nodes.find((n) => n.id === target.dataset.step);
    if (!cur) return;
    const flat = event.key === 'ArrowLeft' || event.key === 'ArrowRight', sign = event.key === 'ArrowRight' || event.key === 'ArrowDown' ? 1 : -1;
    let best = null, score = Infinity;
    for (const n of nodes) {
      if (n === cur) continue;
      const dx = n.x - cur.x, dy = n.y - cur.y, along = flat ? dx * sign : dy * sign;
      if (along <= 0.5 || (!flat && Math.abs(dy) < 14)) continue;
      const s = flat ? along + (n.limb !== cur.limb ? 60 + Math.abs(dy) * 0.6 : 0) : along * 0.7 + Math.abs(dx) * 1.4;
      if (s < score) { score = s; best = n; }
    }
    if (!best) return;
    event.preventDefault();
    this.focusId = best.id;
    this.reveal(best.id);
    this.syncTab();
    const rec = this.nodeRecs.get(best.id);
    if (rec) rec.g.focus({ preventScroll: true });
  }

  // ---- for tests and screenshots --------------------------------------------------------------------------------------------------------
  geometry() {
    if (this.update(false)) { this.draw(); if (this.follow && !this.drag) this.followNow(true); this.jumped = false; }
    this.finish();
    const geo = this.geo;
    if (!geo) return null;
    const t = geo.tree;
    return {
      k: geo.k, fit: geo.fit, hover: geo.hover, svgW: geo.svgW, totalH: geo.totalH, headWidth: this.headWidth(), y0: geo.y0, right: t.right, tip: t.tip, live: t.live,
      nodes: geo.nodes.map((n) => ({ id: n.id, kind: n.step.kind, x: n.x, y: n.y, r: n.r, t: n.step.t, agent: n.step.agent, limb: n.limb })),
      captions: geo.captions.filter((c) => !c.limb).map((c) => ({ id: c.id, x0: c.x0, y0: c.y0, x1: c.x1, y1: c.y1, lines: c.lines, time: c.time })),
      names: t.names.map((n) => n.text), plates: geo.captions.filter((c) => c.plate).map((c) => ({ limb: c.limb, agent: c.agent, lines: c.lines, x0: c.x0, x1: c.x1, y0: c.y0, y1: c.y1 })), rows: geo.rows.map((r) => ({ id: r.agent.id, role: r.agent.role, name: r.agent.name, y: r.y })),
      limbs: t.limbs.filter((L) => L.form !== 'loop').map((L) => ({ id: L.id, key: L.key, role: L.role, side: L.side, state: L.state, x: L.x, end: L.end, live: !!L.live, leaves: L.state === 'leaves' ? L.clumps.length : 0 })),
      loops: t.limbs.filter((L) => L.form === 'loop').map((L) => ({ id: L.id, lane: L.lane, side: L.side, from: L.q.u0, to: L.q.u1, bare: !!L.bare })), backs: t.limbs.filter((L) => L.back).map((L) => ({ id: L.id, to: L.back.to })), crown: !!t.crown, frayed: !!t.fray || !!t.stopped,
      now: geo.now ? { x: geo.now.x, next: geo.now.next ? geo.now.next.text : null } : null, start: this.story.start,
    };
  }
}

const INK = [TREE.coder, TREE.completion, TREE.adversary, TREE.checker, TREE.amber, TREE.helper];
function roleInk(role) { return INK[COLOR[role]] || TREE.white; }
function axisOf(tree) { return tree.tipY; }

export { clockText };
