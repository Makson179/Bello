// The map: key steps of the run as a tree, virtualized. Only rows and edges near the
// viewport exist in the DOM, so long runs scroll smoothly. Shapes and edge paths follow
// edgeView() and renderVals() in the prototype, scaled to the row height.

import { BG, COLORS, PILL, clamp, el, hexA, isPausedReplay, isStopped, timeText } from './fmt.js';
import { icon } from './icons.js';
import { HEADS_H } from './model.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const OVERSCAN_PX = 600;
const DEFAULT_CTX_LIMIT = 32000;

// The end of the run is green only when the run completed.
function endedWell(model) { return !model.run.status || model.run.status === 'complete'; }

export function agentColor(model, agentId) {
  if (agentId === 'task') return COLORS.task;
  if (agentId === 'bello') {
    // Bello's own color is the color of the run's end (gray when it stopped or you stopped it, amber when escalated).
    const end = model.endRow();
    if (end && end.c) return PILL[end.c] || COLORS[end.c] || COLORS.bello;
    return endedWell(model) ? COLORS.bello : PILL.fail;
  }
  const agent = model.agents.get(agentId);
  return agent ? (COLORS[agent.role] || COLORS.system) : COLORS.system;
}

export function agentName(model, id) {
  if (id === 'task') return 'Task';
  if (id === 'bello' || id === 'system') return 'Bello';
  const agent = model.agents.get(id);
  return agent ? model.agentLabel(agent) : String(id || '');
}

export function agentTag(model, agentId) {
  const agent = model.agents.get(agentId);
  const marker = model.markers()[agentId];
  if (marker && marker.stopped) return 'STOPPED';
  if (agentId === 'bello') return endedWell(model) ? 'DONE' : 'ENDED';
  return agent ? agent.tag : String(agentId || '').toUpperCase();
}

// The halo every node has, plus the white ring of the selected node.
function dotRing(selected) { return selected ? '0 0 0 3px ' + BG + ', 0 0 0 5px #F2F4F7' : '0 0 0 3px ' + BG; }

// Markers and tags of a stopped run are gray: nothing there is moving.
function markerColor(model, agentId) {
  const marker = model.markers()[agentId];
  return marker && marker.stopped ? COLORS.system : agentColor(model, agentId);
}

// Who sits in each group of lanes, for the lane heads.
export function laneGroups(model) {
  const agents = [...model.agents.values()].filter((a) => !a.hidden).sort((a, b) => (a.order || 0) - (b.order || 0));
  return {
    watch: agents.filter((a) => ['runtime', 'triage', 'completion', 'adversary', 'checker'].includes(a.role) && (a.role !== 'triage' || model.show.triage)),
    coder: agents.filter((a) => a.role === 'coder' || a.role === 'revision'),
    subagents: agents.filter((a) => a.role === 'subagent'),
  };
}

export class TreeView {
  constructor(model, { box, inner, heads }, handlers) {
    this.model = model;
    this.box = box;
    this.inner = inner;
    this.heads = heads;
    this.handlers = handlers;
    this.rowEls = new Map();
    this.selected = '';
    this.matches = new Set();
    this.follow = true;
    this.lastCount = 0;
    this.bottomPad = 0;
    // Follow mode: any scroll up by the person (wheel, touch, scrollbar, keys) turns it off;
    // "Jump to now", or scrolling back down to the newest step, turns it on again.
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
    // The box changes size when the details panel opens or closes, not only with the window.
    if (typeof ResizeObserver === 'function') new ResizeObserver(() => this.schedule()).observe(box);
    window.addEventListener('resize', () => this.schedule());
  }

  schedule() {
    if (this.frame) return;
    this.frame = requestAnimationFrame(() => { this.frame = 0; this.render(); });
  }

  // Everything is drawn again (density, lane layout or settings changed).
  reset() {
    this.rowEls.forEach((entry) => entry.el.remove());
    this.rowEls.clear();
    this.headsKey = '';
    this.edgeSignature = '';
    this.schedule();
  }

