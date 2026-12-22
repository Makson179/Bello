// The tree view: the run as a tree that lies along the time axis (treelayout.js says where everything stands, treestage.js
// paints the wood, treenodes.js the steps). What both views of the run have in common, how a view follows the run, is
// panned, shows its card and keeps what is selected, is GraphView's (graph.js, the view in rows); here is what a tree
// does its own way: its layout, its steps and words, its threads and fruit, and which step the pointer means.

import { GraphView } from './graph.js';
import { still } from './motion.js';
import { storyOf } from './story.js';
import { clockText, layoutTree, rootRows } from './treelayout.js';
import { drawStep, lookOf, REACH } from './treenodes.js';
import { clamp } from './treemath.js';
import { COLOR, TREE } from './treepaint.js';
import { GROUND, Stage } from './treestage.js';
import { treeStory } from './treesteps.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const TALL = 688;                 // px of height the tree is made for: with more it grows, up to K_MAX, with less it is drawn a little smaller
const K_MAX = 1.35, K_MIN = 0.82, LOWEST = 480;
const SHRINK = 0.8;               // a tree a little wider than the area is drawn this much smaller at most, when all of it fits then
const STEPS = 1.25;               // in a tree drawn smaller the steps keep their size, up to so many times what the wood's would be
const TRUNK_AT = 0.474;           // how far down the trunk lies
const PHONE_GROUND = 112;
const STILL = { d: 0, off: null, from: 0, born: 0, row: 0, y: 0 };   // the steps of a tree belong to no row that could move
const CAP = '400 14.5px Geist, Inter, system-ui, sans-serif';
const THREAD = { fail: TREE.fail, amber: TREE.amber, helper: TREE.helper };

const f1 = (v) => (Math.round(v * 10) / 10).toString();
function S(tag, attrs, parent) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const key of Object.keys(attrs || {})) if (attrs[key] != null) node.setAttribute(key, attrs[key]);
  if (parent) parent.appendChild(node);
  return node;
}
function pathOf(P, k, y0, dx = 0) {
  let d = '';
  for (let i = 0; i < P.length; i++) d += (i ? 'L' : 'M') + f1((P[i][0] + dx) * k) + ' ' + f1(y0 + P[i][1] * k);
  return d;
}

