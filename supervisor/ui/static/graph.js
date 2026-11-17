// The run graph: one lane per agent, time left to right (layout.js), drawn from the scene
// (scene.js). Only what is near the visible window is in the DOM, so long runs stay fast.
//
// Static parts (tracks that ended, edges, nodes, labels, strands, bands) are drawn when the
// map, the zoom or the window changes. Live parts (the now line, open tracks and their glowing
// heads, running strands, the NNFC ring, what comes next) are drawn about ten times a second
// while the run moves. Nothing else moves.

import { BG, PILL, clock, el, hexA, kTok, num, timeText, wallTime } from './fmt.js';
import { icon } from './icons.js';
import { LABEL_MIN_ZOOM, ZOOMS, arrowHead, bezierD, bezierPoint, chipText, edgePath, fitZoom, layout, strandBoxes, strandGeometry,
  strandWords } from './layout.js';
import { C, EDGE, buildScene, failedRow, laneColor, relations, segmentAt } from './scene.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const HEAD_W = 196;
const HEAD_W_PHONE = 64;
const LIVE_MS = 110;

function svg(tag, attrs) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const key of Object.keys(attrs || {})) if (attrs[key] != null) node.setAttribute(key, attrs[key]);
  return node;
}

const f1 = (v) => (Math.round(v * 10) / 10).toFixed(1);

// The seconds a compaction has run, as shown next to its spinning arc.
const ringSeconds = (now, started) => Math.max(0, Math.floor(now - started)) + ' s';

// The color of a key step: its result for commands, verdicts and the end; else its lane's.
function nodeColor(scene, n) {
  const row = n.row || {};
  const lane = scene.laneById.get(n.lane);
  const laneCol = lane ? lane.color : C.muted;
  if (n.shape === 'skip') return C.warn;
  if (row.k === 'end') return PILL[row.c] || (row.st === 'fail' ? C.fail : C.completion);
  if (row.st === 'fail' || row.st === 'deny') return C.fail;
  if (row.k === 'exec' && row.st === 'ok' && n.key) return C.ok;
  if (row.k === 'review') {
    const pill = (row.p || [])[0];
    if (pill && pill[0] === 'accept') return C.ok;
    if (pill && pill[0] === 'send back') return C.fail;
  }
  if (row.k === 'attack' && (row.p || []).some((p) => p[0] === 'possible findings')) return C.warn;
  return laneCol;
}

function nodeIcon(n) {
  const row = n.row || {};
  if (row.k === 'exec') return row.st === 'fail' ? 'fail' : (row.st === 'ok' ? 'ok' : 'exec');
  if (n.shape === 'skip') return 'skip';
  if (row.k === 'alert') return row.i === 'alert' ? 'bolt' : 'watch';
  if (row.k === 'check') return 'funnel';
  if (row.k === 'end') return row.i === 'stop' ? 'stop' : (row.st === 'fail' ? 'error' : 'ready');
  if (row.k === 'batch') return 'batch';
  if (row.k === 'patch') return 'done';
  return row.i || row.k || 'unknown';
}

export class GraphView {
  constructor(model, parts, handlers) {
    this.model = model;
    Object.assign(this, parts);  // scroll, heads, canvas, layer, svg, bandsEl, rulerEl, nowEl, nowChip, future, tip, ctl
    this.handlers = handlers;
    this.zoom = 1;               // a level, or 'fit'
    this.fitZ = 1;
    this.follow = true;
    this.sel = '';
    this.hover = '';
    this.expanded = new Set();
    this.scene = null;
    this.L = null;
    this.version = -1;
    this.window = null;
    this.els = new Map();        // drawn node id -> {node, label}
    this.own = { left: 0, top: 0 };  // where the page itself last put the scroll (not a person)
    this.frame = 0;
    this.measureCtx = null;
    this.layouts = new Map();
    this.ensureMeasure();
    this.wire();
    this.timer = setInterval(() => this.live(), LIVE_MS);
  }

  // ---- text measure for labels (the page's own font) ------------------------------------
  ensureMeasure() {
    const probe = el('span', { class: 'gLabel', text: 'x' });
    probe.style.position = 'absolute';
    probe.style.visibility = 'hidden';
    document.body.appendChild(probe);
    const style = getComputedStyle(probe);
    const font = style.fontWeight + ' ' + style.fontSize + ' ' + style.fontFamily;
    probe.remove();
    const canvas = document.createElement('canvas');
    this.measureCtx = canvas.getContext('2d');
    this.measureCtx.font = font;
    this.measureCache = new Map();
    this.measure = (text) => {
      let w = this.measureCache.get(text);
      if (w == null) {
        w = this.measureCtx.measureText(text).width + 8;
        if (this.measureCache.size > 20000) this.measureCache.clear();
        this.measureCache.set(text, w);
      }
      return w;
    };
  }

  headWidth() { return window.matchMedia('(max-width: 640px)').matches ? HEAD_W_PHONE : HEAD_W; }
  zoomValue() { return this.zoom === 'fit' ? this.fitZ : this.zoom; }
  settings() { return this.handlers.settings(); }

  // ---- input --------------------------------------------------------------------------------
  wire() {
    const box = this.scroll;
    box.addEventListener('wheel', (event) => {
      const vOver = box.scrollHeight > box.clientHeight + 2;
      if (Math.abs(event.deltaY) > Math.abs(event.deltaX) && !event.shiftKey && !vOver && !event.ctrlKey) {
        box.scrollLeft += event.deltaY;
        event.preventDefault();
      }
      this.setFollow(false);
    }, { passive: false });
    box.addEventListener('pointerdown', (event) => {
      if (event.button !== 0 || (event.target.closest && event.target.closest('button,input,a,.gHead'))) return;
      this.drag = { x: event.clientX, y: event.clientY, l: box.scrollLeft, t: box.scrollTop, moved: false, id: event.pointerId };
    });
    box.addEventListener('pointermove', (event) => {
      const d = this.drag;
      if (!d) return;
      const mx = event.clientX - d.x, my = event.clientY - d.y;
      if (!d.moved && Math.abs(mx) + Math.abs(my) > 4) {
        d.moved = true;
        this.setFollow(false);
        try { box.setPointerCapture(d.id); } catch (err) { /* the pointer left */ }
        box.classList.add('dragging');
      }
      if (d.moved) { box.scrollLeft = d.l - mx; box.scrollTop = d.t - my; }
    });
    const up = () => {
      if (this.drag) { box.classList.remove('dragging'); this.dragged = this.drag.moved; }
      this.drag = null;
    };
    box.addEventListener('pointerup', up);
    box.addEventListener('pointercancel', up);
    box.addEventListener('scroll', () => {
      if (!this.drag && !this.ownScroll()) this.setFollow(false);
      this.schedule(false);
    }, { passive: true });
    box.addEventListener('keydown', (event) => this.onKey(event));
    this.canvas.addEventListener('mouseover', (event) => {
      const target = event.target.closest ? event.target.closest('[data-nid]') : null;
      this.setHover(target ? target.dataset.nid : '');
    });
    this.canvas.addEventListener('mouseleave', () => this.setHover(''));
    this.canvas.addEventListener('click', (event) => {
      if (this.dragged) { this.dragged = false; return; }
      const target = event.target.closest ? event.target.closest('[data-nid]') : null;
      if (!target) return;
      const id = target.dataset.nid;
      const n = this.scene && this.scene.byId.get(id);
      if (n) this.handlers.onSelect(this.rowOf(n), { from: 'graph' });
      else if (this.model.hasNode(id)) this.handlers.onSelect(id, { from: 'graph' });  // a divider
    });
    this.heads.addEventListener('click', (event) => {
      const head = event.target.closest ? event.target.closest('.gHead') : null;
      if (!head || !head.dataset.lane) return;
      const lane = this.scene && this.scene.laneById.get(head.dataset.lane);
      if (!lane) return;
      if (lane.collapsed || this.expanded.has(lane.id)) {
        if (this.expanded.has(lane.id)) this.expanded.delete(lane.id); else this.expanded.add(lane.id);
        this.version = -1;
        this.schedule(true);
        return;
      }
      if (lane.agent) this.handlers.onAgent(lane.agent.id);
    });
    // A new size: the browser may clamp the scroll (not a pan), and Follow puts now (or the end) back in view.
    if (typeof ResizeObserver === 'function') {
      new ResizeObserver(() => {
        this.window = null; this.fitDirty = true; this.resized = true;
        this.schedule(true);
      }).observe(box);
    }
    const c = this.ctl;
    c.zoomOut.addEventListener('click', () => this.stepZoom(-1));
    c.zoomIn.addEventListener('click', () => this.stepZoom(1));
    c.zoomFit.addEventListener('click', () => this.setZoom(this.zoom === 'fit' ? 1 : 'fit'));
    c.follow.addEventListener('click', () => this.setFollow(!this.follow, { scroll: true }));
  }

