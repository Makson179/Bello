// The run graph: one row per agent that has acted, named in a column on the left; its steps evenly spaced
// left to right, connected only where something passes from one agent to another (layout.js says where).
// Captions: "story" writes the story steps' words and times on the graph, "hover" writes none (a step is
// read on hover and opened with a click). Built with DOM calls only: no innerHTML, no inline style
// attributes (styles go through the CSSOM, which the page's CSP allows).

import { el } from './fmt.js';
import { icon } from './icons.js';
import { clockText, f1, isMilestone, layoutGraph, rowsOf } from './layout.js';
import { D, displayName, subagentOf } from './palette.js';
import { storyOf } from './story.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const HEAD_W = 172;        // the names' column: at least this wide, wider as its names and tags need
const HEAD_W_MAX = 236;
const HEAD_W_PHONE = 86;
const NAME_WRAP = 96;      // a subagent's name wider than this wraps onto a second line beside its tag
const INDENT = 10;         // each level of subagent is indented this much under the agent that started it
const SANS = 'Inter, system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif';
const LIVE_MS = 1000;
const SHORT = { completion: 'Review', checker: 'Checker', runtime: 'Runtime', triage: 'Triage', revision: 'Revision', coder: 'Coder', adversary: 'Adversary' };

function S(tag, attrs) {
  const node = document.createElementNS(SVG_NS, tag);
  if (attrs) for (const key of Object.keys(attrs)) if (attrs[key] != null) node.setAttribute(key, attrs[key]);
  return node;
}
function T(x, y, text, attrs) {
  const node = S('text', Object.assign({ x: f1(x), y: f1(y) }, attrs || {}));
  node.textContent = text;
  return node;
}
function placedIcon(name, size, color, x, y) {
  const svg = icon(name, size);
  svg.setAttribute('x', f1(x));
  svg.setAttribute('y', f1(y));
  svg.setAttribute('stroke', color);
  return svg;
}

// One muted line under each name: what the agent does now, or what it did.
export function statusOf(agent, story) {
  const own = story.steps.filter((s) => s.agent === agent.id && !s.hidden);
  const last = (pred) => { for (let i = own.length - 1; i >= 0; i--) if (pred(own[i])) return own[i]; return null; };
  if (!story.ended && !story.stopped) {
    const t = agent.nowType;
    if (t === 'nnfc') return 'compressing its context';
    if (t === 'work') return agent.role === 'adversary' ? 'attacking a copy' : agent.kind === 'reviewer' ? 'checking' : 'working';
    if (t === 'wait') {
      const note = (agent.nowSeg && agent.nowSeg.note) || '';
      if (/review|advers|checker|finding|observation/i.test(note)) return 'waiting for the reviews';
      if (/command/i.test(note)) return 'waiting for its commands';
      if (/subagent/i.test(note)) return note.length <= 28 ? note : 'waiting for its subagents';
      return 'waiting';
    }
  }
  const verdict = last((s) => s.kind === 'verdict' && !s.live);
  if (agent.role === 'completion') return verdict ? (verdict.verdict === 'accepted' ? 'accepted the work' : verdict.verdict === 'sent back' ? 'sent the work back' : 'done') : 'done';
  if (agent.role === 'adversary') {
    if (!verdict) return 'done';
    if (/^no findings/.test(verdict.verdict)) return 'found no defects';
    if (/possible/.test(verdict.verdict)) return 'possible findings';
    return /claimed/.test(verdict.verdict) ? 'claimed ' + verdict.verdict.replace(/ claimed$/, '') : 'wrote its report';
  }
  if (agent.role === 'checker') {
    if (!verdict) return 'done';
    if (/^no findings kept/.test(verdict.verdict)) return 'kept no findings';
    return /^(\d+) kept/.test(verdict.verdict) ? 'confirmed ' + verdict.verdict.replace(/ kept.*$/, '') + ' findings' : 'passed nothing on';
  }
  const times = (n) => (n === 1 ? 'once' : n === 2 ? 'twice' : n + ' times');
  if (agent.role === 'runtime') { const n = own.filter((s) => s.kind === 'intervene').length; return n ? 'stepped in ' + times(n) : 'watched; no action'; }
  if (agent.role === 'triage') { const n = own.filter((s) => s.kind === 'escalate').length; return n ? 'woke the runtime ' + times(n) : 'checked; no wake'; }
  if (agent.role === 'subagent') return agent.state === 'closed' || /delivered/i.test(agent.doing || '') ? 'delivered its result' : 'done';
  const doing = agent.doing || '';
  if (/^done/i.test(doing)) {
    const m = /(\d+) of (\d+) tests? pass/.exec(doing);
    return m ? (m[1] === m[2] ? `done · all ${m[2]} tests pass` : `done · ${m[1]} of ${m[2]} tests pass`) : 'done';
  }
  return 'done';
}

