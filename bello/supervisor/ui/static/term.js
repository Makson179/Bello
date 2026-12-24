// The terminal: every action of every agent, one line each, newest at the bottom. Folded it
// shows the three latest lines; "Show all" opens it. Lines are virtualized. It follows the
// newest line unless the person scrolled up in it; then a "back to latest" control appears.
// Clicking a line selects that action: the graph scrolls to its node and the panel opens.
// A line that has just come fades in, and the view glides to it (motion.js); everything else is shown at once.

import { COLORS, PILL, el, timeText } from './fmt.js';
import { icon } from './icons.js';
import { Off, run, still } from './motion.js';
import { agentColor, agentName } from './palette.js';
import { inRows } from './view.js';
import { CHECK_KINDS, secs } from './story.js';

export const LINE_H = inRows ? 22 : 28;
const OVERSCAN = 12;
const GLIDE = 260;           // ms for the view to reach a new last line (a fast replay shortens it)
const REACH = 6;             // the view glides over this many lines, or over its own height if that is more
const FADE = 180;            // ms for a new line to come in: `.tl.in` in style.css
const isThin = (node) => node.h === 'ph' || node.h === 'gap';
// A check's last message is its answer: the check's own line stands for it (the builder marks it ``ans``).
const shown = (node) => !isThin(node) && !node.ans;

export class TerminalView {
  constructor(model, parts, handlers) {
    this.model = model;
    Object.assign(this, parts);   // root, head, body, inner, newest, search, count, latest, toggle, size
    this.handlers = handlers;
    this.lineEls = new Map();
    this.state = '';             // normal (three lines) | expanded (set by setState)
    this.follow = true;
    this.query = '';
    this.selected = '';
    this.owned = '';             // the key step whose lines are tinted
    this.cache = null;
    this.frame = 0;
    this.programmaticUntil = -Infinity;
    this.scrollOff = new Off();  // how far the view still is from the newest line while it glides there
    this.goal = 0;               // where the glide ends
    this.ownTop = 0;             // where the page itself last put the view: a scroll to anywhere else is the person's
    this.before = null;          // the lines of the last drawing, once the list has changed
    this.fadeUntil = -Infinity;  // when the last new line has come in
    this.tick = (now) => this.glide(now);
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
    for (const name of ['animationend', 'animationcancel']) this.inner.addEventListener(name, (event) => event.target.classList.remove('in'));
    // A tab nobody sees moves nothing, and shows the lines as they are when somebody looks again. The same when
    // the system asks for less motion.
    const rest = () => this.invalidate();
    document.addEventListener('visibilitychange', rest);
    if (typeof window.matchMedia === 'function') {
      const query = window.matchMedia('(prefers-reduced-motion: reduce)');
      if (query.addEventListener) query.addEventListener('change', rest);
    }
    if (typeof ResizeObserver === 'function') new ResizeObserver(() => this.schedule()).observe(this.body);
    this.latest.addEventListener('click', () => {
      this.toLatest();
      // The button goes away: the keyboard continues on the newest line.
      this.wantFocus = true;
      this.focusId = '';
      this.render();
    });
    this.size.addEventListener('click', () => this.setState(this.state === 'expanded' ? 'normal' : 'expanded'));
    this.search.addEventListener('input', () => {
      if (this.search.value && this.state !== 'expanded') this.setState('expanded');  // matches need room
      this.setQuery(this.search.value);
    });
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
    this.size.textContent = state === 'expanded' ? 'Show less' : 'Show all';
    this.size.setAttribute('aria-expanded', state === 'expanded' ? 'true' : 'false');
    this.size.title = state === 'expanded' ? 'Back to the three latest lines' : 'Every line, with room to scroll';
    if (state === 'normal') this.follow = true;
    this.handlers.onResize();
    this.schedule();
    requestAnimationFrame(() => { if (this.follow) this.toBottom(); });  // unless a line was revealed meanwhile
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
    let list = model.rows.filter(shown);
    // A running check is found by what it shows ("checking…"), not by an outcome its record may already hold.
    if (q) list = list.filter((node) => (this.checking(node) ? this.titleOf(node).toLowerCase() : model.searchText(node)).includes(q));
    const head = q ? [] : notes.start.map((text, i) => ({ id: '#note-start-' + i, note: text }));
    const tail = q ? [] : notes.end.map((text, i) => ({ id: '#note-end-' + i, note: text }));
    list = head.concat(list, tail);
    const index = new Map(list.map((node, i) => [node.id, i]));
    // What was drawn last tells a line that has just come from one that only comes into view.
    if (this.cache && !this.before) this.before = this.cache.index;
    this.cache = { key, list, index };
    return list;
  }