  // Keys aimed at the map: from the map itself, or from the page when nothing else has focus.
  onKey(event, fromPage) {
    const key = event.key;
    if (!['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(key)) return;
    this.userIntentAt = performance.now();
    if ((key === 'ArrowDown' || key === 'ArrowUp') && this.selected) {
      event.preventDefault();
      this.moveSelection(key === 'ArrowDown' ? 1 : -1);
      return;
    }
    // Rows are one Tab stop: the arrows go from row to row, Enter opens one.
    const row = event.target && event.target.closest ? event.target.closest('#treeInner .row, #treeInner .divider') : null;
    if ((key === 'ArrowDown' || key === 'ArrowUp') && row && row.dataset.id) {
      event.preventDefault();
      this.moveFocus(row.dataset.id, key === 'ArrowDown' ? 1 : -1);
      return;
    }
    const up = key === 'PageUp' || key === 'Home' || key === 'ArrowUp' || (key === ' ' && event.shiftKey);
    if (fromPage) {
      // Keys aimed at the page scroll the map, so what they do and what Follow does agree.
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

  // The person moves up, away from the newest step: stop following it.
  leaveNewest() {
    if (this.follow && this.box.scrollTop > 0) this.setFollow(false);
  }

  atBottom() { return this.box.scrollTop + this.box.clientHeight >= this.box.scrollHeight - 4; }

  onScroll() {
    const now = performance.now();
    const top = this.box.scrollTop;
    const movedUp = top < this.lastTop - 1;
    const movedDown = top > this.lastTop + 1;
    // Shorter content (a setting, a resize) pulls the scroll position up by itself.
    const shrank = now - this.shrunkAt < 250;
    this.lastTop = top;
    const byUser = this.pointerDown || now - this.userIntentAt < 1000;
    // A person who scrolls during an automatic scroll wins over it.
    const automatic = !this.pointerDown && now < this.programmaticUntil && this.userIntentAt < this.programmaticAt;
    if (this.follow && movedUp && !shrank && byUser && !automatic) this.setFollow(false);
    // Back down at the newest step by hand: following again, so "Jump to now" goes away.
    else if (!this.follow && movedDown && byUser && !automatic && this.atBottom()) this.setFollow(true, { scroll: false });
    this.schedule();
  }

  setFollow(value, { scroll = true } = {}) {
    const changed = this.follow !== value;
    this.follow = value;
    if (changed) this.handlers.onFollowChange(value);
    if (value && scroll) this.scrollToNewest(true);
  }

  markProgrammatic(ms) {
    this.programmaticAt = performance.now();
    this.programmaticUntil = this.programmaticAt + ms;
  }

  scrollToNewest(force) {
    const view = this.model.view();
    const last = view.items[view.items.length - 1];
    if (!last) return;
    const target = Math.max(0, this.box.scrollHeight - this.box.clientHeight);
    const far = Math.abs(target - this.box.scrollTop) > this.box.clientHeight * 2;
    this.markProgrammatic(far || force ? 120 : 900);
    if (force || far) this.box.scrollTop = target;
    else if (Math.abs(target - this.box.scrollTop) > 1) this.box.scrollTo({ top: target, behavior: 'smooth' });
  }

  // Bring a map row into view: centered, or only as far as needed.
  scrollToNode(id, { ifNeeded = false } = {}) {
    const view = this.model.view();
    const index = view.indexOf.get(id);
    if (index == null) return false;
    const item = view.items[index];
    const visible = item.y >= this.box.scrollTop + HEADS_H && item.y + item.h <= this.box.scrollTop + this.box.clientHeight - this.bottomPad;
    if (ifNeeded && visible) return true;
    this.markProgrammatic(150);
    this.box.scrollTop = Math.max(0, item.y + item.h / 2 - this.box.clientHeight / 2);
    this.schedule();
    return true;
  }

  // A short highlight on the map row a terminal line belongs to.
  flash(id) {
    this.flashId = id;
    this.flashUntil = performance.now() + 1200;
    const entry = this.rowEls.get(id);
    if (entry) { entry.el.classList.remove('flash'); void entry.el.offsetWidth; entry.el.classList.add('flash'); }
    this.schedule();
  }

  moveFocus(fromId, step) {
    const view = this.model.view();
    let index = view.indexOf.get(fromId);
    if (index == null) return;
    do { index += step; } while (index >= 0 && index < view.items.length && ['ph', 'gap'].includes(view.items[index].n.h));
    if (index < 0 || index >= view.items.length) return;
    const item = view.items[index];
    this.tabRow = item.n.id;
    this.focusNext = item.n.id;
    if (item.y < this.box.scrollTop + HEADS_H + 8 || item.y + item.h > this.box.scrollTop + this.box.clientHeight - 20) {
      if (step < 0) this.setFollow(false);
      this.markProgrammatic(150);
      this.box.scrollTop = step > 0 ? item.y + item.h - this.box.clientHeight + 24 : item.y - HEADS_H - 8;
    }
    this.render();
  }

  moveSelection(step) {
    const view = this.model.view();
    let index = view.indexOf.get(this.selected);
    if (index == null) return;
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
    if (item.y < this.box.scrollTop + HEADS_H + 8 || item.y + item.h > this.box.scrollTop + this.box.clientHeight - 20 - this.bottomPad) {
      // Moving the selection out of view is navigating: stop following the newest step.
      this.setFollow(false);
      this.scrollToNode(item.n.id);
    }
  }

  render() {
    const model = this.model;
    if (!this.box.clientHeight && !this.box.clientWidth) return; // on another screen
    if (model.setCompact(this.box.clientWidth < 560)) { this.rowEls.forEach((entry) => entry.el.remove()); this.rowEls.clear(); this.headsKey = ''; }
    const view = model.view();
    const textX = model.textX();
    const width = Math.max(this.box.clientWidth, textX + (model.compact ? 200 : 360));
    const height = view.height + this.bottomPad;
    if (height < this.lastHeight) this.shrunkAt = performance.now();
    this.lastHeight = height;
    this.inner.style.height = height + 'px';
    this.inner.style.width = width + 'px';
    this.renderHeads(view);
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
    // One row takes Tab: the selected one, the one the arrows reached, else the newest drawn row.
    const drawn = (id) => { const at = view.indexOf.get(id); return at != null && at >= i0 && at <= i1; };
    let tabRow = [this.selected, this.tabRow].find((id) => id && drawn(id));
    if (!tabRow) for (let i = i1; i >= i0; i--) if (!['ph', 'gap'].includes(view.items[i].n.h)) { tabRow = view.items[i].n.id; break; }
    for (let i = i0; i <= i1; i++) {
      const item = view.items[i];
      const key = item.n.id;
      keep.add(key);
      let entry = this.rowEls.get(key);
      const stamp = this.stampFor(item, textX);
      if (!entry || entry.stamp !== stamp) {
        const elNew = this.buildRow(item, textX);
        const focused = entry && document.activeElement === entry.el;
        if (entry) entry.el.replaceWith(elNew); else this.inner.appendChild(elNew);
        if (focused) elNew.focus({ preventScroll: true });
        entry = { el: elNew, stamp, selected: elNew.classList.contains('selected') };
        this.rowEls.set(key, entry);
      }
      // Selection and search marks are patched in place: rebuilding would drop keyboard focus.
      const selected = this.selected === key;
      if (entry.selected !== selected) { this.markSelected(entry.el, selected); entry.selected = selected; }
      entry.el.classList.toggle('match', this.matches.has(key));
      if (entry.el.tagName === 'BUTTON') entry.el.tabIndex = key === tabRow ? 0 : -1;
      if (this.focusNext === key) { this.focusNext = ''; entry.el.focus({ preventScroll: true }); }
      entry.el.style.top = item.y + 'px';
    }
    for (const [key, entry] of this.rowEls) {
      if (keep.has(key)) continue;
      // The focused row stays (off screen) so the keyboard does not fall back to the page.
      if (document.activeElement === entry.el && view.indexOf.has(key)) { entry.el.style.top = view.items[view.indexOf.get(key)].y + 'px'; continue; }
      entry.el.remove();
      this.rowEls.delete(key);
    }
    this.renderEdges(i0, i1, top, bottom, width);
    // Only new map rows move a following view; a setting changes the view, not the run.
    const count = view.items.length;
    if (this.follow && !this.pointerDown && count !== this.lastCount) this.scrollToNewest(false);
    this.lastCount = count;
  }

  stampFor(item, textX) {
    const n = item.n;
    const model = this.model;
    const markers = model.markers();
    let current = model.currentAgents(n.id).map((a) => a + ':' + (markers[a].waiting ? 1 : 0)).join(',');
    if (current && isStopped(model.run)) current += ':stopped';
    if (current && (n.a === 'bello' || model.run.ended)) current += ':' + (model.run.status || '') + (model.run.ended ? ':ended' : '');
    return [n._v || 0, current, textX, item.h, model.timeMode, model.run.started || 0, isPausedReplay(model.run), model.title(n),
      agentName(model, n.a)].join('|');
  }

  renderHeads(view) {
    const model = this.model;
    const groups = laneGroups(model);
    const subsShown = model.show.subagents && view.maxLane >= 2;
    const key = [view.maxLane, model.watchShown(), subsShown, model.compact, groups.watch.length, groups.coder.length, groups.subagents.length,
      groups.subagents.length === 1 ? model.agentLabel(groups.subagents[0]) : ''].join('|');
    if (this.headsKey === key) return;
    this.headsKey = key;
    this.heads.replaceChildren();
    if (model.compact) return;
    const DOTS = { watch: COLORS.runtime, coder: COLORS.coder, subagents: COLORS.subagent };
    const head = (group, label, x, title, align) => {
      const dot = el('span', { class: 'laneDot', style: { background: DOTS[group] } });
      const button = el('button', { type: 'button', class: 'laneHead' + (align === 'left' ? ' left' : ''), 'data-group': group,
        title, 'aria-label': title, 'aria-haspopup': 'true' }, dot, label);
      button.style.left = x + 'px';
      button.addEventListener('click', () => this.handlers.onLaneHead(group, button));
      this.heads.appendChild(button);
    };
    if (model.watchShown() && groups.watch.length) {
      head('watch', 'WATCH', model.laneX(0), 'Supervision: ' + groups.watch.map((a) => a.name.toLowerCase()).join(', ') + '. Open an agent card');
    }
    head('coder', 'CODER', model.laneX(1), groups.coder.length > 1 ? 'The coder and the revision coder. Open a card' : 'The coder. Open its card');
    if (subsShown && groups.subagents.length) {
      head('subagents', groups.subagents.length === 1 ? 'SUBAGENT' : 'SUBAGENTS', model.laneX(2) - 8,
        groups.subagents.length === 1 ? model.agentLabel(groups.subagents[0]) + '. Open its card' : groups.subagents.length + ' subagents, one lane each while they work. Open a card', 'left');
    }
  }

  markSelected(row, selected) {
    if (!row.classList.contains('row') && !row.classList.contains('divider')) return;
    row.classList.toggle('selected', selected);
    row.setAttribute('aria-pressed', selected ? 'true' : 'false');
    const dot = row.querySelector('.dot');
    if (dot) dot.style.boxShadow = dotRing(selected);
  }

  buildRow(item, textX) {
    const n = item.n;
    const model = this.model;
    const h = item.h;
    if (n.h === 'ph' || n.h === 'gap') {
      const thin = el('div', { class: 'thin', style: { height: h + 'px', paddingLeft: textX + 'px' } });
      if (n.h === 'ph') thin.append(el('span', { class: 'phaseLabel', text: n.t }), el('span', { class: 'phaseRule' }));
      else thin.append(el('span', { class: 'gapLabel', text: n.t }));
      return thin;
    }
    const time = timeText(model, n.t0);
    if (n.h === 'div') {
      const div = el('button', { type: 'button', class: 'divider btRow' + (this.selected === n.id ? ' selected' : ''), 'data-id': n.id,
        'aria-pressed': this.selected === n.id ? 'true' : 'false', 'aria-label': model.title(n) + (time ? ', ' + time : '') });
      div.style.height = h + 'px';
      div.style.paddingLeft = Math.max(12, textX - 25) + 'px';
      div.append(el('span', { class: 'rowIcon', style: { color: '#FFD08A' } }, icon(n.i || 'restart')),
        el('span', { class: 'rowTitle', text: model.title(n) }), el('span', { class: 'rowClock', text: time }));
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
    if (this.flashId === n.id && performance.now() < (this.flashUntil || 0)) classes.push('flash');
    // The fade-in plays once on the row it was built on; its end needs no rebuild (that could eat a click).
    if (model.isFresh(n.id)) classes.push('fresh');
    const who = agentName(model, n.a);
    const shown = model.title(n);
    const row = el('button', {
      type: 'button', class: classes.join(' '), 'aria-pressed': selected ? 'true' : 'false', 'data-id': n.id,
      'aria-label': shown + (n.sub ? ' (' + n.sub + ')' : '') + ', ' + who + (time ? ', ' + time : ''),
    });
    row.style.height = h + 'px';
    row.addEventListener('click', () => this.handlers.onSelect(n.id));
    const mid = h / 2;
    if (current.length) {
      const agentId = current[0];
      const cc = markerColor(model, agentId);
      const marker = model.markers()[agentId];
      const waiting = !!(marker && marker.waiting);
      const ring = el('span', { class: 'ring', 'aria-hidden': 'true' });
      Object.assign(ring.style, { left: x + 'px', top: (mid - 11) + 'px', border: '2px ' + (waiting ? 'dashed' : 'solid') + ' ' + cc });
      // Nothing pulses once the run cannot move (finished, its controller gone, or the replay paused).
      if (!isStopped(model.run) && !model.run.ended && !isPausedReplay(model.run)) {
        const pulse = el('span', { class: 'pulse', 'aria-hidden': 'true' });
        Object.assign(pulse.style, { left: x + 'px', top: (mid - 11) + 'px', background: hexA(cc, 0.35) });
        if (waiting) pulse.style.animationDuration = '3s';
        row.appendChild(pulse);
      }
      row.appendChild(ring);
    }
    row.appendChild(this.buildDot(n, x, color, selected, mid));
    const text = el('span', { class: 'rowText' });
    text.style.left = textX + 'px';
    for (const agentId of current.slice(0, 2)) {
      const cc = markerColor(model, agentId);
      text.appendChild(el('span', { class: 'tag', style: { color: cc, background: hexA(cc, 0.14) }, text: agentTag(model, agentId) }));
    }
    const muted = n.muted || model.agentRole(n.a) === 'triage';
    const iconColor = muted ? '#8C95A2' : (n.ic ? (PILL[n.ic] || color) : color);
    text.appendChild(el('span', { class: 'rowIcon', style: { color: iconColor } }, icon(n.i || n.k)));
    // A described key step shows the describer's title; the panel keeps Bello's within reach.
    const title = el('span', { class: 'rowTitle', text: shown });
    title.style.color = muted ? '#A9B1BC' : (running ? '#F2F4F7' : (n.pr ? '#A9B1BC' : '#C9CED6'));
    title.style.fontWeight = running ? '500' : '400';
    text.appendChild(title);
    if (n.sub) text.appendChild(el('span', { class: 'rowSub', text: n.sub }));
    // Lanes are reused, so a subagent's steps say whose they are (unless its now-tag already does).
    const agent = model.agents.get(n.a);
    if (agent && agent.role === 'subagent' && n.k !== 'spawned' && !current.includes(n.a)) {
      text.appendChild(el('span', { class: 'rowWho', text: agent.short || agent.name }));
    }
    for (const pill of model.shownPills(n)) {
      const pc = PILL[pill[1]] || COLORS[pill[1]] || '#9AA3B2';
      const span = el('span', { class: 'pill' + (pill[2] ? ' blink' : '') + (pill[3] ? ' keep' : ''), text: pill[0] });
      span.style.color = pc;
      span.style.background = hexA(pc, 0.13);
      text.appendChild(span);
    }
    // The time sits right after the label, not at the far edge of the row.
    text.appendChild(el('span', { class: 'rowClock', text: time }));
    row.appendChild(text);
    return row;
  }

  buildDot(n, x, color, selected, mid) {
    let size = 10, fill = color, border = 'none', radius = '50%', rot = 'none';
    const shape = n.s || 'dot';
    if (shape === 'big' || shape === 'bigring') size = 16;
    if (shape === 'bigring') { fill = BG; border = '2px solid ' + color; }
    if (shape === 'ring') { size = 11; fill = BG; border = '2px solid ' + color; }
    if (shape === 'diamond') { size = 11; radius = '2px'; rot = 'rotate(45deg)'; }
    if (shape === 'diamond-sm') { size = 8; radius = '2px'; rot = 'rotate(45deg)'; }
    const dot = el('span', { class: 'dot', 'aria-hidden': 'true' });
    Object.assign(dot.style, {
      left: (x - size / 2) + 'px', top: (mid - size / 2) + 'px', width: size + 'px', height: size + 'px',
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
    // The prototype's curves were drawn for 44 px rows; they scale with the row height.
    const k = view.rowH / 44;
    const c32 = 32 * k, c20 = 20 * k, c12 = 12 * k;
    const parts = [];
    const yOf = (i) => view.items[i].y + view.items[i].h / 2 - top;
    const xOf = (i) => model.laneX(view.items[i].n.l);
    if (view.items.length) {
      for (const e of model.edgesInRange(Math.max(0, i0 - 1), i1 + 1)) {
        let a = e.from, b = e.to;
        if (a > b) { const t = a; a = b; b = t; }
        const A = view.items[a].n, B = view.items[b].n;
        const x1 = xOf(a), x2 = xOf(b), y2 = yOf(b);
        const y1 = e.k === 'trigger' ? Math.max(yOf(a), y2 - c32) : yOf(a);
        let d;
        if (x1 === x2) d = 'M ' + x1 + ' ' + y1 + ' L ' + x2 + ' ' + y2;
        else if (e.k === 'spawn' || e.k === 'lane' || e.k === 'wait') d = 'M ' + x1 + ' ' + y1 + ' C ' + x1 + ' ' + (y1 + c20) + ' ' + x2 + ' ' + (y1 + c12) + ' ' + x2 + ' ' + (y1 + c32) + ' L ' + x2 + ' ' + y2;
        else d = 'M ' + x1 + ' ' + y1 + ' L ' + x1 + ' ' + (y2 - c32) + ' C ' + x1 + ' ' + (y2 - c12) + ' ' + x2 + ' ' + (y2 - c20) + ' ' + x2 + ' ' + y2;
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
        } else if (e.k === 'join') {
          // One check in two steps (the adversary's report and its checker): a short solid line.
          color = COLORS[e.c] || agentColor(model, A.a); sw = 1.8; op = 0.8;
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
}