export class GraphView {
  constructor(model, parts, handlers) {
    this.model = model;
    Object.assign(this, parts);  // scroll, row, heads, canvas, svg, tip, ctl: {follow, fit}, caps
    this.handlers = handlers;
    this.follow = true;
    this.fit = false;
    this.sel = '';
    this.hover = '';
    this.focusId = '';
    this.matches = '';
    this.story = null;
    this.geo = null;
    this.key = '';
    this.own = { left: 0, top: 0 };  // where the page itself last put the scroll (not a person)
    this.frame = 0;
    this.measureCtx = document.createElement('canvas').getContext('2d');
    this.measureCache = new Map();
    this.measure = (text, font) => {
      const key = font + '|' + text;
      let w = this.measureCache.get(key);
      if (w == null) {
        this.measureCtx.font = font;
        w = this.measureCtx.measureText(String(text)).width;
        if (this.measureCache.size > 20000) this.measureCache.clear();
        this.measureCache.set(key, w);
      }
      return w;
    };
    this.wire();
    this.timer = setInterval(() => { if (this.handlers.moving()) this.schedule(true); }, LIVE_MS);
  }

  phone() { return window.matchMedia('(max-width: 640px)').matches; }
  headWidth() { return this.phone() ? HEAD_W_PHONE : (this.headW || HEAD_W); }

  // The names' column is as wide as its widest line: a name (a long subagent name wraps) with its
  // "Subagent 1" tag, or a status line, within limits.
  headFor(story, nameSize) {
    let need = HEAD_W;
    for (const { agent, depth } of rowsOf(story)) {
      const sub = agent.role === 'subagent' && agent.startName && agent.startName !== agent.name;
      const left = 14 + Math.min(4, depth) * INDENT + 14, right = 8;
      const name = this.measure(agent.name, `600 ${nameSize}px ${SANS}`);
      const line = sub ? Math.min(NAME_WRAP, name) + 6 + this.measure(agent.startName || '', '500 9.5px ' + SANS) + 12 : name;
      const state = Math.min(150, this.measure(statusOf(agent, story), '400 11px ' + SANS));
      need = Math.max(need, left + Math.max(line, state) + right);
    }
    return Math.min(HEAD_W_MAX, Math.ceil(need));
  }
  captions() { return this.fit ? 'hover' : this.handlers.settings().captions; }

