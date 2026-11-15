// Virtualized run tree. Only rows and edges near the viewport exist in the DOM,
// so runs with tens of thousands of nodes scroll smoothly. Geometry, sizes and
// edge paths follow edgeView() and renderVals() in the prototype.

import { BG, COLORS, PILL, clamp, clock, el, hexA, isStopped } from './fmt.js';
import { icon } from './icons.js';
import { ROW_H } from './model.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const OVERSCAN_PX = 600;
const DEFAULT_CTX_LIMIT = 32000;

const MARK_COLORS = {
  intervention: '#FFB547', review: '#63DB98', failure: '#FF8E9C', compaction: '#5EC8FF',
  adversary: '#FF7A8C', restart: '#FFD08A', error: '#FF8E9C', deny: '#FF8E9C', ready: '#63DB98',
};

// The end of the run is green only when the run completed.
function endedWell(model) { return !model.run.status || model.run.status === 'complete'; }

export function agentColor(model, agentId) {
  if (agentId === 'task') return COLORS.task;
  if (agentId === 'bello') return endedWell(model) ? COLORS.bello : PILL.fail;
  const agent = model.agents.get(agentId);
  return agent ? (COLORS[agent.role] || COLORS.system) : COLORS.system;
}

export function agentTag(model, agentId) {
  const agent = model.agents.get(agentId);
  if (agentId === 'bello') return endedWell(model) ? 'DONE' : 'ENDED';
  const marker = model.markers()[agentId];
  if (marker && marker.stopped) return 'STOPPED';
  return agent ? agent.tag : String(agentId || '').toUpperCase();
}

// The halo every node has, plus the white ring of the selected node.
function dotRing(selected) { return selected ? '0 0 0 3px ' + BG + ', 0 0 0 5px #F2F4F7' : '0 0 0 3px ' + BG; }

// Markers and tags of a stopped run are gray: nothing there is moving.
function markerColor(model, agentId) {
  const marker = model.markers()[agentId];
  return marker && marker.stopped ? COLORS.system : agentColor(model, agentId);
}

export class TreeView {
  constructor(model, { box, inner, heads, overview }, handlers) {
    this.model = model;
    this.box = box;
    this.inner = inner;
    this.heads = heads;
    this.overview = overview;
    this.handlers = handlers;
    this.rowEls = new Map();
    this.selected = '';
    this.matches = new Set();
    this.follow = true;
    this.lastCount = 0;
    // Follow mode: any scroll up by the person (wheel, touch, scrollbar, keys) turns it off;
    // only the Follow and "Jump to now" buttons turn it on again.
    this.userIntentAt = -Infinity;
    this.pointerDown = false;
    this.programmaticAt = -Infinity;
    this.programmaticUntil = -Infinity;
    this.lastTop = 0;
    this.lastHeight = 0;
    this.shrunkAt = -Infinity;
    this.frame = 0;
    this.svg = document.createElementNS(SVG_NS, 'svg');
    this.svg.setAttribute('class', 'edgeLayer');
    this.svg.setAttribute('aria-hidden', 'true');
    this.inner.appendChild(this.svg);
    this.emptyEl = el('div', { class: 'empty', hidden: true });
    this.inner.appendChild(this.emptyEl);
    const intent = () => { this.userIntentAt = performance.now(); };
    box.addEventListener('wheel', (event) => {
      intent();
      if (event.deltaY >= 0 || !this.follow) return;
      if (performance.now() < this.programmaticUntil && box.scrollTop > 0) {
        // A running automatic smooth scroll would swallow this turn: stop it and apply the turn here.
        event.preventDefault();
        const unit = event.deltaMode === 1 ? 40 : event.deltaMode === 2 ? box.clientHeight : 1;
        box.scrollTo({ top: Math.max(0, box.scrollTop + event.deltaY * unit), behavior: 'instant' });
      }
      this.leaveNewest();
    }, { passive: false });
    box.addEventListener('touchstart', (event) => { intent(); this.touchY = event.touches[0] ? event.touches[0].clientY : null; }, { passive: true });
    box.addEventListener('touchmove', (event) => {
      intent();
      const y = event.touches[0] ? event.touches[0].clientY : null;
      if (y != null && this.touchY != null && y > this.touchY + 8) this.leaveNewest();
    }, { passive: true });
    // A press on the box itself (not on a row) is its scrollbar; dragging can take a while.
    box.addEventListener('pointerdown', (event) => { if (event.target === box) { this.pointerDown = true; intent(); } }, { passive: true });
    window.addEventListener('pointerup', () => { if (this.pointerDown) { this.pointerDown = false; intent(); } }, { passive: true });
    window.addEventListener('pointercancel', () => { this.pointerDown = false; }, { passive: true });
    box.addEventListener('keydown', (event) => this.onKey(event));
    box.addEventListener('scroll', () => this.onScroll(), { passive: true });
    window.addEventListener('resize', () => this.schedule());
    this.overview.addEventListener('click', (event) => this.onOverviewClick(event));
  }