  // Another list (a new run, a setting, another moment): nothing in it counts as having just come, and what
  // was on its way is there.
  invalidate() {
    this.cache = null;
    this.before = null;
    if (this.scrollOff.on) this.toBottom();
    for (const entry of this.lineEls.values()) if (entry.born) { entry.born = 0; entry.el.classList.remove('in'); }
    this.fadeUntil = -Infinity;
    this.schedule();
  }

  setQuery(query) {
    this.query = query;
    this.searchIndex = null;
    this.cache = null;
    this.before = null;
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

  // The view's place at the newest line.
  end() { return Math.max(0, this.body.scrollHeight - this.body.clientHeight); }

  leave() {
    if (!this.follow || this.state === 'normal') return;
    this.follow = false;
    this.scrollOff.snap();   // the view stays where the person took it
    this.renderLatest();
  }

  onScroll() {
    const bottom = this.atBottom();
    // The view on its way to a new line is not at the bottom either: that is the page's own scroll.
    const own = Math.abs(this.body.scrollTop - this.ownTop) <= 1;
    if (this.pointerDown && !bottom && !own) this.leave();
    // Back at the newest line by hand: follow again.
    else if (!this.follow && bottom && performance.now() >= this.programmaticUntil) { this.follow = true; this.renderLatest(); }
    this.schedule();
  }

  // To the newest line: at once, or (for a line that has just come) gliding. Many lines at once are more than
  // the eye follows: the view then starts as near as it glides.
  toBottom(glide = false) {
    const now = performance.now();
    const goal = this.end();
    this.programmaticUntil = now + 120;
    if (glide && !still()) {
      const top = this.body.scrollTop;
      const from = Math.max(top, goal - Math.max(this.body.clientHeight, REACH * LINE_H));
      // a line that comes while the view is on its way gives it a new end: it goes on from where it is
      this.scrollOff.push(now, from - goal - this.scrollOff.at(now), GLIDE * (this.handlers.pace ? this.handlers.pace() : 1), 3);
      this.goal = goal;
      if (this.scrollOff.on) {
        if (from !== top) this.body.scrollTop = from;
        this.ownTop = this.body.scrollTop;
        run(this.tick);
        return;
      }
    }
    this.scrollOff.snap();
    this.goal = goal;
    this.body.scrollTop = goal;
    this.ownTop = this.body.scrollTop;
  }

  // One frame of the view's way to the newest line. A scroll the page did not make (the scrollbar, a key,
  // the wheel) ends it where it is.
  glide(now) {
    if (!this.scrollOff.on) return false;
    if (Math.abs(this.body.scrollTop - this.ownTop) > 1) { this.scrollOff.snap(); return false; }
    this.body.scrollTop = this.goal + this.scrollOff.at(now);
    this.ownTop = this.body.scrollTop;
    this.programmaticUntil = now + 120;
    return this.scrollOff.on;
  }

  // True when nothing is on its way: no drawing asked for, no glide, no line still coming in.
  settled() { return !this.frame && !this.scrollOff.on && performance.now() >= this.fadeUntil; }

  toLatest() {
    this.follow = true;
    this.renderLatest();
    this.toBottom();
    this.schedule();
  }

  renderLatest() { this.latest.hidden = this.follow || this.state === 'normal'; }

  // Show one line (a selection made on the map or in the panel); the terminal stops following.
  reveal(id) {
    this.lines();
    const index = this.cache.index.get(id);
    if (index == null) return;
    const top = index * LINE_H;
    if (top >= this.body.scrollTop && top + LINE_H <= this.body.scrollTop + this.body.clientHeight) return;
    this.follow = false;
    this.scrollOff.snap();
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
      this.scrollOff.snap();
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
    this.renderLatest();
    const total = lines.filter((node) => !node.note).length;
    const counted = total === 1 ? '1 action' : total + ' actions';
    if (this.handlers.total && this.handlers.total.textContent !== counted) this.handlers.total.textContent = counted;
    // What was not there at the last drawing has just come (nothing has on a first drawing, or when nothing may move).
    const before = this.body.clientHeight && !still() ? this.before : null;
    this.before = null;
    if (!this.body.clientHeight) { this.wasCount = lines.length; return; }
    this.inner.style.height = (lines.length * LINE_H) + 'px';
    if (this.follow) {
      const end = this.end();
      // on its way already, the view needs a word only when its end has moved
      const away = this.scrollOff.on ? Math.abs(end - this.goal) > 1 : this.body.scrollTop < end - 4;
      if (lines.length !== this.wasCount || away) this.toBottom(!!before && lines.length > this.wasCount);
    }
    this.wasCount = lines.length;
    const now = performance.now();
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
      const owned = !!(this.owned && !node.note && this.handlers.standsFor(node.id) === this.owned);
      const agent = model.agents.get(node.a);
      const stamp = [node._v || 0, model.timeMode, model.run.started || 0, this.query, this.titleOf(node),
        agent ? model.agentLabel(agent) : '', this.checking(node)].join('|');
      if (!entry || entry.stamp !== stamp) {
        const elNew = this.buildLine(node);
        // A line that has just come fades in; built again meanwhile, it goes on from where its fade was.
        let born = entry ? entry.born : (before && !before.has(node.id) ? now : 0);
        if (born && now - born < FADE) {
          elNew.classList.add('in');
          if (now > born) elNew.style.animationDelay = (born - now) + 'ms';
          this.fadeUntil = Math.max(this.fadeUntil, born + FADE + 50);
        } else born = 0;
        // A rebuilt line keeps the keyboard focus it had.
        const focused = entry && document.activeElement === entry.el;
        if (entry) entry.el.replaceWith(elNew); else this.inner.appendChild(elNew);
        if (focused) elNew.focus({ preventScroll: true });
        entry = { el: elNew, stamp, born };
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

  // A check that is still running says only that it checks (its record may already hold the outcome).
  checking(node) {
    const run = this.model.run;
    return CHECK_KINDS.has(node.k) && node.t1 == null && !run.ended && run.alive !== false && !(run.replay && run.replay.finished);
  }

  titleOf(node) {
    if (!this.checking(node)) return this.model.title(node);
    const agent = this.model.agents.get(node.a);
    return (agent ? agentName(this.model, agent.id) : 'The check') + ': checking…';
  }

  lineParts(node) {
    const model = this.model;
    const agent = model.agents.get(node.a);
    const color = agentColor(model, node.a);
    const checking = this.checking(node);
    const muted = node.muted || (agent && agent.role === 'triage') || !!node.rv;
    const iconColor = muted ? '#8C95A2' : (node.c ? (PILL[node.c] || COLORS[node.c] || color) : color);
    const parts = [
      el('span', { class: 'tlTime', text: timeText(model, node.t0) }),
      el('span', { class: 'tlAgent', style: { color }, text: agentName(model, node.a) }),
      el('span', { class: 'tlIcon', style: { color: iconColor } }, icon(node.i || node.k, 13)),
      el('span', { class: 'tlTitle' + (muted ? ' muted' : ''), text: this.titleOf(node) }),
    ];
    const pill = checking ? ['running', 'run'] : model.shownPills(node)[0];
    if (pill) parts.push(el('span', { class: 'tlPill', style: { color: PILL[pill[1]] || COLORS[pill[1]] || '#9AA3B2' }, text: pill[0] }));
    const took = !checking && node.t1 != null && node.t0 != null ? node.t1 - node.t0 : 0;
    parts.push(el('span', { class: 'tlDur', text: took >= 60 ? Math.floor(took / 60) + ' min' : took >= 1 ? secs(took) : '' }));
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
    const checking = this.checking(node);
    const pill = checking ? ['running'] : model.shownPills(node)[0];
    const shown = this.titleOf(node);
    const label = [time, who, shown, pill ? pill[0] : ''].filter(Boolean).join(', ');
    // The tooltip names the agent in full, with the first words of a subagent's task.
    const tip = who + (agent && agent.subtitle ? ' (' + agent.subtitle + ')' : '') + ': ' + shown + (node.sub ? ' · ' + node.sub : '');
    const line = el('button', { type: 'button', class: 'tl' + (node.key ? ' key' : ''), tabindex: '-1', 'data-id': node.id,
      'data-agent': agent ? agent.id : '', 'aria-label': label, title: tip });
    line.append(...this.lineParts(node));
    return line;
  }
}