  // ---- input ------------------------------------------------------------------------------------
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
    box.addEventListener('scroll', () => { if (!this.drag && !this.ownScroll()) this.setFollow(false); }, { passive: true });
    box.addEventListener('keydown', (event) => this.onKey(event));
    this.canvas.addEventListener('mouseover', (event) => {
      // the card is for the marks themselves; a caption opens its step with a click, like its node
      const target = event.target.closest ? event.target.closest('[data-step]:not(.dCap)') : null;
      this.setHover(target ? target.dataset.step : '');
    });
    this.canvas.addEventListener('mouseleave', () => this.setHover(''));
    this.canvas.addEventListener('click', (event) => {
      if (this.dragged) { this.dragged = false; return; }
      const target = event.target.closest ? event.target.closest('[data-step]') : null;
      if (target) this.open(target.dataset.step);
    });
    this.heads.addEventListener('click', (event) => {
      const head = event.target.closest ? event.target.closest('.gHead') : null;
      if (head && head.dataset.agent) this.handlers.onAgent(head.dataset.agent);
    });
    // A new size: the browser may clamp the scroll (not a pan), and Follow puts now (or the end) back in view.
    if (typeof ResizeObserver === 'function') new ResizeObserver(() => { this.resized = true; this.schedule(true); }).observe(box);
    this.ctl.follow.addEventListener('click', () => this.setFollow(!this.follow, { scroll: true }));
    this.ctl.fit.addEventListener('click', () => this.setFit(!this.fit));
    if (this.caps) {
      this.caps.addEventListener('click', (event) => {
        const button = event.target.closest ? event.target.closest('[data-captions]') : null;
        if (button) this.handlers.setCaptions(button.dataset.captions);
      });
    }
  }

  open(stepId) {
    const step = this.story && this.story.stepById.get(stepId);
    if (!step) return;
    this.focusId = stepId;
    this.handlers.onSelect(step, { from: 'graph' });
  }

  onKey(event) {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === '0') { this.setFit(!this.fit); event.preventDefault(); return; }
    if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Enter', ' '].includes(event.key)) return;
    const target = event.target.closest ? event.target.closest('[data-step]') : null;
    if (!target || !this.geo) return;
    const nodes = this.geo.nodes;
    const current = nodes.find((n) => n.id === target.dataset.step);
    if (!current) return;
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); this.open(current.id); return; }
    let best = null, score = Infinity;
    for (const n of nodes) {
      if (n.id === current.id) continue;
      let s = Infinity;
      if (event.key === 'ArrowRight' && n.x > current.x + 0.5) s = (n.x - current.x) + Math.abs(n.row - current.row) * 400;
      if (event.key === 'ArrowLeft' && n.x < current.x - 0.5) s = (current.x - n.x) + Math.abs(n.row - current.row) * 400;
      if (event.key === 'ArrowDown' && n.row > current.row) s = (n.row - current.row) * 1000 + Math.abs(n.x - current.x);
      if (event.key === 'ArrowUp' && n.row < current.row) s = (current.row - n.row) * 1000 + Math.abs(n.x - current.x);
      if (s < score) { score = s; best = n; }
    }
    if (!best) return;
    event.preventDefault();
    this.focusId = best.id;
    this.reveal(best.id);
    this.render(true);
  }

  // ---- state ------------------------------------------------------------------------------------
  setHover(id) {
    if (id === this.hover) return;
    this.hover = id;
    this.renderTip();
  }

  setFollow(on, { scroll = false } = {}) {
    if (this.follow !== on) {
      this.follow = on;
      this.ctl.follow.setAttribute('aria-pressed', on ? 'true' : 'false');
      this.ctl.follow.classList.toggle('on', on);
    }
    if (on && scroll) this.followNow(true);
  }

  setFit(on) {
    if (this.fit === on) return;
    this.fit = on;
    this.ctl.fit.setAttribute('aria-pressed', on ? 'true' : 'false');
    this.ctl.fit.classList.toggle('on', on);
    this.ctl.fit.title = on ? 'Back to the normal size (0)' : 'The whole run in the width (0)';
    this.key = '';
    this.render(true);
    if (on) this.setScroll(0);
    else if (this.follow) this.followNow(true);
  }

  setScroll(left) {
    const box = this.scroll;
    box.scrollLeft = Math.max(0, left);
    this.own.left = box.scrollLeft;  // as the browser kept it (it clamps to the canvas)
  }

  // Whether the scroll is where the page itself put it, or where the browser moved it because the canvas
  // got narrower (or the box wider) than that place allows: either way not a person's scroll. Told by
  // position, not by time: a slow frame can deliver the page's own scroll event late.
  ownScroll() {
    const box = this.scroll;
    const maxLeft = Math.max(0, box.scrollWidth - box.clientWidth);
    const maxTop = Math.max(0, box.scrollHeight - box.clientHeight);
    const left = box.scrollLeft, top = box.scrollTop;
    const leftOwn = Math.abs(left - this.own.left) <= 1 || (left >= maxLeft - 1 && this.own.left >= maxLeft - 1);
    const topOwn = Math.abs(top - this.own.top) <= 1 || (top >= maxTop - 1 && this.own.top >= maxTop - 1);
    if (leftOwn && topOwn) { this.own.left = left; this.own.top = top; return true; }
    return false;
  }

  select(id) {
    this.sel = id || '';
    this.render(true);
  }

  // The terminal's search: the matching steps stay bright, the rest dims.
  setMatches(query) {
    if ((query || '') === this.matches) return;
    this.matches = query || '';
    this.render(true);
  }

  // The drawn step that stands for a row (or a mark's own id): the row's step, its batch, its compaction
  // series or activity mark, else the agent's latest drawn step before it.
  nodeForRow(rowId) {
    const story = this.story;
    if (!story || !rowId) return null;
    if (story.stepById.has(rowId) && !story.stepById.get(rowId).hidden) return rowId;
    const step = story.stepForRow(rowId);
    if (step) return step.id;
    const row = this.model.byId.get(rowId);
    if (!row) return null;
    // a reviewer's own read, command or message belongs to its check
    if (row.rv && row.rv !== '-' && story.stepById.has(row.rv) && !story.stepById.get(row.rv).hidden) return row.rv;
    const t = row.t0 != null ? row.t0 - story.start : null;
    const agent = row.rv && row.rv !== '-' ? (this.model.byId.get(row.rv) || {}).a : row.a;
    let best = null;
    for (const s of story.steps) {
      if (s.hidden || s.agent !== agent || (t != null && s.t > t + 0.05)) continue;
      if (!best || s.t >= best.t) best = s;
    }
    if (best) return best.id;
    const root = story.steps.find((s) => s.kind === 'task');
    return root ? root.id : null;
  }

  reveal(stepId) {
    const n = this.geo && this.geo.nodes.find((node) => node.id === stepId);
    if (!n) return;
    const box = this.scroll, headW = this.headWidth();
    const view = box.clientWidth - headW;
    if (n.x < box.scrollLeft + 40 || n.x > box.scrollLeft + view - 80) {
      this.setFollow(false);
      this.setScroll(n.x - view * 0.4);
    }
    if (n.y - 60 < box.scrollTop || n.y + 60 > box.scrollTop + box.clientHeight) {
      box.scrollTop = Math.max(0, n.y - box.clientHeight / 2);
      this.own.top = box.scrollTop;
    }
  }

  // ---- story and layout ---------------------------------------------------------------------------
  schedule(structural) {
    if (structural) this.key = '';
    if (this.frame) return;
    this.frame = requestAnimationFrame(() => { this.frame = 0; this.render(false); });
  }

  update(force) {
    const model = this.model;
    const box = this.scroll;
    const now = this.handlers.nowSeconds();
    const moving = this.handlers.moving();
    const key = [model.graphVersion, model.narr.v, model.showNarr, this.captions(), this.fit, box.clientWidth, box.clientHeight,
      this.phone(), model.timeMode, moving ? Math.floor(now) : 'still', model.run.status, model.run.ended, model.run.alive].join('|');
    if (!force && key === this.key && this.geo) return false;
    this.key = key;
    this.story = storyOf(model, now);
    const lay = () => layoutGraph(this.story, {
      width: box.clientWidth || 1200, height: box.clientHeight || 600, headWidth: this.headWidth(), phone: this.phone(),
      captions: this.captions(), fit: this.fit, measure: this.measure, timeLabel: this.handlers.timeLabel,
    });
    // the names grow with the graph: measured at the normal size first, again if the graph came out larger
    this.headW = this.phone() ? HEAD_W_PHONE : this.headFor(this.story, 12.5);
    this.geo = lay();
    if (!this.phone() && this.geo.nameSize > 12.5) {
      const wider = this.headFor(this.story, this.geo.nameSize);
      if (wider > this.headW) { this.headW = wider; this.geo = lay(); }
    }
    return true;
  }

  // ---- drawing --------------------------------------------------------------------------------------
  render(force) {
    const changed = this.update(false) || force;
    if (!this.geo) return;
    if (changed) this.draw();
    if (this.follow && !this.drag) this.followNow(this.resized);
    this.resized = false;
    this.renderControls();
  }

  // Follow: now (or the run's end) in view; a run that fits shows all of it.
  followNow(force) {
    const geo = this.geo;
    if (!geo) return;
    const box = this.scroll;
    if (this.fit) { if (box.scrollLeft) this.setScroll(0); return; }
    const total = this.headWidth() + geo.svgW;
    if (total <= box.clientWidth + 1) { if (box.scrollLeft || force) this.setScroll(0); return; }
    const end = geo.now ? geo.now.x + 14 + (geo.now.next ? this.measure(geo.now.next.text, '400 11px sans-serif') + 10 : 0) : geo.contentRight;
    const target = this.headWidth() + end + 24 - box.clientWidth;
    const reach = Math.min(Math.max(0, target), Math.max(0, box.scrollWidth - box.clientWidth));
    if (Math.abs(box.scrollLeft - reach) > 1) this.setScroll(reach);
  }

  draw() {
    const geo = this.geo, story = this.story;
    // a redraw replaces the steps: the focused one gets the focus back afterwards
    const hadFocus = !!document.activeElement && this.canvas.contains(document.activeElement);
    const phone = this.phone();
    const headW = this.headWidth();
    this.row.style.width = (headW + geo.svgW) + 'px';
    this.row.style.height = geo.totalH + 'px';
    this.canvas.style.width = geo.svgW + 'px';
    this.canvas.style.height = geo.totalH + 'px';
    this.heads.style.width = headW + 'px';
    this.heads.style.height = geo.totalH + 'px';
    this.drawHeads(geo, story, phone);
    const svg = this.svg;
    svg.setAttribute('width', geo.svgW);
    svg.setAttribute('height', geo.totalH);
    svg.setAttribute('viewBox', `0 0 ${geo.svgW} ${geo.totalH}`);
    const k = geo.k;
    const lines = S('g', { class: 'dLines' }), links = S('g', { class: 'dLinks' }), marks = S('g', { class: 'dMarks' });
    const nodes = S('g', { class: 'dNodes' }), words = S('g', { class: 'dWords' }), over = S('g', { class: 'dOver' });
    const LW = 2 * Math.min(k, 1.2);
    for (const seg of geo.lineSegs) {
      lines.appendChild(S('path', { d: `M${f1(seg.x1)} ${f1(seg.y)}H${f1(seg.x2)}`, stroke: seg.color, 'stroke-width': f1(seg.dashed ? LW * 0.75 : LW),
        'stroke-dasharray': seg.dashed ? `${f1(4 * k)} ${f1(3.5 * k)}` : null, 'stroke-opacity': seg.dashed ? '.55' : null,
        'stroke-linecap': seg.dashed ? null : 'round', fill: 'none' }));
    }
    for (const c of geo.connectors) {
      links.appendChild(S('path', { d: c.d, stroke: c.color, 'stroke-width': f1(LW * 0.8), fill: 'none', 'stroke-linejoin': 'round',
        'stroke-dasharray': c.dashed ? `${f1(3 * k)} ${f1(4 * k)}` : null, 'stroke-opacity': c.dashed ? null : '.9' }));
    }
    const q = this.matches ? this.matches.toLowerCase() : '';
    const matchesQuery = (s) => !q || [s.title, s.caption, s.belloTitle, s.agentName].concat((s.members || s.list || []).map((x) => x.title))
      .some((text) => text && String(text).toLowerCase().includes(q));
    this.els = new Map();
    let tabbable = this.focusId && geo.nodes.some((n) => n.id === this.focusId) ? this.focusId : '';
    if (!tabbable && geo.nodes.length) tabbable = (geo.nodes.find((n) => n.id === this.sel) || geo.nodes[geo.nodes.length - 1]).id;
    for (const n of geo.nodes) {
      const s = n.step;
      const g = S('g', { class: (s.kind === 'activity' || s.kind === 'compress' ? 'dMark' : 'dNode') + (q && !matchesQuery(s) ? ' dim' : ''),
        'data-step': n.id, tabindex: n.id === tabbable ? '0' : '-1', role: 'button', 'aria-label': this.ariaFor(s) });
      this.drawNode(g, n, s, k, LW);
      (s.kind === 'activity' || s.kind === 'compress' ? marks : nodes).appendChild(g);
      this.els.set(n.id, g);
      if (n.id === this.sel) over.appendChild(this.ring(n, s, k));
    }
    for (const c of geo.captions) {
      const node = geo.nodes.find((n) => n.id === c.id);
      const g = S('g', { class: 'dCap' + (q && node && !matchesQuery(node.step) ? ' dim' : ''), 'data-step': c.id, 'aria-hidden': 'true' });
      const LH = 14.5 * geo.k;
      let y = c.y0 + LH * 0.72;
      for (const line of c.lines) {
        g.appendChild(T(c.x0, y, line, { 'font-size': f1(geo.FS.cap), 'font-weight': String(c.weight), fill: c.color }));
        y += LH;
      }
      if (c.time || c.tag) {
        const TH = 12.5 * geo.k;
        const ty = c.lines.length ? y - LH + TH * 0.95 : c.y0 + TH * 0.8;
        let tx = c.x0;
        if (c.time) {
          g.appendChild(T(tx, ty, c.time, { 'font-size': f1(geo.FS.time), fill: D.dim }));
          tx += this.measure(c.time, `400 ${geo.FS.time.toFixed(2)}px Inter, system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif`) + 7;
        }
        if (c.tag) g.appendChild(T(tx, ty, c.tag, { 'font-size': f1(geo.FS.tag), fill: D.muted }));
      }
      words.appendChild(g);
    }
    // the quiet time ruler on top
    for (const mark of geo.ruler) {
      over.appendChild(T(mark.x, mark.y, mark.text, { class: 'dRuler', 'font-size': f1(10 * Math.min(k, 1.15)), 'text-anchor': 'middle', fill: '#59616C' }));
    }
    // now (live): one thin line, broken where it would cross words, the clock on top, and what comes next
    if (geo.now) {
      const nw = geo.now;
      let y = nw.ya, d = '';
      for (const [a, b] of nw.cuts) { if (a > y) d += `M${f1(nw.x)} ${f1(y)}V${f1(a)}`; y = Math.max(y, b); }
      if (y < nw.yb) d += `M${f1(nw.x)} ${f1(y)}V${f1(nw.yb)}`;
      over.appendChild(S('path', { class: 'dNow', d, stroke: D.worker, 'stroke-opacity': '.45', 'stroke-width': '1', fill: 'none' }));
      over.appendChild(T(nw.x, nw.ya - 5, nw.label, { class: 'dNowClock', 'font-size': f1(geo.FS.time), fill: D.worker, 'fill-opacity': '.85', 'text-anchor': 'middle' }));
      if (nw.next) over.appendChild(T(nw.next.x, nw.next.y + geo.FS.tag * 0.35, nw.next.text, { class: 'dNext', 'font-size': f1(geo.FS.tag), fill: D.dim }));
    }
    svg.replaceChildren(lines, links, marks, nodes, words, over);
    if (this.focusId && (hadFocus || this.wantFocus)) {
      const again = this.els.get(this.focusId);
      if (again) again.focus({ preventScroll: true });
      this.wantFocus = false;
    }
    this.renderTip();
  }

  drawNode(g, n, s, k, LW) {
    const { x, y, r } = n;
    const color = n.color;
    const hit = S('circle', { cx: f1(x), cy: f1(y), r: f1(Math.max(r + 5, 11)), fill: 'transparent' });
    if (s.kind === 'activity') {
      const dc = n.rowColor;
      g.appendChild(S('rect', { x: f1(x - 7.5 * k), y: f1(y - 5 * k), width: f1(15 * k), height: f1(10 * k), rx: f1(5 * k), fill: D.bg, stroke: dc,
        'stroke-opacity': '.55', 'stroke-width': '1' }));
      for (const i of [-1, 0, 1]) g.appendChild(S('circle', { cx: f1(x + i * 3.4 * k), cy: f1(y), r: f1(1.5 * k), fill: dc }));
      this.inlineText(g, n, x + 8 * k, k);
      g.appendChild(S('rect', { x: f1(x - 9 * k), y: f1(y - 9 * k), width: f1(n.inline.dx + n.inline.w + 12 * k), height: f1(18 * k), fill: 'transparent' }));
      return;
    }
    if (s.kind === 'compress') {
      const rc = r;
      g.appendChild(S('circle', { cx: f1(x), cy: f1(y), r: f1(rc), fill: D.bg }));
      g.appendChild(placedIcon('nnfc', 12 * k, D.muted, x - 6 * k, y - 6 * k));
      if (n.inline.text) this.inlineText(g, n, x + rc, k);
      g.appendChild(S('rect', { x: f1(x - rc - 2), y: f1(y - rc - 2), width: f1(n.inline.dx + n.inline.w + rc + 6), height: f1(2 * rc + 4), fill: 'transparent' }));
      return;
    }
    if (s.kind === 'test') g.appendChild(S('circle', { cx: f1(x), cy: f1(y), r: f1(r), fill: color }));
    else if (s.kind === 'end') {
      g.appendChild(S('circle', { cx: f1(x), cy: f1(y), r: f1(r), fill: D.bg, stroke: color, 'stroke-width': f1(LW * 1.25) }));
      g.appendChild(placedIcon(s.icon && s.icon !== 'done' ? s.icon : 'ok', 13 * k, color, x - 6.5 * k, y - 6.5 * k));
    } else if (isMilestone(s)) {
      g.appendChild(S('circle', { cx: f1(x), cy: f1(y), r: f1(r), fill: D.bg, stroke: color, 'stroke-width': f1(LW),
        'stroke-dasharray': s.kind === 'skip' ? `${f1(3.2 * k)} ${f1(2.4 * k)}` : null }));
      const hollow = s.live && s.kind === 'verdict';
      const name = s.kind === 'batch' ? 'batch' : s.kind === 'split' ? 'spawn' : s.icon || 'unknown';
      if (!hollow) g.appendChild(placedIcon(name, 12 * k, color, x - 6 * k, y - 6 * k));
    } else {
      g.appendChild(S('circle', { cx: f1(x), cy: f1(y), r: f1(r), fill: D.bg, stroke: color, 'stroke-width': f1(LW) }));
    }
    g.appendChild(hit);
  }

  inlineText(g, n, from, k) {
    const geo = this.geo;
    const fs = geo.FS.tag;
    g.appendChild(S('rect', { x: f1(from), y: f1(n.y - fs * 0.7), width: f1(Math.max(0, n.x + n.inline.dx - from + n.inline.w + 4)), height: f1(fs * 1.4), fill: D.bg }));
    g.appendChild(T(n.x + n.inline.dx, n.y + fs * 0.35, n.inline.text, { 'font-size': f1(fs), fill: D.muted }));
  }

  ring(n, s, k) {
    if (s.kind === 'activity') {
      return S('rect', { class: 'dSel', x: f1(n.x - 10 * k), y: f1(n.y - 8 * k), width: f1(20 * k), height: f1(16 * k), rx: f1(8 * k), fill: 'none', stroke: '#FFFFFF', 'stroke-width': '2' });
    }
    return S('circle', { class: 'dSel', cx: f1(n.x), cy: f1(n.y), r: f1(n.r + 4), fill: 'none', stroke: '#FFFFFF', 'stroke-width': '2' });
  }

  ariaFor(s) {
    const agent = this.story.agentById.get(s.agent);
    const who = agent ? agent.name : '';
    const when = this.handlers.timeLabel(s.kind === 'verdict' && s.start != null ? s.start : s.t);
    return [s.kind === 'batch' ? s.caption : (s.title || s.caption || ''), who, when].filter(Boolean).join(', ');
  }

  drawHeads(geo, story, phone) {
    const model = this.model;
    const heads = geo.rows.map((row) => {
      const agent = row.agent;
      const modelAgent = model.agents.get(agent.id);
      const sub = agent.role === 'subagent';
      const head = el('button', { type: 'button', class: 'gHead' + (sub ? ' sub' : ''), 'data-agent': agent.id,
        title: (sub ? displayName(model, modelAgent) + ', ' + agent.startName + ': ' + subagentOf(model, modelAgent) : agent.name) + '. About this agent' });
      head.style.top = f1(row.y) + 'px';
      head.style.paddingLeft = ((phone ? 8 : 14) + Math.min(4, row.depth) * (phone ? 6 : INDENT)) + 'px';
      const dot = el('span', { class: 'gHeadDot' });
      dot.style.background = row.color;
      const name = phone ? (sub ? agent.name : (SHORT[agent.role] || agent.name)) : agent.name;
      const line = el('span', { class: 'gHeadName' }, dot, el('span', { class: 'gHeadText', text: name }));
      // "Subagent 1" beside the describer's name (a subagent not yet named is called that already)
      if (sub && agent.startName && agent.startName !== agent.name) line.appendChild(el('span', { class: 'gHeadTag', text: agent.startName }));
      head.appendChild(line);
      if (!phone) head.appendChild(el('span', { class: 'gHeadState', text: statusOf(agent, story) }));
      return head;
    });
    this.heads.replaceChildren(...heads);
    this.heads.style.setProperty('--name-size', geo.nameSize.toFixed(1) + 'px');
    // rows close together: names on one line, no status lines (the head's title still has them)
    this.heads.classList.toggle('tight', geo.rows.length > 1 && geo.pitch < 54);
  }

  // The hover card: the step's title, one sentence, the agent and the time.
  renderTip() {
    const tip = this.tip;
    const story = this.story;
    const n = this.hover && this.geo ? this.geo.nodes.find((node) => node.id === this.hover) : null;
    if (!n || !story) { tip.hidden = true; return; }
    const s = n.step;
    const agent = story.agentById.get(s.agent);
    const modelAgent = agent ? this.model.agents.get(agent.id) : null;
    const who = agent ? [agent.name, subagentOf(this.model, modelAgent)].filter(Boolean).join(' · ') : '';
    const when = s.kind === 'verdict' && s.start != null
      ? this.handlers.timeLabel(s.start) + (s.live ? ' → now' : ' → ' + this.handlers.timeLabel(s.t))
      : this.handlers.timeLabel(s.t) + (s.kind === 'activity' && s.t1 != null && s.t1 - s.t >= 1 ? ' → ' + this.handlers.timeLabel(s.t1) : '');
    const title = s.kind === 'batch' ? s.caption : (s.title || s.caption || '');
    tip.replaceChildren(el('div', { class: 'gTipTitle', text: title }),
      s.explain ? el('div', { class: 'gTipText', text: s.explain }) : '',
      el('div', { class: 'gTipMeta', text: [who, when].filter(Boolean).join(' · ') }));
    tip.style.left = f1(n.x) + 'px';
    tip.style.top = f1(n.y) + 'px';
    tip.classList.toggle('below', n.y < 160);
    tip.classList.toggle('left', n.x > this.geo.svgW - 260);
    tip.hidden = false;
  }

  renderControls() {
    const c = this.ctl;
    c.follow.setAttribute('aria-pressed', this.follow ? 'true' : 'false');
    c.follow.classList.toggle('on', this.follow);
    c.fit.setAttribute('aria-pressed', this.fit ? 'true' : 'false');
    c.fit.classList.toggle('on', this.fit);
    if (this.caps) {
      const mode = this.handlers.settings().captions;
      for (const button of this.caps.querySelectorAll('[data-captions]')) {
        button.setAttribute('aria-pressed', button.dataset.captions === mode ? 'true' : 'false');
        button.classList.toggle('on', button.dataset.captions === mode);
      }
    }
  }

  // ---- for tests and screenshots ----------------------------------------------------------------------
  geometry() {
    // laid out again here, it is drawn again (and followed) too: the page never shows another layout than this
    // one, and a scroll the browser clamps meanwhile is judged against the canvas it clamped to
    if (this.update(false)) {
      this.draw();
      if (this.follow && !this.drag) this.followNow(true);
    }
    const geo = this.geo;
    if (!geo) return null;
    return {
      k: geo.k, level: geo.level, hover: geo.hover, fit: geo.fit, svgW: geo.svgW, totalH: geo.totalH, headWidth: this.headWidth(),
      nodes: geo.nodes.map((n) => ({ id: n.id, kind: n.step.kind, row: n.row, col: n.col, x: n.x, y: n.y, r: n.r, t: n.step.t,
        agent: n.step.agent, count: n.step.count || null, inline: n.inline ? { text: n.inline.text, x0: n.x, x1: n.x + n.inline.dx + n.inline.w } : null })),
      captions: geo.captions.map((c) => ({ id: c.id, x0: c.x0, y0: c.y0, x1: c.x1, y1: c.y1, lines: c.lines, time: c.time, tag: c.tag })),
      connectors: geo.connectors.map((c) => ({ from: c.from, to: c.to, kind: c.kind, vx: c.vx, vy0: c.vy0, vy1: c.vy1, hy: c.hy, hx0: c.hx0, hx1: c.hx1, d: c.d })),
      lines: geo.lineSegs.map((l) => ({ agent: l.agent, x1: l.x1, x2: l.x2, y: l.y, dashed: l.dashed })),
      ruler: geo.ruler.map((r) => ({ x: r.x, t: r.t, text: r.text })),
      cols: geo.cols, rows: geo.rows.map((r) => ({ id: r.agent.id, role: r.agent.role, name: r.agent.name, depth: r.depth, y: r.y })),
      now: geo.now ? { x: geo.now.x, next: geo.now.next ? geo.now.next.text : null } : null, start: this.story.start,
    };
  }
}

export { clockText };