  schedule() {
    if (this.frame) return;
    this.frame = requestAnimationFrame(() => { this.frame = 0; this.render(); });
  }

  // Keys aimed at the tree: from the tree itself, or from the page when nothing else has focus.
  onKey(event, fromPage) {
    const key = event.key;
    if (!['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(key)) return;
    this.userIntentAt = performance.now();
    if ((key === 'ArrowDown' || key === 'ArrowUp') && this.selected) {
      event.preventDefault();
      this.moveSelection(key === 'ArrowDown' ? 1 : -1);
      return;
    }
    const up = key === 'PageUp' || key === 'Home' || key === 'ArrowUp' || (key === ' ' && event.shiftKey);
    if (fromPage) {
      // Keys aimed at the page scroll the tree, so what they do and what Follow does agree.
      event.preventDefault();
      const page = this.box.clientHeight * 0.9;
      const by = { ArrowUp: -40, ArrowDown: 40, PageUp: -page, PageDown: page, ' ': event.shiftKey ? -page : page }[key];
      if (up) this.leaveNewest();
      if (key === 'Home') this.box.scrollTop = 0;
      else if (key === 'End') this.box.scrollTop = this.box.scrollHeight;
      else this.box.scrollTop += by;
      return;
    }
    if (up) this.leaveNewest();
  }

  // The person moves up, away from the newest row: stop following it.
  leaveNewest() {
    if (this.follow && this.box.scrollTop > 0) this.setFollow(false);
  }

  onScroll() {
    const now = performance.now();
    const top = this.box.scrollTop;
    const movedUp = top < this.lastTop - 1;
    // Shorter content (a filter, a collapsed group) pulls the scroll position up by itself.
    const shrank = now - this.shrunkAt < 250;
    this.lastTop = top;
    const byUser = this.pointerDown || now - this.userIntentAt < 1000;
    // A person who scrolls during an automatic scroll wins over it.
    const automatic = !this.pointerDown && now < this.programmaticUntil && this.userIntentAt < this.programmaticAt;
    if (this.follow && movedUp && !shrank && byUser && !automatic) this.setFollow(false);
    this.schedule();
  }

  setFollow(value) {
    const changed = this.follow !== value;
    this.follow = value;
    if (changed) this.handlers.onFollowChange(value);
    if (value) this.scrollToNewest(true);
  }

  markProgrammatic(ms) {
    this.programmaticAt = performance.now();
    this.programmaticUntil = this.programmaticAt + ms;
  }

  scrollToNewest(force) {
    const view = this.model.view();
    const last = view.items[view.items.length - 1];
    if (!last) return;
    const y = last.y + last.h / 2;
    const target = Math.max(0, y - this.box.clientHeight + 140);
    const far = Math.abs(target - this.box.scrollTop) > this.box.clientHeight * 2;
    this.markProgrammatic(far || force ? 120 : 900);
    if (force || far) this.box.scrollTop = target;
    else if (y > this.box.scrollTop + this.box.clientHeight - 100 || y < this.box.scrollTop) this.box.scrollTo({ top: target, behavior: 'smooth' });
  }

  scrollToNode(id, { center = true } = {}) {
    const view = this.model.view();
    const index = view.indexOf.get(id);
    if (index == null) return false;
    const item = view.items[index];
    const target = center ? item.y + item.h / 2 - this.box.clientHeight / 2 : item.y - 60;
    this.markProgrammatic(150);
    this.box.scrollTop = Math.max(0, target);
    this.schedule();
    return true;
  }

  moveSelection(step) {
    const view = this.model.view();
    let index = view.indexOf.get(this.selected);
    if (index == null) {
      // The selected node is hidden: a member of a collapsed group lands on its group,
      // a filtered node on the nearest visible row in that direction.
      const hash = this.selected.indexOf('#');
      const base = hash > 0 ? this.selected.slice(0, hash) : this.selected;
      let target = hash > 0 ? view.indexOf.get(base) : null;
      if (target == null) {
        const rows = this.model.rows;
        for (let pos = rows.findIndex((r) => r.id === base) + step; pos >= 0 && pos < rows.length; pos += step) {
          const at = view.indexOf.get(rows[pos].id);
          if (at != null && !['ph', 'gap'].includes(rows[pos].h)) { target = at; break; }
        }
      }
      if (target != null) this.selectIndex(target);
      return;
    }
    do { index += step; } while (index >= 0 && index < view.items.length && ['ph', 'gap'].includes(view.items[index].n.h));
    if (index < 0 || index >= view.items.length) return;
    this.selectIndex(index);
  }

  selectIndex(index) {
    const view = this.model.view();
    const item = view.items[index];
    this.handlers.onSelect(item.n.id, { keyboard: true, keep: true });
    // Focus follows the selection when it was on a row (or nowhere), so Enter and Tab continue from here.
    const active = document.activeElement;
    if (!active || active === document.body || (this.box.contains(active) && active !== this.box)) this.focusNext = item.n.id;
    if (item.y < this.box.scrollTop + 50 || item.y + item.h > this.box.scrollTop + this.box.clientHeight - 20) {
      // Moving the selection out of view is navigating: stop following the newest row.
      this.setFollow(false);
      this.scrollToNode(item.n.id);
    }
  }

  render() {
    const model = this.model;
    if (model.setCompact(this.box.clientWidth < 700)) { this.rowEls.forEach((entry) => entry.el.remove()); this.rowEls.clear(); this.headsKey = ''; }
    const view = model.view();
    const textX = model.textX();
    const width = Math.max(this.box.clientWidth, textX + (model.compact ? 200 : 560));
    if (view.height < this.lastHeight) this.shrunkAt = performance.now();
    this.lastHeight = view.height;
    this.inner.style.height = view.height + 'px';
    this.inner.style.width = width + 'px';
    this.renderHeads();
    const empty = view.items.length === 0;
    this.emptyEl.hidden = !empty;
    if (empty) this.emptyEl.textContent = this.handlers.emptyText();
    const top = Math.max(0, this.box.scrollTop - OVERSCAN_PX);
    // Never draw past the content: absolutely positioned layers would make the box scrollable.
    const bottom = Math.min(view.height, this.box.scrollTop + this.box.clientHeight + OVERSCAN_PX);
    const i0 = model.indexAtY(top);
    let i1 = model.indexAtY(bottom);
    if (i1 >= view.items.length) i1 = view.items.length - 1;
    const keep = new Set();
    for (let i = i0; i <= i1; i++) {
      const item = view.items[i];
      const key = item.n.id;
      keep.add(key);
      let entry = this.rowEls.get(key);
      const stamp = this.stampFor(item);
      if (!entry || entry.stamp !== stamp) {
        const elNew = this.buildRow(item, textX);
        const focused = entry && document.activeElement === entry.el;
        if (entry) entry.el.replaceWith(elNew); else this.inner.appendChild(elNew);
        if (focused) elNew.focus({ preventScroll: true });
        entry = { el: elNew, stamp, selected: elNew.classList.contains('selected') };
        this.rowEls.set(key, entry);
      }
      // Selection is patched in place: rebuilding would drop keyboard focus and break double clicks.
      const selected = this.selected === key;
      if (entry.selected !== selected) { this.markSelected(entry.el, selected); entry.selected = selected; }
      if (this.focusNext === key) { this.focusNext = ''; entry.el.focus({ preventScroll: true }); }
      entry.el.style.top = item.y + 'px';
    }
    for (const [key, entry] of this.rowEls) {
      if (!keep.has(key)) { entry.el.remove(); this.rowEls.delete(key); }
    }
    this.renderEdges(i0, i1, top, bottom, width);
    this.renderOverview();
    // Only new rows move a following view; opening a group or a filter changes the view, not the run.
    if (this.follow && !this.pointerDown && model.rows.length !== this.lastCount) this.scrollToNewest(false);
    this.lastCount = model.rows.length;
  }

  stampFor(item) {
    const n = item.n;
    const markers = this.model.markers();
    let current = this.model.currentAgents(n.id).map((a) => a + ':' + (markers[a].waiting ? 1 : 0)).join(',');
    if (current && isStopped(this.model.run)) current += ':stopped';
    if (current && (n.a === 'bello' || this.model.run.ended)) current += ':' + (this.model.run.status || '') + (this.model.run.ended ? ':ended' : '');
    const groupOpen = n.g ? (this.model.expanded.has(n.id) ? 'o' : 'c') : '';
    return [n._v || 0, current, this.matches.has(n.id) ? 'm' : '',
      groupOpen, this.model.textX(), item.h, item.member ? 'mb' : ''].join('|');
  }

  renderHeads() {
    const model = this.model;
    const key = model.maxLane + '|' + model.filters.watch + '|' + model.filters.subagents + '|' + model.compact;
    if (this.headsKey === key) return;
    this.headsKey = key;
    this.heads.replaceChildren();
    if (model.compact) { this.heads.replaceChildren(); return; }
    if (model.filters.watch) this.heads.appendChild(el('span', { class: 'laneHead', style: { left: model.laneX(0) + 'px' }, text: 'WATCH' }));
    this.heads.appendChild(el('span', { class: 'laneHead', style: { left: model.laneX(1) + 'px' }, text: 'CODER' }));
    if (model.maxLane >= 2 && model.filters.subagents) {
      const last = Math.min(model.maxLane, 9);
      const center = (model.laneX(2) + model.laneX(Math.max(2, last))) / 2;
      this.heads.appendChild(el('span', { class: 'laneHead', style: { left: Math.max(center, model.laneX(2) + 20) + 'px' }, text: 'SUBAGENTS' }));
    }
  }

  markSelected(row, selected) {
    if (!row.classList.contains('row') && !row.classList.contains('divider')) return;
    row.classList.toggle('selected', selected);
    if (row.classList.contains('row')) row.setAttribute('aria-pressed', selected ? 'true' : 'false');
    const dot = row.querySelector('.dot');
    if (dot) dot.style.boxShadow = dotRing(selected);
  }

  buildRow(item, textX) {
    const n = item.n;
    const model = this.model;
    if (n.h === 'ph' || n.h === 'gap') {
      const thin = el('div', { class: 'thin', style: { height: item.h + 'px', paddingLeft: textX + 'px' } });
      if (n.h === 'ph') {
        thin.append(el('span', { class: 'phaseLabel', text: n.t }), el('span', { class: 'phaseRule' }));
      } else {
        thin.append(el('span', { class: 'gapLabel', text: n.t }));
      }
      return thin;
    }
    if (n.h === 'div') {
      const div = el('button', { type: 'button', class: 'divider btRow' + (this.selected === n.id ? ' selected' : ''), 'aria-label': n.t });
      div.style.paddingLeft = (textX - 25) + 'px';
      const ic = el('span', { class: 'rowIcon', style: { color: '#FFD08A' } }, icon(n.i || 'restart'));
      div.append(ic, el('span', { class: 'rowTitle', text: n.t }), el('span', { class: 'rowFill' }), el('span', { class: 'rowClock', text: this.clockOf(n.t0) }));
      div.addEventListener('click', () => this.handlers.onSelect(n.id));
      return div;
    }
    const color = n.c ? (PILL[n.c] || COLORS[n.c] || agentColor(model, n.a)) : agentColor(model, n.a);
    const x = model.laneX(n.l);
    const current = model.currentAgents(n.id);
    const selected = this.selected === n.id;
    const running = n.t1 == null && n.st === 'run';
    const classes = ['row', 'btRow'];
    if (selected) classes.push('selected');
    if (n.dn) classes.push('denied');
    if (this.matches.has(n.id)) classes.push('match');
    // The fade-in plays once on the row it was built on; its end needs no rebuild (that could eat a click).
    if (model.isFresh(n.id)) classes.push('fresh');
    const row = el('button', {
      type: 'button', class: classes.join(' '), 'aria-pressed': selected ? 'true' : 'false',
      'aria-label': n.t + ', ' + this.agentName(n.a) + ', ' + this.clockOf(n.t0),
    });
    row.style.height = ROW_H + 'px';
    row.addEventListener('click', (event) => {
      if (n.g && event.target.closest && event.target.closest('.groupToggle')) { model.toggleGroup(n.id); return; }
      // The second click of a double click belongs to the double click (it opens or closes a group).
      if (event.detail > 1) return;
      this.handlers.onSelect(n.id);
    });
    // Its first click may have closed the details of an already selected row: keep the row selected.
    row.addEventListener('dblclick', () => { if (n.g) model.toggleGroup(n.id); this.handlers.onSelect(n.id, { keep: true }); });
    if (current.length) {
      const agentId = current[0];
      const cc = markerColor(model, agentId);
      const marker = model.markers()[agentId];
      const waiting = !!(marker && marker.waiting);
      const ring = el('span', { class: 'ring', 'aria-hidden': 'true' });
      Object.assign(ring.style, { left: x + 'px', border: '2px ' + (waiting ? 'dashed' : 'solid') + ' ' + cc });
      // Nothing pulses once the run cannot move (finished, or its controller is gone).
      if (!isStopped(model.run) && !model.run.ended) {
        const pulse = el('span', { class: 'pulse', 'aria-hidden': 'true' });
        Object.assign(pulse.style, { left: x + 'px', background: hexA(cc, 0.35) });
        if (waiting) pulse.style.animationDuration = '3s';
        row.appendChild(pulse);
      }
      row.appendChild(ring);
    }
    row.appendChild(this.buildDot(n, x, color, selected, item.member));
    const text = el('span', { class: 'rowText' });
    text.style.left = (item.member ? textX + 24 : textX) + 'px';
    for (const agentId of current.slice(0, 2)) {
      const cc = markerColor(model, agentId);
      text.appendChild(el('span', { class: 'tag', style: { color: cc, background: hexA(cc, 0.14) }, text: agentTag(model, agentId) }));
    }
    if (n.g) {
      const open = model.expanded.has(n.id);
      const toggle = el('span', { class: 'groupToggle' + (open ? ' open' : ''), title: open ? 'Collapse' : 'Expand' }, icon('chevron', 13));
      text.appendChild(toggle);
    }
    const muted = n.muted || model.agentRole(n.a) === 'triage';
    const iconColor = muted ? '#8C95A2' : (n.ic ? (PILL[n.ic] || color) : color);
    text.appendChild(el('span', { class: 'rowIcon', style: { color: iconColor } }, icon(n.i || n.k)));
    const title = el('span', { class: 'rowTitle', text: n.t });
    title.style.color = muted ? '#A9B1BC' : (running ? '#F2F4F7' : (n.pr ? '#A9B1BC' : '#C9CED6'));
    title.style.fontWeight = running ? '500' : '400';
    text.appendChild(title);
    for (const pill of n.p || []) {
      const pc = PILL[pill[1]] || COLORS[pill[1]] || '#9AA3B2';
      const span = el('span', { class: 'pill' + (pill[2] ? ' blink' : '') + (pill[3] ? ' keep' : ''), text: pill[0] });
      span.style.color = pc;
      span.style.background = hexA(pc, 0.13);
      text.appendChild(span);
    }
    text.appendChild(el('span', { class: 'rowFill' }));
    text.appendChild(el('span', { class: 'rowClock', text: this.clockOf(n.t0) }));
    row.appendChild(text);
    return row;
  }

  buildDot(n, x, color, selected, member) {
    let size = 10, fill = color, border = 'none', radius = '50%', rot = 'none';
    const shape = n.s || 'dot';
    if (shape === 'big' || shape === 'bigring') size = 16;
    if (shape === 'bigring') { fill = BG; border = '2px solid ' + color; }
    if (shape === 'ring') { size = 11; fill = BG; border = '2px solid ' + color; }
    if (shape === 'diamond') { size = 11; radius = '2px'; rot = 'rotate(45deg)'; }
    if (shape === 'diamond-sm') { size = 8; radius = '2px'; rot = 'rotate(45deg)'; }
    if (member) size = Math.min(size, 7);
    const dot = el('span', { class: 'dot', 'aria-hidden': 'true' });
    Object.assign(dot.style, {
      left: (x - size / 2) + 'px', top: (22 - size / 2) + 'px', width: size + 'px', height: size + 'px',
      background: fill, border, borderRadius: radius, transform: rot, boxShadow: dotRing(selected),
    });
    return dot;
  }

  renderEdges(i0, i1, top, bottom, width) {
    const model = this.model;
    const view = model.view();
    const svg = this.svg;
    const height = Math.max(1, bottom - top);
    svg.setAttribute('width', width);
    svg.setAttribute('height', height);
    svg.style.top = top + 'px';
    svg.style.width = width + 'px';
    svg.style.height = height + 'px';
    const parts = [];
    const yOf = (i) => view.items[i].y + view.items[i].h / 2 - top;
    const xOf = (i) => model.laneX(view.items[i].n.l);
    for (const e of model.edgesInRange(Math.max(0, i0 - 1), i1 + 1)) {
      let a = e.from, b = e.to;
      if (a > b) { const t = a; a = b; b = t; }
      const A = view.items[a].n, B = view.items[b].n;
      const x1 = xOf(a), x2 = xOf(b), y2 = yOf(b);
      const y1 = e.k === 'trigger' ? Math.max(yOf(a), y2 - 32) : yOf(a);
      let d;
      if (x1 === x2) d = 'M ' + x1 + ' ' + y1 + ' L ' + x2 + ' ' + y2;
      else if (e.k === 'spawn') d = 'M ' + x1 + ' ' + y1 + ' C ' + x1 + ' ' + (y1 + 20) + ' ' + x2 + ' ' + (y1 + 12) + ' ' + x2 + ' ' + (y1 + 32) + ' L ' + x2 + ' ' + y2;
      else d = 'M ' + x1 + ' ' + y1 + ' L ' + x1 + ' ' + (y2 - 32) + ' C ' + x1 + ' ' + (y2 - 12) + ' ' + x2 + ' ' + (y2 - 20) + ' ' + x2 + ' ' + y2;
      let color, sw, dash = 'none', op = 0.6;
      if (e.k === 'lane' || e.k === 'wait') {
        color = agentColor(model, e.agent);
        const agent = model.agents.get(e.agent);
        const limit = (agent && agent.ctxLimit) || DEFAULT_CTX_LIMIT;
        sw = e.cx != null ? 1.6 + 3.9 * clamp(e.cx / limit, 0, 1) : 1.6;
        op = 0.55;
        if (e.k === 'wait') { dash = '2 7'; sw = 2; op = 0.6; }
      } else if (e.k === 'spawn') {
        color = COLORS.subagent; sw = 1.8; op = 0.8;
      } else if (e.k === 'result') {
        color = agentColor(model, A.a); sw = 1.8; dash = '5 5'; op = 0.8;
      } else if (e.k === 'trigger') {
        color = '#9AA3B2'; sw = 1.2; dash = '1 5'; op = 0.7;
      } else {
        color = COLORS[e.c] || PILL[e.c] || agentColor(model, A.a); sw = 1.8; dash = '5 5'; op = 0.8;
      }
      const fresh = model.isFresh(B.id);
      parts.push({ d, color, sw, dash, op, fresh, key: (e.id || e.k + a + '-' + b) });
    }
    const signature = top + '|' + parts.map((p) => p.key + ':' + p.d + ':' + (+p.sw).toFixed(2) + ':' + p.color + ':' + p.fresh).join(';');
    if (signature === this.edgeSignature) return;
    this.edgeSignature = signature;
    svg.replaceChildren();
    for (const p of parts) {
      const path = document.createElementNS(SVG_NS, 'path');
      path.setAttribute('d', p.d);
      path.setAttribute('fill', 'none');
      path.setAttribute('stroke', p.color);
      path.setAttribute('stroke-width', (+p.sw).toFixed(2));
      path.setAttribute('stroke-dasharray', p.dash);
      path.setAttribute('stroke-linecap', 'round');
      path.setAttribute('opacity', p.op);
      if (p.fresh) path.setAttribute('class', 'edgeFresh');
      svg.appendChild(path);
    }
  }

  renderOverview() {
    const model = this.model;
    const view = model.view();
    const strip = this.overview;
    const boxTop = this.box.offsetTop;
    const h = this.box.clientHeight;
    strip.style.top = (boxTop + 4) + 'px';
    strip.style.right = (this.box.offsetWidth - this.box.clientWidth + 2) + 'px';
    strip.style.height = Math.max(0, h - 8) + 'px';
    const stripH = Math.max(1, h - 8);
    const key = view.items.length + '|' + model.marks.length + '|' + stripH + '|' + view.height;
    if (key !== this.overviewKey) {
      this.overviewKey = key;
      strip.replaceChildren();
      const used = new Set();
      // Long runs map the whole tree onto the strip; short runs line up with their rows.
      const scale = view.height > h ? stripH / Math.max(1, view.height) : 1;
      for (const mark of model.marks) {
        let index = view.indexOf.get(mark.id);
        if (index == null) continue;
        const y = Math.round(view.items[index].y * scale);
        const slot = mark.type + ':' + y;
        if (used.has(slot)) continue;
        used.add(slot);
        const m = el('span', { class: 'mark', title: mark.label || mark.type });
        m.style.top = y + 'px';
        m.style.background = MARK_COLORS[mark.type] || '#9AA3B2';
        strip.appendChild(m);
      }
      this.viewEl = el('span', { class: 'view' });
      strip.appendChild(this.viewEl);
    }
    if (this.viewEl) {
      const total = Math.max(1, view.height);
      this.viewEl.hidden = view.height <= h;
      this.viewEl.style.top = Math.round(this.box.scrollTop / total * stripH) + 'px';
      this.viewEl.style.height = Math.max(6, Math.round(h / total * stripH)) + 'px';
    }
    strip.hidden = view.items.length < 2;
  }

  onOverviewClick(event) {
    const rect = this.overview.getBoundingClientRect();
    const fraction = clamp((event.clientY - rect.top) / Math.max(1, rect.height), 0, 1);
    const view = this.model.view();
    this.setFollow(false);
    this.markProgrammatic(150);
    this.box.scrollTop = Math.max(0, fraction * view.height - this.box.clientHeight / 2);
  }

  clockOf(t0) {
    const start = this.model.run.started;
    if (t0 == null || start == null) return '';
    return clock(t0 - start);
  }

  agentName(id) {
    if (id === 'task') return 'Task';
    if (id === 'bello') return 'Bello';
    const agent = this.model.agents.get(id);
    return agent ? agent.name : id;
  }
}