export class TreeView extends GraphView {
  // The steps are picked by the nearest one to the pointer, so a near miss counts; the rest of the input is GraphView's.
  wire() {
    this.pointer = null;
    const track = (event) => { this.pointer = { x: event.clientX, y: event.clientY, over: !(event.target.closest && event.target.closest('button,input,.askBubble,.gHeads')) }; };
    this.scroll.addEventListener('pointermove', (event) => { track(event); if (!this.drag || !this.drag.moved) this.setHover(); }, { passive: true });
    this.scroll.addEventListener('pointerleave', () => { this.pointer = null; this.setHover(); });
    this.scroll.addEventListener('scroll', () => { if (this.stage && this.geo) this.stage.look(this.scroll.scrollLeft, this.scroll.clientWidth - this.headWidth()); if (this.hover) this.setHover(); }, { passive: true });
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

  headWidth() { return this.headW || GROUND; }
  headFor() { return this.headWidth(); }
  captions() { return this.fit && this.fitK < 0.8 ? 'hover' : this.handlers.settings().captions; }
  setLift() {}                       // the words of a tree stand beside its steps: none has to make room for the mascot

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
    const phone = this.phone(), full = this.fit ? W : Math.max(W, window.innerWidth - this.scroll.getBoundingClientRect().left), tall = Math.max(H, LOWEST), stepOf = (k) => (k < 1 ? Math.min(1 / k, STEPS) : 1);
    // (`base`: the size the room above and below is counted at: a tree drawn smaller to fit the width is the same tree)
    const make = (k, ground, base = k) => {
      const up = (tall * TRUNK_AT) / base;
      return { k, ground, tree: layoutTree(this.story, { up, down: tall / base - up, measure: this.measure, label: this.handlers.timeLabel, step: stepOf(k) }) };
    };
    const groundAt = (k) => (phone ? PHONE_GROUND : Math.round(GROUND * Math.max(0.86, Math.min(k, 1.2))));
    // the whole of it in the width, if it need not be smaller than `least` for that
    const whole = (g, least) => {
      const room = (k) => full - Math.min(g.ground, groundAt(k)) - 6;
      let k = Math.min(g.k, room(g.k) / g.tree.right), own = g;
      for (let i = 0; i < 4 && k < g.k && k >= least; i++) { own = make(k, Math.min(g.ground, groundAt(k)), g.k); const fits = room(k) / own.tree.right; if (fits >= k - 0.001) break; k = fits; }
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
    const live = tree.live, words = this.captions() !== 'hover', X = (x) => x * k, Y = (y) => y0 + y * k;
    const ks = k * tree.z;
    const order = tree.nodes.slice().sort((p, q) => p.x - q.x), roots = rootRows(tree.acted, tree.roles, y0, low - y0), rows = roots.map((r) => ({ agent: r.agent, depth: 0, y: y0 + r.name + 20, color: roleInk(r.agent.role) }));
    this.headW = ground;
    this.geo = {
      level: 0, hover: !words, fit: this.fit, k, R: 11 * k, pitch: 100, lines: 3, head: 0, FS: { cap: 14.5 * k, time: 12 * k, tag: 10.5 * k }, tree, y0, ks, rows, roots, nameSize: phone ? 11 : 15,
      nodes: order.map((n, i) => {
        const agent = this.story.agentById.get(n.step.agent), look = lookOf(n.step, agent ? agent.role : 'coder', n);
        return { id: n.id, step: n.step, x: X(n.x), y: Y(n.y), r: n.r * k, row: rows.length, col: i, color: look.color, rowColor: [look.sign, look.text, look.open, look.dashed, look.bad].join('|'), look, inline: null, limb: n.limb };
      }),
      cols: order.map((n) => ({ t0: n.step.t, x: X(n.x), steps: [n.id] })),
      captions: words ? tree.captions.map((c) => ({ ...c, x0: X(c.x0), x1: X(c.x1), y0: Y(c.y0), y1: Y(c.y1), side: c.align, tag: null, color: '#fff', weight: 400 })).concat(tree.names.map((n) => ({ id: n.id, name: true, agent: n.agent, lines: [n.text], time: '', tag: null, align: 'left', side: 'name',
        x0: X(n.x), x1: X(n.x + n.w), y0: Y(n.y - 14), y1: Y(n.y + 4), color: TREE.helper, weight: 400 }))) : [],
      connectors: [], lineSegs: [], ruler: [], main: rows.length, headWidth: ground,
      now: live ? { x: X(tree.front), ya: Y(-74), yb: Y(60), label: '', cuts: [], next: this.story.next && !this.fit ? { x: X(tree.tip) + 16, y: Y(axisOf(tree)), text: 'next: ' + this.story.next } : null } : null,
      svgW: Math.max(W - ground, Math.ceil(X(tree.right))), totalH: low, contentRight: X(tree.right),
    };
  }

  // ---- drawing ------------------------------------------------------------------------------------------------------------------
  syncRows(moves, now) {
    super.syncRows(moves, now);
    this.rowTracks[this.geo.rows.length] = STILL;
  }

  place(n, parent) { return S('g', { class: 'tPlace', transform: `translate(${f1(n.x)} ${f1(n.y)})${this.geo.ks === 1 ? '' : ` scale(${this.geo.ks.toFixed(3)})`}` }, parent); }
  drawNode(g, n) { drawStep(S('g', { class: 'tStep' }, this.place(n, g)), n.look); }

  // The step that is open has a white ring outside its own.
  ring(n) {
    const g = S('g', { class: 'dSel' + (this.lifted && this.lifted.id === n.id ? ' on' : '') });
    S('circle', { class: 'tStep', r: f1(n.look.size / 2 + 4), fill: 'none', stroke: '#fff', 'stroke-width': '2' }, this.place(n, g));
    return g;
  }

  syncNodes(moves, now) {
    super.syncNodes(moves, now);
    if (this.lifted) { this.lifted.el.remove(); this.lifted = null; this.lift(); }   // (it may look different now, or stand elsewhere)
    // a step comes when the wood has grown as far as it
    if (!moves) return;
    for (const rec of this.live.nodes) if (rec.born === this.pass && rec.e) rec.e.t0 = now + (rec.n.step.kind === 'end' ? 420 : rec.n.look.size >= 40 ? 260 : 140) * this.pace();
  }

  capBuild(rec) {
    const c = rec.c, text = (content, attrs) => { const node = S('text', { 'text-anchor': c.align === 'right' ? 'end' : c.align === 'center' ? 'middle' : 'start', ...attrs }, rec.g); node.textContent = content; return node; };
    rec.g.classList.toggle('tName', !!c.name);
    rec.lines = c.lines.map((line) => text(line, { class: c.name ? 'tNameText' : 'tCapText', fill: c.color }));
    rec.timeEl = c.time ? text(c.time, { class: 'tCapTime', fill: rec.nrec && rec.nrec.n.step.kind === 'task' ? '#f1e8e3' : TREE.mute }) : null;
    rec.tagEl = null;
  }

  capPlace(rec, x0, y0) {
    const c = rec.c, k = this.geo.k, x = f1(c.align === 'right' ? x0 + c.x1 - c.x0 : c.align === 'center' ? x0 + (c.x1 - c.x0) / 2 : x0);
    rec.lines.forEach((line, i) => { line.setAttribute('x', x); line.setAttribute('y', f1(y0 + (15 + 20 * i) * k)); line.setAttribute('font-size', f1((c.name ? 13 : 14.5) * k)); });
    if (rec.timeEl) { rec.timeEl.setAttribute('x', x); rec.timeEl.setAttribute('y', f1(y0 + (20 * c.lines.length + 13) * k)); rec.timeEl.setAttribute('font-size', f1(12 * k)); }
    rec.px = x0; rec.py = y0; rec.pk = k;
  }

  // The threads that take a result back to the trunk, the fruit between the adversary and the checker, and the light
  // round the end.
  syncLinks(moves) {
    const { tree, k, y0 } = this.geo, layer = this.layers.links, seen = new Set();
    this.threads = this.threads || new Map();
    const put = (id, sig, draw) => {
      seen.add(id);
      let rec = this.threads.get(id);
      if (rec && rec.sig === sig) return;
      if (!rec) { rec = { g: S('g', { class: 'tThread' }, layer), sig: '' }; this.threads.set(id, rec); if (moves) rec.g.classList.add('in'); }
      rec.sig = sig;
      rec.g.replaceChildren();
      draw(rec.g);
    };
    const size = k.toFixed(3) + y0;
    if (tree.crown && tree.end) {
      put('sun', size + tree.end.x, (g) => {
        const x = f1(tree.end.x * k), y = f1(y0 + tree.end.y * k), defs = S('radialGradient', { id: 'tSun' }, S('defs', {}, g));
        for (const [at, color, a] of [[0, '#ffffff', 0.30], [0.4, '#cfe6ff', 0.10], [1, '#cfe6ff', 0]]) S('stop', { offset: at, 'stop-color': color, 'stop-opacity': a }, defs);
        S('circle', { cx: x, cy: y, r: f1(120 * k), fill: 'url(#tSun)' }, g);
      });
    }
    for (const t of tree.threads) {
      put(t.id, size + t.pts[0].join() + t.pts[t.pts.length - 1].join() + t.n, (g) => {
        for (let i = 0; i < t.n; i++) {
          const d = pathOf(t.pts, k, y0, (i - (t.n - 1) / 2) * 5.6);
          if (t.color !== 'helper') S('path', { d, fill: 'none', stroke: TREE.bg, 'stroke-opacity': '.5', 'stroke-width': f1(4.6 * k) }, g);
          S('path', { class: 'tLine', d, pathLength: '1', fill: 'none', stroke: THREAD[t.color], 'stroke-opacity': t.color === 'helper' ? '.5' : '.95', 'stroke-width': f1((t.color === 'helper' ? 1.2 : 1.7) * k) }, g);
        }
      });
    }
    tree.fruits.forEach((q, i) => put('fruit' + q.limb + ':' + i, size + q.x.toFixed(1) + q.y.toFixed(1) + q.kept, (g) => {
      const x = q.x * k, y = y0 + q.y * k, r = 6 * k;
      S('path', { d: pathOf(q.line, k, y0), fill: 'none', stroke: TREE.bg, 'stroke-opacity': '.55', 'stroke-width': f1(5 * k) }, g);
      S('path', { d: pathOf(q.line, k, y0), fill: 'none', stroke: TREE.adversary, 'stroke-opacity': q.kept ? '.95' : '.5', 'stroke-width': f1(1.5 * k), 'stroke-dasharray': q.kept ? null : '3 4' }, g);
      S('circle', { cx: f1(x), cy: f1(y), r: f1(r + 3 * k), fill: TREE.bg, 'fill-opacity': '.6' }, g);
      if (q.kept) {
        S('circle', { cx: f1(x), cy: f1(y), r: f1(r), fill: TREE.adversary, stroke: TREE.bg, 'stroke-width': '1.5' }, g);
        S('circle', { cx: f1(x - 1.8 * k), cy: f1(y - 2 * k), r: f1(1.5 * k), fill: '#fff', 'fill-opacity': '.85' }, g);
      } else {
        S('circle', { cx: f1(x), cy: f1(y), r: f1(r), fill: TREE.bg, stroke: TREE.adversary, 'stroke-opacity': '.8', 'stroke-width': '1.4' }, g);
        S('path', { d: `M${f1(x - 2.3 * k)} ${f1(y - 2.3 * k)}l${f1(4.6 * k)} ${f1(4.6 * k)}M${f1(x + 2.3 * k)} ${f1(y - 2.3 * k)}l${f1(-4.6 * k)} ${f1(4.6 * k)}`, stroke: TREE.adversary, 'stroke-opacity': '.9', 'stroke-width': '1.2', 'stroke-linecap': 'round', fill: 'none' }, g);
      }
    }));
    for (const [id, rec] of this.threads) if (!seen.has(id)) { rec.g.remove(); this.threads.delete(id); }
  }

  syncSegs(moves, now) {
    const geo = this.geo, box = this.scroll;
    if (!this.stage) this.stage = new Stage({ area: box.parentNode, canvas: this.canvas, heads: this.heads, svg: this.svg });
    this.stage.set(geo.tree, { k: geo.k, dpr: Math.min(3, window.devicePixelRatio || 1), y0: geo.y0, ground: this.headWidth(), rows: geo.roots, width: geo.svgW, height: geo.totalH, area: box.clientWidth, left: box.scrollLeft, view: box.clientWidth - this.headWidth() }, moves, now, this.pace());
  }

  // Where the run goes on: a soft glow at the ends that are at work, and what comes next beyond the trunk's end.
  syncNow() {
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
      if (!el) { el = document.createElement('div'); el.className = 'tGlow'; el.setAttribute('aria-hidden', 'true'); this.canvas.insertBefore(el, this.svg); this.glows.set(id, el); }
      Object.assign(el.style, { left: f1((x - r) * geo.k) + 'px', top: f1(geo.y0 + (y - r) * geo.k) + 'px', width: f1(2 * r * geo.k) + 'px', height: f1(2 * r * geo.k) + 'px', color });
    }
    for (const [id, el] of this.glows) if (!seen.has(id)) { el.remove(); this.glows.delete(id); }
    const next = geo.now && geo.now.next;
    if (!next) { if (this.nextEl) this.nextEl.remove(); this.nextEl = null; return []; }
    if (!this.nextEl) this.nextEl = S('text', { class: 'dNext tNext' });
    if (this.nextEl.textContent !== next.text) this.nextEl.textContent = next.text;
    this.nextEl.setAttribute('x', f1(next.x)); this.nextEl.setAttribute('y', f1(next.y + 4));
    return [this.nextEl];
  }

