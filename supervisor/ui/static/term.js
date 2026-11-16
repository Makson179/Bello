// The terminal: every action of every agent, one line each, newest at the bottom.
// Lines are virtualized like the map rows. It follows the newest line unless the person
// scrolled up in it; then a "back to latest" control appears. Clicking a line selects
// that action: the map shows the key step it belongs to and the panel shows the action.

import { COLORS, PILL, el, timeText } from './fmt.js';
import { icon } from './icons.js';
import { agentColor, agentName } from './tree.js';

export const LINE_H = 20;
const OVERSCAN = 12;
const isThin = (node) => node.h === 'ph' || node.h === 'gap';

export class TerminalView {
  constructor(model, parts, handlers) {
    this.model = model;
    Object.assign(this, parts);   // root, head, body, inner, newest, search, count, latest, toggle, size
    this.handlers = handlers;
    this.lineEls = new Map();
    this.state = '';             // normal | collapsed | expanded (set by setState)
    this.follow = true;
    this.query = '';
    this.selected = '';
    this.owned = '';             // the key step whose lines are tinted
    this.cache = null;
    this.frame = 0;
    this.programmaticUntil = -Infinity;
    this.body.addEventListener('scroll', () => this.onScroll(), { passive: true });
    this.body.addEventListener('keydown', (event) => this.onKey(event));
    // A scroll up by the person (wheel, finger, keys or the scrollbar) stops the following at once,
    // before the next new line could pull the view back down.
    this.body.addEventListener('wheel', (event) => { if (event.deltaY < 0) this.leave(); }, { passive: true });
    this.body.addEventListener('touchstart', (event) => { this.touchY = event.touches[0] ? event.touches[0].clientY : null; }, { passive: true });
    this.body.addEventListener('touchmove', (event) => {
      const y = event.touches[0] ? event.touches[0].clientY : null;
      if (y != null && this.touchY != null && y > this.touchY + 8) this.leave();
    }, { passive: true });
    this.body.addEventListener('pointerdown', (event) => { if (event.target === this.body) this.pointerDown = true; }, { passive: true });
    window.addEventListener('pointerup', () => { this.pointerDown = false; }, { passive: true });
    this.inner.addEventListener('click', (event) => this.onClick(event));
    if (typeof ResizeObserver === 'function') new ResizeObserver(() => this.schedule()).observe(this.body);
    this.latest.addEventListener('click', () => {
      this.toLatest();
      // The button goes away: the keyboard continues on the newest line.
      this.wantFocus = true;
      this.focusId = '';
      this.render();
    });
    this.toggle.addEventListener('click', () => this.setState(this.state === 'collapsed' ? 'normal' : 'collapsed'));
    this.size.addEventListener('click', () => this.setState(this.state === 'expanded' ? 'normal' : 'expanded'));
    this.newest.addEventListener('click', () => { this.setState('normal'); this.toggle.focus({ preventScroll: true }); });
    this.search.addEventListener('input', () => this.setQuery(this.search.value));
    this.search.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') { event.preventDefault(); this.step(event.shiftKey ? -1 : 1); }
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        if (this.search.value) { this.search.value = ''; this.setQuery(''); } else this.search.blur();
      }
    });
  }

  schedule() {
    if (this.frame) return;
    this.frame = requestAnimationFrame(() => { this.frame = 0; this.render(); });
  }

  setState(state) {
    if (state === this.state) return;
    this.state = state;
    this.root.dataset.state = state;
    this.toggle.setAttribute('aria-expanded', state === 'collapsed' ? 'false' : 'true');
    this.toggle.setAttribute('aria-label', state === 'collapsed' ? 'Show the terminal' : 'Fold the terminal to its newest line');
    this.toggle.title = state === 'collapsed' ? 'Show the terminal' : 'Fold to one line';
    this.size.setAttribute('aria-label', state === 'expanded' ? 'Make the terminal smaller' : 'Make the terminal taller');
    this.size.title = state === 'expanded' ? 'Smaller' : 'Taller';
    this.size.replaceChildren(icon(state === 'expanded' ? 'down' : 'up', 14));
    if (state === 'collapsed') this.follow = true;
    this.handlers.onResize();
    this.schedule();
    if (this.follow) requestAnimationFrame(() => this.toBottom());
  }

  // The lines as shown: every row, or the rows that match the search.
  lines() {
    const model = this.model;
    const notes = this.handlers.notes();
    // A description or a name that arrives can match the filter too.
    const key = model.rowsVersion + '|' + this.query + '|' + model.rows.length + '|' + JSON.stringify(notes)
      + '|' + (this.query ? model.narr.v + ':' + model.showNarr : '');
    if (this.cache && this.cache.key === key) return this.cache.list;
    const q = this.query.trim().toLowerCase();
    let list = model.rows;
    if (q) list = list.filter((node) => !isThin(node) && model.searchText(node).includes(q));
    const head = q ? [] : notes.start.map((text, i) => ({ id: '#note-start-' + i, note: text }));
    const tail = q ? [] : notes.end.map((text, i) => ({ id: '#note-end-' + i, note: text }));
    list = head.concat(list, tail);
    const index = new Map(list.map((node, i) => [node.id, i]));
    this.cache = { key, list, index };
    return list;
  }

  invalidate() { this.cache = null; this.schedule(); }

  setQuery(query) {
    this.query = query;
    this.searchIndex = null;
    this.cache = null;
    this.follow = true;
    this.refreshCount();
    this.render();
    this.toBottom();
  }

  // The count and the map's highlights, again whenever lines come or go.
  refreshCount() {
    const q = this.query.trim().toLowerCase();
    const hits = q ? this.lines().filter((node) => !node.note).length : 0;
    const counted = q ? (hits === 1 ? '1 line' : hits + ' lines') : '';
    if (this.searchIndex == null || !q) this.count.textContent = counted;
    this.empty.hidden = !q || hits > 0;
    this.countedKey = this.cache ? this.cache.key : '';
    this.handlers.onQuery(q);
  }

  // Enter in the search field: the next (or previous) matching line, selected and shown.
  step(direction) {
    if (!this.query.trim()) return;
    const lines = this.lines().filter((node) => !node.note && !isThin(node));
    if (!lines.length) return;
    const from = this.searchIndex == null ? (direction > 0 ? -1 : lines.length) : this.searchIndex;
    this.searchIndex = (from + direction + lines.length) % lines.length;
    const node = lines[this.searchIndex];
    this.count.textContent = (this.searchIndex + 1) + ' of ' + lines.length;
    this.handlers.onSelect(node.id, { from: 'term', keep: true });
    this.reveal(node.id);
  }

  atBottom() { return this.body.scrollTop + this.body.clientHeight >= this.body.scrollHeight - 4; }

  leave() {
    if (!this.follow || this.state === 'collapsed') return;
    this.follow = false;
    this.renderLatest();
  }

  onScroll() {
    const bottom = this.atBottom();
    if (this.pointerDown && !bottom) this.leave();
    // Back at the newest line by hand: follow again.
    else if (!this.follow && bottom && performance.now() >= this.programmaticUntil) { this.follow = true; this.renderLatest(); }
    this.schedule();
  }

  toBottom() {
    this.programmaticUntil = performance.now() + 120;
    this.body.scrollTop = this.body.scrollHeight;
  }

  toLatest() {
    this.follow = true;
    this.renderLatest();
    this.toBottom();
    this.schedule();
  }

  renderLatest() { this.latest.hidden = this.follow || this.state === 'collapsed'; }

  // Show one line (a selection made on the map or in the panel); the terminal stops following.
  reveal(id) {
    this.lines();
    const index = this.cache.index.get(id);
    if (index == null || this.state === 'collapsed') return;
    const top = index * LINE_H;
    if (top >= this.body.scrollTop && top + LINE_H <= this.body.scrollTop + this.body.clientHeight) return;
    this.follow = false;
    this.renderLatest();
    this.programmaticUntil = performance.now() + 120;
    this.body.scrollTop = Math.max(0, top - this.body.clientHeight / 2 + LINE_H / 2);
    this.schedule();
  }

  onClick(event) {
    const line = event.target.closest && event.target.closest('.tl');
    if (!line || !line.dataset.id || line.classList.contains('info')) return;
    // The agent's name opens the agent's card; the rest of the line opens the action.
    if (event.target.closest('.tlAgent') && line.dataset.agent) { this.handlers.onAgent(line.dataset.agent); return; }
    this.handlers.onSelect(line.dataset.id, { from: 'term' });
  }

  onKey(event) {
    if (event.key === 'PageUp' || event.key === 'Home') this.leave();
    if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return;
    const lines = this.lines();
    const active = document.activeElement && document.activeElement.closest ? document.activeElement.closest('.tl') : null;
    let index = active && this.cache.index.has(active.dataset.id) ? this.cache.index.get(active.dataset.id) : lines.length;
    const step = event.key === 'ArrowDown' ? 1 : -1;
    do { index += step; } while (index >= 0 && index < lines.length && (lines[index].note || isThin(lines[index])));
    if (index < 0 || index >= lines.length) return;
    event.preventDefault();
    const id = lines[index].id;
    if (this.selected) this.handlers.onSelect(id, { from: 'term', keep: true, keyboard: true });
    this.focusId = id;
    this.wantFocus = true;
    const top = index * LINE_H;
    if (top < this.body.scrollTop || top + LINE_H > this.body.scrollTop + this.body.clientHeight) {
      this.follow = false;
      this.renderLatest();
      this.programmaticUntil = performance.now() + 120;
      this.body.scrollTop = step > 0 ? top + LINE_H - this.body.clientHeight : top;
    }
    this.render();
  }

  render() {
    const model = this.model;
    const lines = this.lines();
    if (this.query && this.cache.key !== this.countedKey) this.refreshCount();
    this.renderNewest();
    this.renderLatest();
    if (this.state === 'collapsed' || !this.body.clientHeight) { this.wasCount = lines.length; return; }
    this.inner.style.height = (lines.length * LINE_H) + 'px';
    if (this.follow && (lines.length !== this.wasCount || this.body.scrollTop + this.body.clientHeight < this.body.scrollHeight - 4)) this.toBottom();
    this.wasCount = lines.length;
    // A shorter list (a filter) has not moved the scroll position yet: read it as the new list's end.
    const top = Math.min(this.body.scrollTop, Math.max(0, lines.length * LINE_H - this.body.clientHeight));
    const first = Math.max(0, Math.floor(top / LINE_H) - OVERSCAN);
    const last = Math.min(lines.length - 1, Math.ceil((top + this.body.clientHeight) / LINE_H) + OVERSCAN);
    const keep = new Set();
    // Exactly one real line takes Tab: the focused or selected one when drawn, else the newest drawn line.
    const real = (i) => i >= first && i <= last && lines[i] && !lines[i].note && !isThin(lines[i]);
    let tabId = [this.focusId, this.selected].find((id) => id && real(this.cache.index.get(id)));
    if (!tabId) for (let i = last; i >= first; i--) if (real(i)) { tabId = lines[i].id; break; }
    if (this.wantFocus && !this.focusId) this.focusId = tabId;
    for (let i = first; i <= last; i++) {
      const node = lines[i];
      keep.add(node.id);
      let entry = this.lineEls.get(node.id);
      const owned = !!(this.owned && !node.note && !isThin(node) && model.view().owner.get(node.id) === this.owned);
      const agent = model.agents.get(node.a);
      const stamp = [node._v || 0, model.timeMode, model.run.started || 0, this.query, model.title(node),
        agent ? model.agentLabel(agent) : ''].join('|');
      if (!entry || entry.stamp !== stamp) {
        const elNew = this.buildLine(node);
        // A rebuilt line keeps the keyboard focus it had.
        const focused = entry && document.activeElement === entry.el;
        if (entry) entry.el.replaceWith(elNew); else this.inner.appendChild(elNew);
        if (focused) elNew.focus({ preventScroll: true });
        entry = { el: elNew, stamp };
        this.lineEls.set(node.id, entry);
      }
      entry.el.style.top = (i * LINE_H) + 'px';
      entry.el.classList.toggle('selected', this.selected === node.id);
      entry.el.classList.toggle('owned', owned && this.selected !== node.id);
      if (entry.el.tagName === 'BUTTON') {
        entry.el.tabIndex = node.id === tabId ? 0 : -1;
        entry.el.setAttribute('aria-pressed', this.selected === node.id ? 'true' : 'false');
      }
      if (this.wantFocus && this.focusId === node.id) { this.wantFocus = false; entry.el.focus({ preventScroll: true }); }
    }
    for (const [id, entry] of this.lineEls) {
      if (keep.has(id)) continue;
      // The focused line stays (off screen) so the keyboard does not fall back to the page.
      if (document.activeElement === entry.el && this.cache.index.has(id)) { entry.el.style.top = (this.cache.index.get(id) * LINE_H) + 'px'; continue; }
      entry.el.remove();
      this.lineEls.delete(id);
    }
  }

  // The folded terminal shows only its newest line (whatever the search).
  renderNewest() {
    const rows = this.model.rows;
    let node = null;
    for (let i = rows.length - 1; i >= 0; i--) if (!isThin(rows[i])) { node = rows[i]; break; }
    const key = node ? node.id + ':' + (node._v || 0) + ':' + this.model.timeMode + ':' + this.model.title(node) : '';
    if (key === this.newestKey) return;
    this.newestKey = key;
    this.newest.replaceChildren(...(node ? this.lineParts(node) : [el('span', { class: 'tlTitle muted', text: 'No steps yet' })]));
  }

  lineParts(node) {
    const model = this.model;
    const agent = model.agents.get(node.a);
    const color = agentColor(model, node.a);
    const muted = node.muted || (agent && agent.role === 'triage');
    const iconColor = muted ? '#8C95A2' : (node.c ? (PILL[node.c] || COLORS[node.c] || color) : color);
    const parts = [
      el('span', { class: 'tlTime', text: timeText(model, node.t0) }),
      el('span', { class: 'tlAgent', style: { color }, text: agent ? (agent.short || agent.name) : agentName(model, node.a) }),
      el('span', { class: 'tlIcon', style: { color: iconColor } }, icon(node.i || node.k, 13)),
      el('span', { class: 'tlTitle' + (muted ? ' muted' : ''), text: model.title(node) }),
    ];
    const pill = model.shownPills(node)[0];
    if (pill) parts.push(el('span', { class: 'tlPill', style: { color: PILL[pill[1]] || COLORS[pill[1]] || '#9AA3B2' }, text: pill[0] }));
    return parts;
  }

  buildLine(node) {
    const model = this.model;
    if (node.note) return el('div', { class: 'tl info note', text: node.note, title: node.note });
    if (isThin(node)) {
      const line = el('div', { class: 'tl info' + (node.h === 'ph' ? ' phase' : ''), 'aria-hidden': 'true' },
        el('span', { class: 'tlTime', text: timeText(model, node.t0) }), el('span', { class: 'tlTitle', text: node.t }));
      if (node.h === 'ph') line.appendChild(el('span', { class: 'tlRule' }));
      return line;
    }
    const agent = model.agents.get(node.a);
    const who = agent ? model.agentLabel(agent) + (model.agentNamed(agent) ? ' (' + (agent.short || agent.name) + ')' : '') : agentName(model, node.a);
    const time = timeText(model, node.t0);
    const pill = model.shownPills(node)[0];
    const shown = model.title(node);
    const label = [time, who, shown, pill ? pill[0] : ''].filter(Boolean).join(', ');
    // The tooltip names the agent in full, with the first words of a subagent's task.
    const tip = who + (agent && agent.subtitle ? ' (' + agent.subtitle + ')' : '') + ': ' + shown + (node.sub ? ' · ' + node.sub : '');
    const line = el('button', { type: 'button', class: 'tl' + (node.key ? ' key' : ''), tabindex: '-1', 'data-id': node.id,
      'data-agent': agent ? agent.id : '', 'aria-label': label, title: tip });
    line.append(...this.lineParts(node));
    return line;
  }
}