  onKey(event) {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === '+' || event.key === '=') { this.stepZoom(1); event.preventDefault(); return; }
    if (event.key === '-' || event.key === '_') { this.stepZoom(-1); event.preventDefault(); return; }
    if (event.key === '0') { this.setZoom('fit'); event.preventDefault(); return; }
    if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Enter', ' '].includes(event.key)) return;
    const target = event.target.closest ? event.target.closest('[data-nid]') : null;
    if (!target) return;
    const scene = this.scene, L = this.L;
    const current = scene.byId.get(target.dataset.nid);
    if (!current) return;
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); this.handlers.onSelect(this.rowOf(current), { from: 'graph' }); return; }
    const p = L.pos.get(current.id);
    let best = null, score = Infinity;
    const laneIndex = new Map(scene.lanes.map((lane, i) => [lane.id, i]));
    for (const n of scene.nodes) {
      if (n.id === current.id || !this.drawable(n)) continue;
      const q = L.pos.get(n.id);
      if (!q) continue;
      let s = Infinity;
      if (event.key === 'ArrowRight' && q.x > p.x + 0.5) s = (q.x - p.x) + Math.abs(q.y - p.y) * 4;
      if (event.key === 'ArrowLeft' && q.x < p.x - 0.5) s = (p.x - q.x) + Math.abs(q.y - p.y) * 4;
      const dl = laneIndex.get(n.lane) - laneIndex.get(current.lane);
      if (event.key === 'ArrowDown' && dl > 0) s = dl * 1000 + Math.abs(q.x - p.x);
      if (event.key === 'ArrowUp' && dl < 0) s = -dl * 1000 + Math.abs(q.x - p.x);
      if (s < score) { score = s; best = n; }
    }
    if (!best) return;
    event.preventDefault();
    this.focusId = best.id;
    this.reveal(best.id);
    this.render(true);
  }

  // ---- state ---------------------------------------------------------------------------
  setHover(id) {
    if (id === this.hover) return;
    this.hover = id;
    this.applyDim();
    this.renderTip();
  }

  setFollow(on, { scroll = false } = {}) {
    if (this.follow === on) { if (on && scroll) this.followNow(true); return; }
    this.follow = on;
    this.ctl.follow.setAttribute('aria-pressed', on ? 'true' : 'false');
    this.ctl.follow.classList.toggle('on', on);
    if (on && scroll) this.followNow(true);
  }

  stepZoom(direction) {
    const z = this.zoomValue();
    let index = ZOOMS.reduce((best, value, i) => Math.abs(value - z) < Math.abs(ZOOMS[best] - z) ? i : best, 0);
    if (direction > 0 && ZOOMS[index] <= z + 1e-6) index += 1;
    if (direction < 0 && ZOOMS[index] >= z - 1e-6) index -= 1;
    this.setZoom(ZOOMS[Math.max(0, Math.min(ZOOMS.length - 1, index))]);
  }

  setZoom(zoom) {
    // Keep the moment under the middle of the view where it was.
    const box = this.scroll;
    const headW = this.headWidth();
    let anchor = null;
    if (this.L) {
      const mid = box.scrollLeft + (box.clientWidth - headW) / 2;
      anchor = this.timeAtX(mid);
    }
    this.zoom = zoom;
    if (zoom === 'fit') this.fitDirty = true;
    this.update(true);
    this.render(true);  // the canvas takes its new width first
    if (zoom === 'fit') { this.setScroll(0); this.setFollow(false); }
    else if (this.follow) this.followNow(true);
    else if (anchor != null) this.setScroll(this.L.X(anchor) - (box.clientWidth - headW) / 2);
    this.render(true);
    this.renderControls();
    this.handlers.onZoom && this.handlers.onZoom();
  }

  timeAtX(x) {
    const L = this.L;
    if (!L || !L.T.length) return null;
    const { T, xs } = L;
    if (x <= xs[0]) return T[0];
    for (let i = 1; i < T.length; i++) {
      if (xs[i] >= x) return xs[i] === xs[i - 1] ? T[i] : T[i - 1] + (x - xs[i - 1]) / (xs[i] - xs[i - 1]) * (T[i] - T[i - 1]);
    }
    return T[T.length - 1];
  }

  setScroll(left) {
    const box = this.scroll;
    box.scrollLeft = Math.max(0, left);
    this.own.left = box.scrollLeft;  // as the browser kept it (it clamps to the canvas)
  }

  // Whether the scroll is where the page itself put it, or where the browser moved it because the
  // canvas got narrower (or the box wider) than that place allows: either way not a person's scroll.
  // Told by position, not by time: a slow frame can deliver the page's own scroll event late.
  ownScroll() {
    const box = this.scroll;
    const maxLeft = Math.max(0, box.scrollWidth - box.clientWidth);
    const maxTop = Math.max(0, box.scrollHeight - box.clientHeight);
    const left = box.scrollLeft, top = box.scrollTop;
    const leftOwn = Math.abs(left - this.own.left) <= 1 || (left >= maxLeft - 1 && this.own.left >= maxLeft - 1);
    const topOwn = Math.abs(top - this.own.top) <= 1 || (top >= maxTop - 1 && this.own.top >= maxTop - 1);
    if (leftOwn && topOwn) {
      // A clamp moved it: that is now the page's place.
      this.own.left = left;
      this.own.top = top;
      return true;
    }
    return false;
  }

  select(rowId) {
    this.sel = rowId || '';
    this.render(true);
  }

  // The scene node that stands for a row: itself, its check's wake, or (a small step that is not
  // drawn) the latest drawn step of its agent before it.
  nodeForRow(rowId) {
    const scene = this.scene;
    if (!scene || !rowId) return null;
    const direct = scene.nodeOf.get(rowId);
    if (direct && this.drawable(scene.byId.get(direct))) return direct;
    const strand = scene.strands.find((k) => k.row.id === rowId);
    if (strand) return strand.batch && scene.byId.has(strand.batch) ? strand.batch : strand.id;
    const row = this.model.byId.get(rowId) || this.model.tickById.get(rowId);
    if (!row) return null;
    const index = this.model.rowIndex.get(rowId);
    if (index != null) {
      for (let i = index; i >= 0; i--) {
        const other = this.model.rows[i];
        if (other.a !== row.a) continue;
        const id = scene.nodeOf.get(other.id);
        if (id && this.drawable(scene.byId.get(id))) return id;
      }
    }
    const root = this.model.rootId();
    return root && scene.byId.has(root) ? root : null;
  }

  rowOf(n) {
    if (n.wakeOf) return n.wakeOf;
    if (n.row) return n.row.id;
    return n.id;
  }

  reveal(sceneId) {
    const L = this.L;
    if (!L) return;
    let p = L.pos.get(sceneId);
    if (!p) {
      const k = this.scene.strands.find((s) => s.id === sceneId);
      if (k) p = { x: L.X(k.s), y: L.laneY[k.lane] };
    }
    if (!p) return;
    const box = this.scroll, headW = this.headWidth();
    const view = box.clientWidth - headW;
    if (p.x < box.scrollLeft + 40 || p.x > box.scrollLeft + view - 80) {
      this.setFollow(false);
      this.setScroll(p.x - view * 0.4);
    }
    const top = p.y - 60, bottom = p.y + 60;
    if (top < box.scrollTop || bottom > box.scrollTop + box.clientHeight) {
      box.scrollTop = Math.max(0, p.y - box.clientHeight / 2);
      this.own.top = box.scrollTop;
    }
  }

  // ---- scene and layout -----------------------------------------------------------------
  schedule(structural) {
    if (structural) this.needUpdate = true;
    if (this.frame) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = 0;
      if (this.needUpdate) { this.needUpdate = false; this.update(false); }
      this.render(false);
    });
  }

  show() {
    const s = this.settings();
    return { labels: s.labels, small: s.small, ticks: s.ticks, ghosts: s.ghosts };
  }

  drawable(n) {
    if (!n) return false;
    const show = this.show();
    if (n.tick === 'wcheck' && !show.ticks) return false;
    if (!n.key && !n.tick && !n.free && n.shape !== 'wake' && !show.small) return false;
    return true;
  }

  update(force) {
    const model = this.model;
    const show = this.show();
    const now = this.handlers.nowSeconds();
    const box = this.scroll;
    const key = [model.graphVersion, model.narr.v, model.showNarr, show.labels, show.small, show.ticks, show.ghosts,
      this.expanded.size, [...this.expanded].join(','), box.clientHeight > 0, model.timeMode].join('|');
    const area = this.room();
    if (!force && key === this.version && this.scene) {
      if (area !== this.roomUsed) {
        // A new height: the same scene laid out again for it (a fit search only when fitting).
        this.roomUsed = area;
        this.layouts.clear();
        if (this.zoom === 'fit') this.refit();
        else this.L = this.layoutAt(this.zoom);
        this.window = null;
        this.handlers.onLayout && this.handlers.onLayout();
      }
      return;
    }
    this.version = key;
    this.roomUsed = area;
    // Many agents: a closed subagent's lane is a thin line until it is opened.
    let scene = buildScene(model, { now, show, collapseClosed: false });
    // Measured against the graph's height with the terminal folded, so opening the terminal folds nothing.
    const room = window.innerHeight - 58 - 110;
    const subagents = scene.lanes.filter((lane) => lane.sub).length;
    const tall = subagents >= 5 && this.laneHeight(scene) > room - 40;
    if (tall) {
      scene = buildScene(model, { now, show, collapseClosed: true });
      for (const lane of scene.lanes) if (lane.collapsed && this.expanded.has(lane.id)) { lane.collapsed = false; lane.top = 30; lane.bottom = 34; }
    }
    scene.nodes = scene.nodes.filter((n) => this.drawable(n));
    scene.byId = new Map(scene.nodes.map((n) => [n.id, n]));
    scene.edges = scene.edges.filter((e) => scene.byId.has(e.from) && scene.byId.has(e.to));
    this.scene = scene;
    this.rel = relations(scene);
    this.layouts.clear();
    this.L = this.layoutAt(this.zoomValue());
    if (this.zoom === 'fit' || this.fitDirty) this.refit();
    this.window = null;
    this.handlers.onLayout && this.handlers.onLayout();
  }

  laneHeight(scene) {
    let total = 64;
    scene.lanes.forEach((lane, i) => { if (i) total += lane.top + scene.lanes[i - 1].bottom; });
    return total + 60;
  }

  layoutAt(zoom) {
    const room = this.room();
    const key = zoom + '|' + this.show().labels + '|' + room;
    let L = this.layouts.get(key);
    if (!L) {
      L = layout(this.sceneForLayout(), { zoom, labels: this.show().labels, measure: this.measure, room });
      this.layouts.set(key, L);
    }
    return L;
  }

  // The largest zoom level up to 100 % at which the whole run fits in ``width``.
  zoomFitting(width) {
    for (const zoom of ZOOMS.filter((z) => z <= 1).reverse()) {
      if (this.layoutAt(zoom).xRight + 40 <= width) return zoom;
    }
    return ZOOMS[0];  // a very long run: the smallest level (Fit goes further on request)
  }

  // The graph's area for its lanes: the scroll box's height, less the floating controls at its bottom.
  room() {
    const box = this.scroll;
    if (!box.clientHeight) return 0;
    const bar = this.ctl.follow && this.ctl.follow.closest ? this.ctl.follow.closest('.gControls') : null;
    return Math.max(0, Math.round(box.clientHeight - (bar ? bar.offsetHeight + 20 : 0)));
  }

  sceneForLayout() {
    const scene = this.scene;
    return { lanes: scene.lanes, nodes: scene.nodes, edges: scene.edges, strands: scene.strands, times: scene.times,
      start: scene.start, end: scene.ended ? scene.end : null };
  }

  refit() {
    this.fitDirty = false;
    const box = this.scroll;
    const available = (box.clientWidth || 1200) - this.headWidth() - 30;
    const room = this.room();
    const fit = fitZoom(this.sceneForLayout(), available, { labels: this.show().labels, measure: this.measure, room });
    this.fitZ = fit.zoom;
    this.layouts.set(fit.zoom + '|' + this.show().labels + '|' + room, fit.layout);
    if (this.zoom === 'fit') this.L = fit.layout;
  }

  // ---- drawing --------------------------------------------------------------------------
  render(force) {
    if (!this.scene) this.update(true);
    if (this.zoom === 'fit' && this.fitDirty) { this.refit(); this.window = null; }
    const L = this.L;
    if (!L) return;
    const scene = this.scene;
    const box = this.scroll;
    const headW = this.headWidth();
    const now = this.handlers.nowSeconds();
    const xNow = L.X(scene.ended ? scene.end : now);
    // The canvas ends after the run's last words; while it runs, room for now and what comes next.
    const ghosts = !scene.ended && this.show().ghosts ? scene.ghosts.length : 0;
    const width = Math.ceil(scene.ended ? L.xRight + 60
      : Math.max(xNow + 340, L.xRight + 60, ghosts ? xNow + 70 + (ghosts - 1) * 130 + 300 : 0));
    const height = Math.max(L.height, (box.clientHeight || 600));
    if (this.canvas.style.width !== width + 'px') this.canvas.style.width = width + 'px';
    if (this.canvas.style.height !== height + 'px') this.canvas.style.height = height + 'px';
    this.heads.style.minHeight = height + 'px';
    this.width = width;
    this.height = height;
    if (this.follow && !this.drag) this.followNow(this.resized);
    this.resized = false;
    const view = Math.max(200, box.clientWidth - headW);
    const left = Math.max(0, Math.min(box.scrollLeft, width + headW - box.clientWidth));
    const w = this.window;
    // The drawn window still covers the view (its ends at the canvas's ends count as covered).
    if (!force && w && w.L === L && (w.x0 <= 0 || left > w.x0 + view * 0.4) && (w.x1 >= width || left + view < w.x1 - view * 0.4)) {
      this.live();
      return;
    }
    const x0 = Math.max(0, left - view * 1.5), x1 = Math.min(width, left + view * 2.5);
    this.window = { x0, x1, L };
    this.drawStatic(x0, x1, height);
    this.renderHeads();
    this.live();
    this.renderControls();
  }

  followNow(force) {
    const L = this.L;
    if (!L || this.scene.ended && !force) return;
    const box = this.scroll;
    const view = box.clientWidth - this.headWidth();
    // "Now" at 62 % of the view while the run moves; after its end, the end and its words at the right edge.
    const target = this.scene.ended ? Math.max(0, L.xRight + 48 - view) : Math.max(0, L.X(this.handlers.nowSeconds()) - view * 0.62);
    const reach = Math.min(target, Math.max(0, box.scrollWidth - box.clientWidth));  // no scroll it cannot make
    if (Math.abs(box.scrollLeft - reach) > 1) this.setScroll(reach);
  }

  inView(a, b) { return b >= this.window.x0 && a <= this.window.x1; }

  drawStatic(x0, x1, height) {
    const scene = this.scene, L = this.L, model = this.model;
    const show = this.show();
    const now = this.handlers.nowSeconds();
    const tNow = scene.ended ? scene.end : now;
    // SVG layer: tracks that ended, context bands, edges, strands.
    const root = this.svg;
    root.setAttribute('width', Math.ceil(x1 - x0));
    root.setAttribute('height', Math.ceil(height));
    root.setAttribute('viewBox', Math.floor(x0) + ' 0 ' + Math.ceil(x1 - x0) + ' ' + Math.ceil(height));
    root.style.left = Math.floor(x0) + 'px';
    root.replaceChildren();
    const gBands = svg('g'), gSegs = svg('g'), gEdges = svg('g'), gStrands = svg('g');
    root.append(gBands, gSegs, gStrands, gEdges);
    this.staticEls = [];
    // Lane guides.
    for (const lane of scene.lanes) {
      const y = L.laneY[lane.id];
      gSegs.appendChild(svg('line', { x1: x0, x2: x1, y1: y, y2: y, class: 'gGuide' }));
    }
    // Context bands: how full each agent's context is, while it holds one (a worker until its last step,
    // a supervision agent during its checks).
    for (const lane of scene.lanes) {
      const pts = scene.ctx.get(lane.id);
      if (!pts || pts.length < 1 || lane.collapsed) continue;
      const agent = lane.agent;
      const limit = (agent && agent.ctxLimit) || 42000;
      const segs = scene.segs.get(lane.id) || [];
      const spans = [];
      if (['coder', 'revision', 'subagent'].includes(lane.role)) {
        const busy = segs.filter((seg) => seg[2] !== 'idle');
        const last = busy.length ? busy[busy.length - 1] : null;
        spans.push([pts[0][0], last ? (last[1] != null ? last[1] : tNow) : tNow]);
      } else {
        for (const seg of segs) if (seg[2] === 'work') spans.push([seg[0], seg[1] != null ? seg[1] : tNow]);
      }
      for (const [from, to] of spans) {
        const band = this.band(pts, Math.min(tNow, to), L, L.laneY[lane.id], limit, x0, x1, from);
        if (band) gBands.appendChild(svg('path', { d: band, fill: hexA(lane.color, 0.17), class: 'gBand', 'data-lane': lane.id }));
      }
    }
    // Tracks.
    for (const lane of scene.lanes) {
      const y = L.laneY[lane.id];
      if (lane.off) {
        gSegs.appendChild(svg('line', { x1: Math.max(x0, L.X(scene.start)), x2: x1, y1: y, y2: y, class: 'gTrack off' }));
        continue;
      }
      for (const seg of scene.segs.get(lane.id) || []) {
        const a = seg[0], b = seg[1];
        if (b == null) continue;  // open: live()
        const xa = L.X(a), xb = L.X(b);
        if (!this.inView(xa, xb) || xb - xa < 0.5) continue;
        gSegs.appendChild(this.segment(seg[2], lane, xa, xb, y, false));
        this.caption(gSegs, seg, lane, xa, xb, y);
      }
    }
    // Edges; a new one gets a bright dot that travels along it once.
    this.edgeEls = [];
    const travellers = [];
    this.travelled = this.travelled || new Set();
    for (const e of scene.edges) {
      const a = L.pos.get(e.from), b = L.pos.get(e.to);
      if (!a || !b || !this.inView(Math.min(a.x, b.x), Math.max(a.x, b.x))) continue;
      const na = scene.byId.get(e.from), nb = scene.byId.get(e.to);
      const P = edgePath(a, b, (na.r || 5) + 1, (nb.r || 5) + 2);
      const style = EDGE[e.kind] || EDGE.signal;
      const g = svg('g', { class: 'gEdge', 'data-from': e.from, 'data-to': e.to, 'data-kind': e.kind });
      g.appendChild(svg('path', { d: bezierD(P), fill: 'none', stroke: style.c, 'stroke-width': style.w, 'stroke-dasharray': style.dash || null,
        'stroke-linecap': 'round' }));
      g.appendChild(svg('path', { d: arrowHead(P, 7), fill: style.c }));
      gEdges.appendChild(g);
      this.edgeEls.push(g);
      if (model.isFresh(this.rowOf(nb)) && !scene.ended && !this.travelled.has(e.id)) {
        this.travelled.add(e.id);
        travellers.push(this.traveller(P, style.c));
      }
    }
    // Strands: Smart Execution and long commands; the log distiller's taper.
    this.strandEls = [];
    const layerItems = [];
    for (const k of scene.strands) {
      const level = L.levels.get(k.id) || 0;
      const from = k.batch ? L.pos.get(k.batch) : null;
      const to = k.to ? L.pos.get(k.to) : null;
      const geo = strandGeometry(k, L, level, from, to, !!k.taper);
      const xEnd = geo.xe != null ? geo.xe : L.X(tNow);
      if (!this.inView(geo.xf, Math.max(xEnd, to ? to.x : xEnd))) continue;
      const lane = scene.laneById.get(k.lane);
      const col = lane ? lane.color : C.coder;
      const g = svg('g', { class: 'gStrand', 'data-strand': k.id, 'data-row': k.row.id });
      g.appendChild(svg('path', { d: bezierD(geo.rise), fill: 'none', stroke: hexA(col, 0.85), 'stroke-width': 1.6 }));
      if (geo.xq != null && geo.xq > geo.xs0 + 0.5) {
        g.appendChild(svg('path', { d: 'M' + f1(geo.xs0) + ' ' + geo.yk + ' L' + f1(geo.xq) + ' ' + geo.yk, stroke: hexA(col, 0.6),
          'stroke-width': 1.6, 'stroke-dasharray': '1.5 4', fill: 'none', class: 'queued' }));
      }
      if (geo.xe != null) {
        if (geo.xe > geo.xRun + 0.5) g.appendChild(svg('path', { d: 'M' + f1(geo.xRun) + ' ' + geo.yk + ' L' + f1(geo.xe) + ' ' + geo.yk, stroke: col, 'stroke-width': 2, fill: 'none' }));
        if (geo.taper) {
          const d = 'M' + geo.taper.map((p) => f1(p[0]) + ' ' + f1(p[1])).join(' L') + ' Z';
          g.appendChild(svg('path', { d, fill: hexA(C.distill, 0.5), stroke: C.distill, 'stroke-width': 0.8, class: 'gTaper' }));
          layerItems.push(this.chip(geo.chip, k));
        } else if (geo.ret) {
          g.appendChild(svg('path', { d: bezierD(geo.ret), fill: 'none', stroke: hexA(col, 0.55), 'stroke-width': 1.3 }));
        }
      }
      gStrands.appendChild(g);
      this.strandEls.push(g);
      if (show.labels && L.withLabels) layerItems.push(this.tiny(k, geo, tNow));
    }
    // Stage bands and the ruler.
    this.drawBands(x0, x1, tNow);
    this.drawRuler(x0, x1, tNow);
    // Nodes and labels (DOM, so they can be focused and clicked).
    this.drawNodes(x0, x1, layerItems.concat(travellers));
    this.drawDividers(x0, x1, height);
    this.applyDim();
  }

  band(pts, until, L, y, limit, x0, x1, from = -Infinity) {
    if (!pts.length) return '';
    const top = [], bottom = [];
    const thick = (v) => 1.6 + 9 * Math.min(1, v / limit);
    const first = Math.max(pts[0][0], from);
    if (until <= first) return '';
    const push = (t, v) => { const x = L.X(t); const hw = thick(v); top.push([x, y - hw]); bottom.push([x, y + hw]); };
    let prev = null;
    // The value when the span starts: the last measurement before it.
    for (const [t, v] of pts) if (t <= first) prev = [first, v];
    if (prev) push(prev[0], prev[1]);
    for (const [t, v] of pts) {
      if (t <= first) continue;
      if (t > until) break;
      if (prev && L.X(t) - L.X(prev[0]) > 8) {
        // Between two measurements the context changes linearly; sample it so the band is smooth.
        const steps = Math.min(40, Math.floor((L.X(t) - L.X(prev[0])) / 8));
        for (let s = 1; s < steps; s++) { const tt = prev[0] + (t - prev[0]) * s / steps; push(tt, prev[1] + (v - prev[1]) * s / steps); }
      }
      push(t, v);
      prev = [t, v];
    }
    if (prev && until > prev[0]) push(until, prev[1]);
    if (top.length < 2) return '';
    if (top[top.length - 1][0] < x0 || top[0][0] > x1) return '';
    const all = top.concat(bottom.reverse());
    return 'M' + all.map((p) => f1(p[0]) + ' ' + f1(p[1])).join(' L') + ' Z';
  }

  segment(type, lane, xa, xb, y, live) {
    const col = type === 'nnfc' ? C.nnfc : lane.color;
    if (type === 'work' || type === 'nnfc') {
      const g = svg('g', { class: 'gSeg ' + type + (live ? ' live' : ''), 'data-lane': lane.id });
      g.appendChild(svg('line', { x1: f1(xa), x2: f1(xb), y1: y, y2: y, stroke: col, 'stroke-width': 3, 'stroke-linecap': 'round',
        class: type === 'nnfc' ? 'nnfcLine' : null }));
      if (live) g.appendChild(svg('line', { x1: f1(xa), x2: f1(xb), y1: y, y2: y, class: 'gFlow', 'stroke-width': 3 }));
      return g;
    }
    const styles = { wait: ['2', '5 4', 0.5], sleep: ['2', '1.5 4', 0.42], watch: ['2', '1.5 4', 0.55], idle: ['1', null, 0.2],
      standby: ['1', null, 0.35] };
    const [w, dash, alpha] = styles[type] || ['1', null, 0.3];
    return svg('line', { x1: f1(xa), x2: f1(xb), y1: y, y2: y, stroke: hexA(col, alpha), 'stroke-width': w,
      'stroke-dasharray': dash, 'stroke-linecap': type === 'sleep' || type === 'watch' ? 'round' : null,
      class: 'gSeg ' + type, 'data-lane': lane.id });
  }

  caption(group, seg, lane, xa, xb, y) {
    const text = seg[3];
    if (!text || lane.collapsed || seg[2] === 'work') return;
    const need = text.length * 5.9 + 60;
    if (xb - xa < need) return;
    const x = (xa + xb) / 2;
    const bg = svg('rect', { x: f1(x - text.length * 2.95 - 7), y: y - 7, width: f1(text.length * 5.9 + 14), height: 14, rx: 3, fill: BG, class: 'gCapBg' });
    const t = svg('text', { x: f1(x), y: y + 3.5, 'text-anchor': 'middle', class: 'gCap' });
    t.textContent = text;
    group.append(bg, t);
  }

  traveller(P, color) {
    const dot = el('span', { class: 'gTravel', 'aria-hidden': 'true' });
    dot.style.offsetPath = "path('" + bezierD(P) + "')";
    dot.style.background = '#FFFFFF';
    dot.style.boxShadow = '0 0 10px 3px ' + hexA(color, 0.8);
    dot.addEventListener('animationend', () => dot.remove());
    return dot;
  }

  chip(point, k) {
    const chip = el('span', { class: 'gChip', 'aria-hidden': 'true', 'data-strand': k.id, 'data-row': k.row.id });
    chip.style.left = f1(point[0] - 10) + 'px';
    chip.style.top = f1(point[1] - 10) + 'px';
    const ring = el('span', { class: 'gChipRing' }, icon('funnel', 11));
    chip.append(ring, el('span', { class: 'gChipText', text: chipText(k) }));
    return chip;
  }

  tiny(k, geo, tNow) {
    const text = strandWords(k, tNow);
    const span = el('span', { class: 'gTiny' + (k.q != null && (k.t0 == null || tNow < k.t0) ? ' queued' : ''), 'aria-hidden': 'true', 'data-strand': k.id, 'data-row': k.row.id, text });
    span.style.left = f1(geo.xs0 + 4) + 'px';
    span.style.top = f1(geo.yk - 12) + 'px';
    return span;
  }

  drawBands(x0, x1, tNow) {
    const L = this.L;
    const tint = { Coding: 'coding', Review: 'review', Adversary: 'adversary', 'Follow-up': 'followup', Done: 'done' };
    const out = [];
    for (const v of this.scene.visits) {
      if (v.a > tNow + 1e-6) continue;
      const xa = L.X(v.a);
      const xb = v.b == null ? Math.max(L.X(tNow), xa + 120, this.scene.ended ? L.xEnd + 48 : 0) : L.X(Math.min(v.b, tNow));
      if (xb - xa < 2 || !this.inView(xa, xb)) continue;
      const band = el('div', { class: 'gStage ' + (tint[v.stage] || 'coding'), 'aria-hidden': 'true' });
      band.style.left = f1(xa) + 'px';
      band.style.width = f1(xb - xa) + 'px';
      if (xb - xa >= 90) {
        band.appendChild(el('span', { class: 'gStageName', text: v.stage.toUpperCase() + (v.result && v.b != null && v.b <= tNow ? ' · ' + v.result.toUpperCase() : '') }));
      }
      out.push(band);
    }
    this.bandsEl.replaceChildren(...out);
  }

  drawRuler(x0, x1, tNow) {
    const L = this.L, start = this.scene.start;
    const steps = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200];
    const pxPerSec = L.pps;
    let step = steps.find((s) => s * pxPerSec >= 70) || 3600;
    const out = [];
    let last = -Infinity;
    const endT = Math.max(tNow, this.scene.end || tNow);
    const t0 = Math.max(0, Math.floor((this.timeAtX(x0) - start) / step) * step);
    for (let t = t0; start + t <= endT + step && out.length < 400; t += step) {
      const x = L.X(start + t);
      if (!isFinite(x) || x > x1) break;
      if (x - last < 70) continue;
      last = x;
      const span = el('span', { class: 'gTick', 'aria-hidden': 'true', text: this.model.timeMode === 'clock' ? wallTime(start + t) : clock(t) });
      span.style.left = f1(x) + 'px';
      out.push(span);
    }
    this.rulerEl.replaceChildren(...out);
  }

  drawDividers(x0, x1, height) {
    const L = this.L;
    for (const d of this.scene.dividers) {
      const x = L.X(d.t);
      if (x < x0 || x > x1) continue;
      const line = el('button', { type: 'button', class: 'gDivider', 'data-nid': d.id, 'aria-label': d.title, title: d.title });
      line.style.left = f1(x) + 'px';
      line.style.height = Math.ceil(height) + 'px';
      line.appendChild(el('span', { class: 'gDividerText', text: d.title }));
      if (this.sel === d.id) line.classList.add('sel');
      this.layer.appendChild(line);
    }
  }

  drawNodes(x0, x1, extra) {
    const scene = this.scene, L = this.L, model = this.model;
    const show = this.show();
    const frag = document.createDocumentFragment();
    this.els = new Map();
    const focusId = this.focusId || this.selectedSceneId() || '';
    let tabbed = false;
    const ordered = scene.nodes;
    for (const n of ordered) {
      const p = L.pos.get(n.id);
      if (!p || p.x < x0 - 40 || p.x > x1 + 200) continue;
      const lane = scene.laneById.get(n.lane);
      const button = this.nodeEl(n, p, lane);
      if (n.id === focusId) { button.tabIndex = 0; tabbed = true; }
      frag.appendChild(button);
      const entry = { node: button, label: null };
      const box = L.labs.get(n.id);
      if (box && show.labels) {
        const words = n.words || n.label;
        const full = n.row ? model.title(n.row) : n.label;
        const label = el('button', { type: 'button', class: 'gLabel', 'data-nid': n.id, tabindex: '-1', text: words,
          title: words !== full || box.lines >= 3 ? full : '' });  // the whole title when the name is short or cut
        label.style.left = f1(box.x0) + 'px';
        label.style.top = f1(box.y0) + 'px';
        label.style.width = box.w + 'px';
        label.style.height = box.h + 'px';
        if (box.lines > 1) label.classList.add(box.lines > 2 ? 'three' : 'two');
        if (this.sel && this.rowOf(n) === this.sel) label.classList.add('sel');
        frag.appendChild(label);
        entry.label = label;
      }
      this.els.set(n.id, entry);
    }
    if (!tabbed) {
      // One stop for the keyboard: the newest key step in view.
      let best = null;
      for (const [id, entry] of this.els) { const n = scene.byId.get(id); if (n.key && (!best || L.pos.get(id).x > L.pos.get(best).x)) best = id; }
      if (best) this.els.get(best).node.tabIndex = 0;
    }
    for (const item of extra) frag.appendChild(item);
    // A redraw replaces the buttons: the step that had the keyboard's focus keeps it.
    const active = document.activeElement;
    const kept = active && active.classList && active.classList.contains('gNode') && this.layer.contains(active) ? active.dataset.nid : '';
    this.layer.replaceChildren(frag);
    const focusTo = this.focusId || kept;
    if (focusTo && this.els.has(focusTo)) {
      this.els.get(focusTo).node.focus({ preventScroll: true });
      this.focusId = '';
    }
  }

  selectedSceneId() { return this.sel ? this.nodeForRow(this.sel) : ''; }

  nodeEl(n, p, lane) {
    const scene = this.scene, model = this.model;
    const row = n.row || {};
    const selected = this.sel && (this.rowOf(n) === this.sel || this.selectedSceneId() === n.id);
    const title = row.t ? (n.key ? n.label : model.title(row)) : '';
    const aria = this.ariaFor(n, title);
    const button = el('button', { type: 'button', class: 'gNode ' + (n.shape || 'dot') + (n.key ? ' key' : '') + (selected ? ' sel' : ''),
      'data-nid': n.id, tabindex: '-1', 'aria-label': aria });
    const size = n.shape === 'end' ? 42 : (n.key || n.shape === 'skip' || n.shape === 'task' ? 34 : (n.tick ? 16 : 18));
    button.style.left = f1(p.x - size / 2) + 'px';
    button.style.top = f1(p.y - (n.tick ? 14 : size / 2)) + 'px';
    button.style.width = size + 'px';
    button.style.height = (n.tick ? 28 : size) + 'px';
    const shape = el('span', { class: 'gShape' });
    const col = n.key || n.shape === 'skip' ? nodeColor(scene, n) : (lane ? lane.color : C.muted);
    if (n.tick) {
      const esc = n.tick === 'esc', wc = n.tick === 'wcheck';
      shape.style.background = esc ? C.runtime : (wc ? hexA(C.runtime, 0.5) : C.triage);
      button.classList.add('tick', n.tick);
    } else if (n.shape === 'dot' || n.shape === 'free') {
      const c = n.shape === 'free' || n.result ? (failedRow(row) ? C.fail : (row.st === 'ok' ? C.ok : col)) : (n.muted ? '#5A636E' : col);
      shape.style.background = c;
      if (n.muted) button.classList.add('muted');
    } else if (n.shape === 'wake') {
      shape.style.borderColor = col;
    } else {
      shape.style.borderColor = col;
      shape.style.background = 'linear-gradient(' + hexA(col, 0.18) + ', ' + hexA(col, 0.18) + '), ' + BG;
      if (n.shape === 'end') shape.style.boxShadow = '0 0 0 5px ' + hexA(col, 0.16);
      const ic = icon(nodeIcon(n), n.shape === 'end' ? 16 : 13);
      ic.classList.add('gIcon');
      ic.style.color = n.shape === 'skip' ? C.warn : col;
      button.append(shape, ic);
      if (model.isFresh(this.rowOf(n))) button.classList.add('fresh');
      this.decorate(button, n, col);
      return button;
    }
    button.appendChild(shape);
    if (model.isFresh(this.rowOf(n))) button.classList.add('fresh');
    return button;
  }

  // NNFC: the glow and its ring while it runs, a check badge after; a batch pulses while its commands run.
  // The ring and the badge stay within 17 px of the line, where no step's name goes.
  decorate(button, n, col) {
    const row = n.row || {};
    if (row.k === 'nnfc' && !row.muted) {

      if (row.st === 'run' && row.t1 == null && !this.scene.ended) {
        button.classList.add('compressing');
        button.prepend(el('span', { class: 'gGlow', 'aria-hidden': 'true' }));
        // Neither engine reports progress: an arc that spins, and the seconds it has run next to it.
        const seconds = el('span', { class: 'gRingText', 'aria-hidden': 'true', 'data-started': String(row.t0) });
        seconds.textContent = ringSeconds(this.handlers.nowSeconds(), row.t0);
        button.append(el('span', { class: 'gRing', 'aria-hidden': 'true' }), seconds);
      } else if (row.t1 != null || row.st === 'ok') {
        button.appendChild(el('span', { class: 'gBadge', 'aria-hidden': 'true' }, icon('ok', 9)));
      }
    }
    if ((row.k === 'batch' && row.st === 'run') || (n.key && row.st === 'run' && row.k !== 'nnfc')) {
      if (!this.scene.ended) {
        const pulse = el('span', { class: 'gPulse', 'aria-hidden': 'true' });
        pulse.style.borderColor = col;
        button.appendChild(pulse);
      }
    }
    if (n.tick === 'esc' && this.model.isFresh(row.id)) button.classList.add('fresh');
  }

  ariaFor(n, title) {
    const model = this.model;
    const row = n.row || {};
    const lane = this.scene.laneById.get(n.lane);
    const who = lane ? lane.name : '';
    const when = row.t0 != null ? timeText(model, n.t) : '';
    if (n.shape === 'wake') return (who ? who + ' wakes: ' : '') + model.title(row) + (when ? ', ' + when : '');
    if (n.tick === 'wcheck') return (row.t || 'Wake check') + (when ? ', ' + when : '');
    return [title || model.title(row), who, when].filter(Boolean).join(', ');
  }

  // Hover keeps the hovered node, its edges and their other ends bright; the rest dims.
  applyDim() {
    const rel = this.hover ? (this.rel.get(this.hover) || new Set([this.hover])) : null;
    for (const [id, entry] of this.els) {
      const dim = rel && !rel.has(id);
      entry.node.classList.toggle('dim', !!dim);
      if (entry.label) entry.label.classList.toggle('dim', !!dim);
    }
    for (const g of this.edgeEls || []) {
      const lit = !rel || (rel.has(g.dataset.from) && rel.has(g.dataset.to));
      g.classList.toggle('dim', !lit);
    }
    for (const g of this.strandEls || []) {
      const lit = !rel || rel.has(g.dataset.strand) || rel.has(g.dataset.row);
      g.classList.toggle('dim', !lit);
    }
    for (const item of this.layer.querySelectorAll('.gChip, .gTiny')) {
      const lit = !rel || rel.has(item.dataset.strand) || rel.has(item.dataset.row);
      item.classList.toggle('dim', !lit);
    }
    this.canvas.classList.toggle('hovering', !!rel);
  }

  renderTip() {
    const tip = this.tip;
    const n = this.hover && this.scene ? this.scene.byId.get(this.hover) : null;
    const L = this.L;
    if (!n || !L || (L.labs.get(n.id) && this.show().labels)) { tip.hidden = true; return; }
    const p = L.pos.get(n.id);
    if (!p) { tip.hidden = true; return; }
    const model = this.model;
    const row = n.row || {};
    const lane = this.scene.laneById.get(n.lane);
    const pill = (row.p || [])[0];
    tip.replaceChildren(el('div', { class: 'gTipTitle', text: n.key ? n.label : (row.k === 'wcheck' ? row.t : model.title(row)) }),
      el('div', { class: 'gTipMeta', text: [lane ? lane.tag : '', row.t0 != null ? timeText(model, n.t) : '', pill ? pill[0] : ''].filter(Boolean).join(' · ') }));
    tip.style.left = f1(p.x) + 'px';
    tip.style.top = f1(p.y) + 'px';
    tip.hidden = false;
  }

  // ---- the lane heads ------------------------------------------------------------------------
  renderHeads() {
    const scene = this.scene, L = this.L, model = this.model;
    const phone = this.headWidth() === HEAD_W_PHONE;
    const out = [];
    this.headEls = new Map();
    for (const lane of scene.lanes) {
      const y = L.laneY[lane.id];
      const head = el(lane.agent ? 'button' : 'div', { class: 'gHead' + (lane.off ? ' off' : '') + (lane.collapsed ? ' collapsed' : ''),
        'data-lane': lane.id, type: lane.agent ? 'button' : null,
        title: lane.collapsed ? lane.name + ': show its steps' : (lane.agent ? lane.name + ': about this agent' : lane.name + ' is off in this run') });
      head.style.top = f1(y - (lane.collapsed || lane.off ? 8 : (lane.gauge ? 29 : 25))) + 'px';
      const dot = el('span', { class: 'gHeadDot' });
      dot.style.background = lane.off ? '#3A424C' : lane.color;
      const nameLine = el('span', { class: 'gHeadName' }, dot);
      if (!phone) nameLine.appendChild(el('span', { class: 'gHeadText', text: lane.name }));
      if (lane.sub || phone) nameLine.appendChild(el('span', { class: 'gHeadTag', text: lane.tag }));
      head.appendChild(nameLine);
      if (!phone && !lane.collapsed && !lane.off) {
        head.appendChild(el('span', { class: 'gHeadModel', text: lane.model }));
        const state = el('span', { class: 'gHeadState' });
        head.appendChild(state);
        this.headEls.set(lane.id, state);
      } else if (lane.off && !phone) {
        nameLine.appendChild(el('span', { class: 'gHeadOff', text: 'off in this run' }));  // one line: off lanes are thin
      }
      out.push(head);
    }
    this.heads.replaceChildren(...out);
    this.heads.style.width = this.headWidth() + 'px';
    this.liveStamp = null;  // the new heads need their state lines
  }

  headState(lane, tNow) {
    const model = this.model;
    const agent = lane.agent;
    const segs = this.scene.segs.get(lane.id) || [];
    const ended = this.scene.ended;
    if (lane.role === 'triage') {
      const checks = this.scene.nodes.filter((n) => n.lane === lane.id && n.tick);
      const wakes = checks.filter((n) => n.tick === 'esc').length;
      return { text: checks.length + (checks.length === 1 ? ' check' : ' checks') + ' · ' + wakes + (wakes === 1 ? ' wake' : ' wakes') };
    }
    if (ended || (model.run.alive === false)) return { text: (agent && agent.doing) || 'done' };
    if (segs.length && tNow < segs[0][0]) return { text: 'not started' };
    const seg = segmentAt(segs, tNow);
    if (!seg) return { text: lane.sub ? ((agent && agent.closed) ? 'closed, result delivered' : 'idle') : ((agent && agent.doing) || 'idle') };
    if (seg[2] === 'work') return { text: 'working', live: true, color: lane.color };
    if (seg[2] === 'nnfc') return { text: 'compressing its context', live: true, color: C.nnfc };
    if (seg[2] === 'watch') return { text: 'watching the coder' };
    if (seg[3]) return { text: seg[3] };
    return { text: { wait: 'waiting', sleep: 'sleeping', idle: 'between turns', standby: 'ready' }[seg[2]] || '' };
  }

  // ---- live parts: the now line, open tracks, running strands, rings, what comes next ------------
  live() {
    const scene = this.scene, L = this.L;
    if (!scene || !L || !this.window) return;
    const model = this.model;
    const now = this.handlers.nowSeconds();
    const tNow = scene.ended ? scene.end : now;
    const xNow = L.X(tNow);
    const moving = this.handlers.moving();
    if (this.follow && moving && !this.drag) this.followNow(false);
    // Now line and the shade over what has not happened yet (a run that ended has its end vertex instead).
    const stamp = this.window && [this.window.x0, this.version, this.sel, this.hover, moving].join('|');
    if (!moving && this.liveStamp === stamp) return;
    this.liveStamp = moving ? null : stamp;
    this.nowEl.style.left = f1(xNow) + 'px';
    this.nowChip.style.left = f1(xNow) + 'px';
    this.nowChip.textContent = model.timeMode === 'clock' ? wallTime(tNow) : clock(tNow - scene.start);
    this.future.style.left = f1(xNow) + 'px';
    this.nowEl.hidden = this.nowChip.hidden = this.future.hidden = !!scene.ended;
    // Open tracks to now, their glowing heads.
    const g = this.liveSvg || (this.liveSvg = svg('g', { class: 'gLive' }));
    if (g.parentNode !== this.svg) this.svg.appendChild(g);
    g.replaceChildren();
    const cursors = [];
    for (const lane of scene.lanes) {
      if (lane.off) continue;
      const segs = scene.segs.get(lane.id) || [];
      const seg = segs.length ? segs[segs.length - 1] : null;
      if (!seg || seg[1] != null || seg[0] > tNow) continue;
      const xa = L.X(seg[0]);
      if (xNow - xa < 0.5) continue;
      const y = L.laneY[lane.id];
      g.appendChild(this.segment(seg[2], lane, xa, xNow, y, moving && (seg[2] === 'work' || seg[2] === 'nnfc')));
      if (moving && (seg[2] === 'work' || seg[2] === 'nnfc')) cursors.push([lane, y, seg[2] === 'nnfc' ? C.nnfc : lane.color]);
    }
    // Running strands: solid to now, with a moving head; a command still waiting for its slot: dotted to now.
    for (const k of scene.strands) {
      if (k.t1 != null || tNow < k.s) continue;
      const level = L.levels.get(k.id) || 0;
      const from = k.batch ? L.pos.get(k.batch) : null;
      const geo = strandGeometry(k, L, level, from, null, false);
      const lane = scene.laneById.get(k.lane);
      const col = lane ? lane.color : C.coder;
      if (k.t0 == null) {
        const xw = Math.max(geo.xs0 + 12, xNow);  // visible at once, then growing with now
        if (xw > geo.xs0 + 0.5) {
          g.appendChild(svg('path', { d: 'M' + f1(geo.xs0) + ' ' + geo.yk + ' L' + f1(xw) + ' ' + geo.yk, stroke: hexA(col, 0.6),
            'stroke-width': 1.6, 'stroke-dasharray': '1.5 4', fill: 'none', class: 'queued', 'data-strand': k.id }));
        }
        continue;
      }
      const xb = Math.max(geo.xRun, xNow);
      if (k.q != null && tNow < k.t0) continue;
      if (xb > geo.xRun + 0.5) g.appendChild(svg('path', { d: 'M' + f1(geo.xRun) + ' ' + geo.yk + ' L' + f1(xb) + ' ' + geo.yk, stroke: col, 'stroke-width': 2 }));
      if (moving) cursors.push([lane, geo.yk, col, xb, 7]);
    }
    const layerCursors = this.cursorEls || (this.cursorEls = el('div', { class: 'gCursors', 'aria-hidden': 'true' }));
    if (layerCursors.parentNode !== this.canvas) this.canvas.appendChild(layerCursors);
    layerCursors.replaceChildren(...cursors.map(([lane, y, col, x, size]) => {
      const s = size || 10;
      const c = el('span', { class: 'gCursor' }, el('span', { class: 'gCursorPulse' }));
      c.style.left = f1((x != null ? x : xNow) - s / 2) + 'px';
      c.style.top = f1(y - s / 2) + 'px';
      c.style.width = c.style.height = s + 'px';
      c.style.background = col;
      c.style.boxShadow = '0 0 12px 3px ' + hexA(col, 0.6);
      c.firstChild.style.borderColor = col;
      return c;
    }));
    // NNFC rings: the seconds it has run (no engine reports progress).
    for (const seconds of this.layer.querySelectorAll('.gRingText')) {
      const text = ringSeconds(tNow, parseFloat(seconds.dataset.started));
      if (seconds.textContent !== text) seconds.textContent = text;
    }
    this.renderGhosts(xNow, tNow);
    this.updateHeads(tNow);
  }

  renderGhosts(xNow, tNow) {
    const scene = this.scene, L = this.L;
    const box = this.ghostEls || (this.ghostEls = el('div', { class: 'gGhosts', 'aria-hidden': 'true' }));
    if (box.parentNode !== this.canvas) this.canvas.appendChild(box);
    // What comes next, until the run ends: live, and in a replay at any moment (paused or playing) as it looked live.
    if (!this.show().ghosts || scene.ended) { box.replaceChildren(); return; }
    const out = [];
    let k = 0;
    for (const ghost of scene.ghosts) {
      const lane = scene.laneById.get(ghost.lane);
      if (!lane) continue;
      const y = L.laneY[lane.id];
      let x = xNow + 70 + k * 130;
      if (ghost.end) {
        for (const [id, box2] of L.labs) { const n = scene.byId.get(id); if (n && n.lane === ghost.lane) x = Math.max(x, box2.x1 + 30); }
      }
      k += 1;
      const line = el('span', { class: 'gGhostLine' });
      line.style.left = f1(xNow) + 'px';
      line.style.top = f1(y - 0.5) + 'px';
      line.style.width = f1(Math.max(0, x - xNow - 10)) + 'px';
      line.style.borderTopColor = hexA(lane.color, 0.3);
      const ring = el('span', { class: 'gGhostRing' });
      ring.style.borderColor = hexA(lane.color, 0.65);
      const label = el('span', { class: 'gGhostText', text: ghost.label });
      label.style.color = hexA(lane.color, 0.7);
      const item = el('span', { class: 'gGhost' }, ring, label);
      item.style.left = f1(x - 9) + 'px';
      item.style.top = f1(y - 9) + 'px';
      out.push(line, item);
    }
    box.replaceChildren(...out);
  }

  updateHeads(tNow) {
    if (!this.headEls) return;
    for (const lane of this.scene.lanes) {
      const state = this.headEls.get(lane.id);
      if (!state) continue;
      const view = this.headState(lane, tNow);
      const key = view.text + '|' + (view.live ? 1 : 0);
      if (state.dataset.key === key) { this.gauge(lane, state.parentNode, tNow); continue; }
      state.dataset.key = key;
      state.replaceChildren();
      if (view.live) {
        const dot = el('span', { class: 'gHeadLive' });
        dot.style.background = view.color;
        state.appendChild(dot);
      }
      const text = el('span', { class: 'gHeadStateText', text: view.text, title: view.text });
      if (view.color) text.style.color = view.color;
      state.appendChild(text);
      this.gauge(lane, state.parentNode, tNow);
    }
  }

  // "18.2k / 40k": the context gauge, blue while it is being compressed.
  gauge(lane, head, tNow) {
    const pts = this.scene.ctx.get(lane.id);
    let gauge = head.querySelector('.gGauge');
    if (!pts || !pts.length || tNow < pts[0][0]) { if (gauge) gauge.remove(); return; }
    let value = pts[0][1];
    for (const [t, v] of pts) { if (t > tNow) break; value = v; }
    const limit = lane.agent && lane.agent.ctxLimit;
    const seg = segmentAt(this.scene.segs.get(lane.id), tNow);
    const compressing = seg && seg[2] === 'nnfc' && !this.scene.ended;
    if (!gauge) {
      gauge = el('span', { class: 'gGauge' }, el('span', { class: 'gGaugeText' }), el('span', { class: 'gGaugeBar' }, el('span', { class: 'gGaugeFill' })));
      head.appendChild(gauge);
    }
    gauge.firstChild.textContent = kTok(value) + (limit ? ' / ' + kTok(limit) : '');
    gauge.classList.toggle('compressing', !!compressing);
    const fill = gauge.querySelector('.gGaugeFill');
    fill.style.width = (limit ? Math.min(100, value / limit * 100) : 0).toFixed(1) + '%';
    fill.style.background = compressing ? C.nnfc : (limit && value > limit * 0.85 ? C.warn : hexA(lane.color, 0.8));
    gauge.title = num(value) + ' tokens in context' + (limit ? '; No Need For Context compresses at ' + num(limit) : '');
  }

  renderControls() {
    const c = this.ctl;
    c.zoomFit.textContent = this.zoom === 'fit' ? 'fit' : Math.round(this.zoomValue() * 100) + '%';
    c.zoomFit.setAttribute('aria-pressed', this.zoom === 'fit' ? 'true' : 'false');
    c.zoomFit.title = this.zoom === 'fit' ? 'Back to 100%' : 'Fit the whole run';
    c.zoomOut.disabled = this.zoom !== 'fit' && this.zoomValue() <= ZOOMS[0] + 1e-6;
    c.zoomIn.disabled = this.zoom !== 'fit' && this.zoomValue() >= ZOOMS[ZOOMS.length - 1] - 1e-6;
    c.follow.setAttribute('aria-pressed', this.follow ? 'true' : 'false');
    c.follow.classList.toggle('on', this.follow);
  }

  // ---- for tests and screenshots ------------------------------------------------------------
  // Boxes of what a layout at ``zoom`` draws: labels, nodes and strands, in canvas pixels.
  geometry(zoom, opts = {}) {
    const L = opts.labels === false
      ? layout(this.sceneForLayout(), { zoom: zoom == null ? this.zoomValue() : zoom, labels: false, measure: this.measure, room: this.room() })
      : (zoom == null ? this.L : this.layoutAt(zoom));
    const scene = this.scene;
    const nodes = [], labels = [], strands = [];
    for (const n of scene.nodes) {
      const p = L.pos.get(n.id);
      if (!p) continue;
      // The end vertex as its ring (its faint glow may lie under a name's background).
      nodes.push({ id: n.id, lane: n.lane, t: n.t, x: p.x, y: p.y, r: n.shape === 'end' ? 16 : n.r, key: !!n.key, free: !!n.free,
        tick: n.tick || null, tier: n.tier || null });
    }
    for (const [id, box] of L.labs) labels.push({ id, x0: box.x0, x1: box.x1, y0: box.y0, y1: box.y1, side: box.side });
    for (const k of scene.strands) {
      const level = L.levels.get(k.id) || 0;
      const from = k.batch ? L.pos.get(k.batch) : null;
      const geo = strandGeometry(k, L, level, from, k.to ? L.pos.get(k.to) : null, !!k.taper);
      strands.push({ id: k.id, lane: k.lane, y: geo.yk, x0: geo.xs0, x1: geo.xe != null ? geo.xe : L.X(this.handlers.nowSeconds()),
        rise: [geo.xf, geo.yk, geo.yL - 12], boxes: strandBoxes(k, geo, L.withLabels && this.show().labels) });
    }
    return { zoom: L.zoom, withLabels: L.withLabels, T: Array.from(L.T), xs: Array.from(L.xs), nodes, labels, strands,
      laneY: L.laneY, lanesFit: L.lanesFit, lanes: scene.lanes.map((lane) => ({ id: lane.id, name: lane.name, off: !!lane.off, collapsed: !!lane.collapsed })) };
  }
}