  // One frame: what grows, the light along the fibres, then all that GraphView moves.
  step(now) {
    let on = false;
    if (this.stage && this.geo && this.layers) {
      if (now === Infinity) this.stage.finish();
      else on = this.stage.frame(now);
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
      captions: geo.captions.filter((c) => !c.name).map((c) => ({ id: c.id, x0: c.x0, y0: c.y0, x1: c.x1, y1: c.y1, lines: c.lines, time: c.time })),
      names: t.names.map((n) => n.text), rows: geo.rows.map((r) => ({ id: r.agent.id, role: r.agent.role, name: r.agent.name, y: r.y })),
      limbs: t.limbs.map((L) => ({ id: L.id, key: L.key, role: L.role, side: L.side, state: L.state, x: L.x, end: L.end, live: !!L.live, leaves: L.state === 'leaves' ? L.clumps.length : 0 })),
      threads: t.threads.map((q) => ({ id: q.id, to: q.to, color: q.color, n: q.n })), fruits: t.fruits.map((q) => q.kept), crown: !!t.crown, frayed: !!t.fray || !!t.stopped,
      now: geo.now ? { x: geo.now.x, next: geo.now.next ? geo.now.next.text : null } : null, start: this.story.start,
    };
  }
}

const INK = [TREE.coder, TREE.completion, TREE.adversary, TREE.checker, TREE.amber, TREE.helper];
function roleInk(role) { return INK[COLOR[role]] || TREE.white; }
function axisOf(tree) { return tree.tipY; }

export { clockText };
