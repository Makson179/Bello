// Savings and checks: the header badge, the card it opens on hover and the full stats page with its Advanced tabs.
// Every number comes from one place, the map server's /api/stats (supervisor/ui/stats.py), so the three always agree.
//
// The badge says what the run saved so far. Hovering or focusing it opens the card, a dark panel over the graph's right
// side: what was saved, how the run did as a whole, and every role that took part. A role has a score once another role
// has checked its work; before the first check of the run the mascot naps there instead, and when a run ends with nobody
// having checked the work it holds up a paddle with a question mark. A click on either opens the page. Everything is
// built through DOM calls: the page's Content Security Policy allows no inline styles and no markup from strings.

import { el } from './fmt.js';
import { fmtDur, fmtPct, fmtT, fmtTok, fmtUsd, stackChart, svg, untip } from './charts.js';
import { spriteSvg } from './mascot.js';
import { modelText } from './palette.js';

// The map's own colours (style.css, graph.js): green is only for what was saved or fixed, red for a defect, blue for the
// coder and its subagents, grey for the checks. A hatch marks an estimate.
const CY = '#5EC8FF', GREEN = '#63DB98', RED = '#FF8E9C', GREY = '#AEB6C1';
const SRC = { models: '#8FE7B6', se: '#B4F0CD', triage: GREEN, distiller: '#3FB879', nnc: '#24875A', rework: GREEN };
const GROUP = { coder: CY, subagents: '#A8E0FF', checks: GREY };
const GHOST = '#7D8693';
const CARD_MS = 1000, PAGE_MS = 8000, BADGE_MS = 3000;   // how often the numbers are asked for again while a run moves
const REST_MS = 110;       // the pointer rests on the badge this long before the card opens: passing over it opens nothing
const WEAK = 70;           // a score under this is weak: its dial is yellow
const OPEN_MAX = 3;        // open bugs named on the card, at most
const CHART_H = 118, CHART_MIN = 56;  // px: the card's chart, and how low it goes where the card is short of room

const b = (text) => el('b', null, text);
const mono = (text, cls) => el('span', { class: 'mono' + (cls ? ' ' + cls : '') }, text);
const div = (cls, ...kids) => el('div', { class: cls }, ...kids);
const span = (cls, ...kids) => el('span', { class: cls }, ...kids);
const plural = (n, word) => n + ' ' + word + (n === 1 ? '' : 's');
// an element whose size or colour comes from the data
function styled(node, props) {
  for (const key of Object.keys(props)) {
    if (key.startsWith('--')) node.style.setProperty(key, props[key]); else node.style[key] = props[key];
  }
  return node;
}
const BUDGET_URL = 'https://github.com/Makson179/Bello#efficient-budget-less-usage-at-the-same-quality';
const usdText = (v) => '$' + (v >= 100 ? v.toFixed(0) : v >= 1 ? v.toFixed(2) : v >= 0.01 || v <= 0 ? v.toFixed(3) : v.toFixed(4));
// a time as a headline number: "42 s", "8.8 min", "1.2 h"
const fmtBrief = (sec) => sec < 60 ? Math.round(sec) + ' s' : sec < 3600 ? (sec < 600 ? (sec / 60).toFixed(1) : Math.round(sec / 60)) + ' min' : (sec / 3600).toFixed(1) + ' h';
// The kind of a number: a full dot is measured, a half dot derived, an empty dot an estimate.
const KIND = { m: 'Read from the run: usage, times, durations', d: 'Computed from measured data with a stated assumption', e: 'A counterfactual estimate with a range' };
const KIND_WORD = { m: 'measured', d: 'derived', e: 'estimate' };
function mark(kind) {
  const s = svg('svg', { class: 'evDot', width: 9, height: 9, viewBox: '0 0 10 10', 'aria-hidden': 'true' });
  if (kind === 'm') svg('circle', { cx: 5, cy: 5, r: 4.6, fill: 'currentColor' }, s);
  else {
    svg('circle', { cx: 5, cy: 5, r: 4.1, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.7 }, s);
    if (kind === 'd') svg('path', { d: 'M5 0.9 A4.1 4.1 0 0 1 5 9.1 Z', fill: 'currentColor' }, s);
  }
  return s;
}
const evTag = (kind) => el('span', { class: 'ev ' + kind, title: KIND[kind] }, mark(kind), KIND_WORD[kind]);
const EV = { m: () => evTag('m'), d: () => evTag('d'), e: () => evTag('e') };

export class Stats {
  // opts: api(path), moving(), mode() -> 'live' | 'replay' | 'recorded run', title() -> the task's short title,
  // behind() -> what the stats page covers, area -> the graph's element, cover(left) -> the card lies over the graph from
  // there on to the right (null: it is gone)
  constructor(button, opts) {
    this.o = opts;
    this.data = null;        // the latest /api/stats answer
    this.enabled = false;    // the server counts savings (connect)
    this.card = false; this.page = false; this.tab = 'overview'; this.adv = 'mech';
    this.at = -1e9; this.loading = false; this.dirty = true; this.timer = 0; this.rest = 0; this.shown = ''; this.cardKey = ''; this.pageKey = '';
    this.badge = button;
    this.wrap = el('div', { class: 'savedWrap', id: 'savedWrap' });
    button.replaceWith(this.wrap);
    button.className = 'savedBadge';
    button.removeAttribute('title');
    button.setAttribute('aria-haspopup', 'dialog');
    button.setAttribute('aria-expanded', 'false');
    this.cardEl = el('div', { class: 'savedCard', id: 'savedCard', role: 'dialog', 'aria-label': 'Savings and checks' });
    this.cardBody = div('vbody');
    this.cardEl.append(this.cardBody);
    this.wrap.append(button, this.cardEl);
    this.pageEl = null;
    this.wrap.addEventListener('mouseenter', () => { window.clearTimeout(this.rest); this.rest = window.setTimeout(() => this.openCard(), REST_MS); });
    this.wrap.addEventListener('mouseleave', () => { window.clearTimeout(this.rest); this.closeCard(); });
    // (the keyboard's focus opens the card; the focus the page itself gives back to the badge does not)
    button.addEventListener('focus', () => { if (!this.quiet && button.matches(':focus-visible')) this.openCard(); });
    button.addEventListener('blur', () => { if (!this.wrap.matches(':hover')) this.closeCard(); });
    button.addEventListener('click', () => this.openPage());
    this.cardEl.addEventListener('click', () => this.openPage());
    // the card is as tall as the graph it covers, also when the window or the terminal under it changes
    if (opts.area && typeof ResizeObserver === 'function') new ResizeObserver(() => { if (this.card) { this.cardKey = ''; this.renderCard(); } }).observe(opts.area);
    this.renderBadge();
  }

  // ---- the numbers ----
  connect(enabled) {
    this.enabled = !!enabled;
    if (this.enabled) this.load();
  }

  // Called with every change of the map and every tick of the header's clock.
  tick(changed) {
    if (!this.enabled) return;
    if (changed) this.dirty = true;
    if (!this.dirty && !this.o.moving()) return;
    const left = (this.card ? CARD_MS : this.page ? PAGE_MS : BADGE_MS) - (performance.now() - this.at);
    if (this.loading || left > 0) {
      // too soon after the last answer: the latest change is still asked about, once the wait is over (a replay's
      // last update, a run's end: nothing else would come to ask again)
      if (!this.timer) this.timer = window.setTimeout(() => { this.timer = 0; this.tick(false); }, Math.max(50, left));
      return;
    }
    this.load();
  }

  load() {
    if (!this.enabled || this.loading) return;
    this.loading = true;
    this.at = performance.now();
    const asked = this.dirty;
    const full = this.page;  // the page's answer carries the request ledger
    this.dirty = false;
    this.o.api('/api/stats' + (full ? '?ledger=1' : '')).then((data) => {
      this.data = data;
      this.loading = false;
      this.render();
      // the page opened while numbers asked for the badge were on their way: its ledger is asked for at once, not at
      // the page's next refresh (seconds later)
      if (this.page && !full) { this.dirty = true; this.load(); }
      else if (this.dirty) this.tick(false);
    }).catch(() => { this.loading = false; this.dirty = this.dirty || asked; });
  }

  render() {
    this.renderBadge();  // (its width is fixed in stats.css: the header's stages never move for a number)
    if (this.card) this.renderCard();
    if (this.page) this.renderPage(false);
  }

  recorded() { return !!(this.data && this.data.recorded); }
  // the confirmed problems of the run (a claim the findings checker rejected is not one)
  bugs() { return this.recorded() ? this.data.early.rows.filter((r) => r.kind !== 'false') : []; }
  // What the screens show in dollars (the server's unit); tokens, weighted by price, where a model's price is not known.
  money(v) { return this.data && this.data.unit ? usdText(v * this.data.unit) : fmtTok(v); }
  // What there is to show: 'start' before the first check, 'score' after it, 'judge' when the run ended without one.
  look() {
    const p = this.data && this.data.perf;
    return !p ? 'start' : p.checked ? 'score' : this.data.ended ? 'judge' : p.awake ? 'score' : 'start';
  }
  asof() { return 'as of ' + fmtT(this.data ? this.data.now : 0) + ' · ' + this.o.mode(); }

  // ---- the badge: [sparkline]  Saved  $0.172  −33% / 2 bugs caught ----
  // Before the first check there is no number yet: the saving is a share of very little then, and jumps.
  renderBadge() {
    const d = this.data, ok = this.recorded() && this.look() !== 'start';
    const saved = ok ? this.money(d.saved.weighted) : '–';
    const under = ok ? plural(d.early.caught, 'bug') + ' caught' : !d ? '' : this.look() === 'start' && !d.ended ? 'no checks yet' : 'not recorded by this Bello';
    const pts = ok ? d.curve.map((p) => [p[0], p[2] - p[1]]) : [];
    const key = JSON.stringify([ok, saved, ok ? fmtPct(d.saved.pct) : '', under, pts.length, d && d.now]);
    if (key === this.shown) return false;
    this.shown = key;
    const w = 46, h = 20, max = Math.max(1, ...pts.map((p) => p[1])), end = Math.max(1, d ? d.now : 1);
    const at = (t, v) => `${((Math.min(t, end) / end) * w).toFixed(1)},${(h - (v / max) * (h - 3) - 1.5).toFixed(1)}`;
    const line = svg('svg', { class: 'nb-spark', width: w, height: h, viewBox: `0 0 ${w} ${h}`, 'aria-hidden': 'true' });
    const points = [at(0, 0), ...pts.map((p) => at(p[0], p[1])), at(end, pts.length ? pts[pts.length - 1][1] : 0)].join(' ');
    svg('polyline', { points, fill: 'none', stroke: ok ? GREEN : GHOST, 'stroke-width': 1.6 }, line);
    const value = span('nb-v', span('nb-word', 'Saved'), mono(saved, 'nb-num'));
    if (ok && d.saved.weighted > 0) value.appendChild(el('em', { class: 'mono' }, '−' + fmtPct(d.saved.pct)));
    this.badge.replaceChildren(span('nb nb-row', line, span('nb-col', value, span('nb-s', under))));
    this.badge.setAttribute('aria-label', ok
      ? `Saved ${saved}${d.unit ? '' : ' price-weighted tokens'}, ${fmtPct(d.saved.pct)} of what the run would have cost without Bello. ${plural(d.early.caught, 'bug')} caught. Open the stats.`
      : `Savings and checks: ${under || 'nothing yet'}. Open the stats.`);
    return true;
  }

  // ---- the card ----
  openCard() {
    if (this.card || this.page) return;
    this.card = true;
    this.cardKey = '';
    this.wrap.classList.add('open');
    this.badge.setAttribute('aria-expanded', 'true');
    this.renderCard();
    if (this.o.cover) this.o.cover(document.documentElement.clientWidth - this.cardEl.offsetWidth);
    if (performance.now() - this.at >= CARD_MS) this.load();
  }

  closeCard() {
    if (!this.card) return false;
    this.card = false;
    this.wrap.classList.remove('open');
    this.badge.setAttribute('aria-expanded', 'false');
    if (this.o.cover) this.o.cover(null);
    return true;
  }

  renderCard() {
    const d = this.data, look = this.look(), p = d && d.perf;
    const key = d ? JSON.stringify([d.now, d.ended, d.saved, p, this.o.mode()]) : 'none';
    if (key === this.cardKey) return;
    this.cardKey = key;
    const card = div('nv-card' + (look === 'score' && p.open.length ? ' alarm' : ''));
    card.appendChild(div('nv-head', div('', div('nv-title', 'Savings and checks'), div('nv-asof mono', this.asof())), span('nv-open', 'Open stats →')));
    const chart = look !== 'start' && this.recorded() ? div('q-chart') : null;
    if (chart) card.appendChild(this.savedTile(chart));
    if (d && !p) card.appendChild(this.scene('nap', 'An older map server is running', 'Restart the run map to see the numbers.'));
    else if (look === 'start') card.appendChild(this.scene('nap', 'Nothing here yet, folks', 'Wake me up after the first check.'));
    else if (look === 'judge') card.appendChild(this.scene('judge', 'No judges, no score', 'Add a review to the next run.'));
    else card.append(this.overallTile(p), div('q-roles', ...p.roles.map((r) => this.roleTile(r))));
    const top = this.cardBody.firstChild ? this.cardBody.firstChild.scrollTop : 0;
    this.cardBody.replaceChildren(card);
    this.fitCard(card, chart);
    card.scrollTop = top;
  }

  // The card fills the graph's height; what it says may need more, so its chart gives way first, then the card goes on
  // down over the terminal. Where even the window is too low for it, three roles stand in one row, and only then it
  // scrolls. The light stands behind the run's score.
  fitCard(card, chart) {
    const tall = this.o.area ? this.o.area.clientHeight + 1 : 0;  // (and the header's line, which the card covers)
    card.style.setProperty('--dock-h', tall + 'px');
    if (chart) {
      this.runChart(chart, CHART_H);
      const over = card.scrollHeight - tall;
      if (tall && over > 0) this.runChart(chart, Math.max(CHART_MIN, CHART_H - over));
    }
    if (card.scrollHeight > card.clientHeight + 1 && card.querySelectorAll('.q-roles > *').length === 3) card.classList.add('tight');
    const lit = card.querySelector('.q-all, .q-scene');
    if (lit) card.style.setProperty('--glow-y', Math.round(lit.offsetTop + lit.offsetHeight / 2) + 'px');
  }

  // Nothing to show but the mascot and a word from it.
  scene(pose, title, sub) {
    const pic = spriteSvg(pose, pose === 'nap' ? 5 : 4, 1, undefined, pose === 'nap');
    return div('q-scene', pic, div('q-scene-t', title), div('q-scene-s', sub));
  }

  savedTile(chart) {
    const d = this.data, s = d.saved, mixed = s.sources.some((x) => x.id === 'models');
    return div('q-t q-wide', div('q-l', span('', 'Saved'), span('q-tag', mixed ? 'against all on ' + modelText(d.mix.ref) : 'against the run without Bello')),
      div('q-saved', mono('−' + fmtPct(s.pct, 1), 'q-pct'), span('q-sum', mono(this.money(s.weighted)), el('small', null, d.unit ? 'API' : 'tokens'))), chart);
  }

  // What the run had cost by each moment, and what it would have cost: the gap is what was saved. Its stretches are named
  // under it where the name fits.
  runChart(host, tall) {
    const d = this.data, W = host.clientWidth || 491, PW = W - 96, B = tall, T = 10, H = B + 21;
    const now = Math.max(1, d.now), paid = d.spent.weighted, base = Math.max(1e-9, d.saved.baseline);
    const X = (t) => (Math.min(t, now) / now) * PW, Y = (v) => B - (v / base) * (B - T);
    const root = svg('svg', { width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: 'img',
      'aria-label': `What the run had cost by each moment: ${this.money(paid)} ${d.unit ? 'paid' : 'used'}, ${this.money(base)} without savings` });
    d.stages.forEach((stage, i) => {
      const a = X(stage.t), z = i + 1 < d.stages.length ? X(d.stages[i + 1].t) : PW;
      if (i % 2 === 0) svg('rect', { x: a, y: 0, width: Math.max(0, z - a), height: B, class: 'c-band' }, root);
      if (z - a > stage.name.length * 5.6 + 3) svg('text', { x: (a + z) / 2, y: B + 16, 'text-anchor': 'middle', class: 'c-name' }, root, stage.name);
    });
    // a step at every moment something was paid or saved
    const steps = (k) => { let at = 0; const out = [[0, 0]]; for (const p of d.curve) { out.push([p[0], at], [p[0], p[k]]); at = p[k]; } out.push([now, at]); return out; };
    const str = (pts) => pts.map(([t, v]) => `${X(t).toFixed(1)},${Y(v).toFixed(1)}`).join(' ');
    const low = steps(1), high = steps(2);
    svg('polygon', { points: `${str(low)} ${PW},${B} 0,${B}`, class: 'c-paid' }, root);
    svg('polygon', { points: `${str(high)} ${str(low.slice().reverse())}`, class: 'c-gap' }, root);
    svg('polyline', { points: str(high), class: 'c-high' }, root);
    svg('polyline', { points: str(low), class: 'c-low' }, root);
    svg('path', { d: `M0 ${B + 0.5} H${PW}`, class: 'c-axis' }, root);
    const label = (y, value, word, cls) => { svg('text', { x: PW + 8, y, class: cls }, root, value); svg('text', { x: PW + 8, y: y + 14, class: 'c-name' }, root, word); };
    const top = Y(base) + 5;
    label(top, this.money(base), 'without savings', 'c-v high');
    label(Math.min(B + 5, Math.max(Y(paid) + 5, top + 32)), this.money(paid), d.unit ? 'paid' : 'used', 'c-v low');
    host.replaceChildren(root);
  }

  // A dial of small pieces, as many lit as the score: white, or yellow where the score is weak. The run's own has a needle.
  dial(score, name, big) {
    const [w, h, R, thick, count] = big ? [160, 82, 66, 6, 24] : [112, 58, 48, 5, 18];
    const cx = w / 2, cy = h - (big ? 7 : 4), pitch = 100 / count, gap = (3 / (Math.PI * R)) * 100, lit = Math.round((score / 100) * count);
    const at = (v, r) => { const a = Math.PI * (1 - v / 100); return (cx + r * Math.cos(a)).toFixed(2) + ' ' + (cy - r * Math.sin(a)).toFixed(2); };
    const root = svg('svg', { width: w, height: h, viewBox: `0 0 ${w} ${h}`, role: 'img', class: 'q-dial' + (score < WEAK ? ' weak' : ''), 'aria-label': `${name}: ${score} of 100` });
    for (let i = 0; i < count; i++) {
      svg('path', { d: `M${at(i * pitch + gap / 2, R)} A${R} ${R} 0 0 1 ${at((i + 1) * pitch - gap / 2, R)}`, 'stroke-width': thick, class: i < lit ? 'on' : '' }, root);
    }
    if (big) {
      svg('path', { d: `M${at(score + 50, 2.6)} L${at(score, R - 14)} L${at(score - 50, 2.6)} Z`, class: 'q-needle' }, root);
      svg('circle', { cx, cy, r: 4.5, class: 'q-needle' }, root);
    } else svg('text', { x: cx, y: cy - 2, 'text-anchor': 'middle', class: 'q-n' }, root, String(score));
    return root;
  }

  overallTile(p) {
    const ended = this.data.ended, n = p.open.length, fixed = p.fixed, reviewer = p.roles.find((r) => r.id === 'reviewer');
    const note = div('q-c');
    if (n) {
      note.append(el('b', { class: 'q-red' }, plural(n, 'bug') + ' open'), ended ? ', never fixed' : p.doing === 'review' ? ', the review is checking the work'
        : p.doing === 'adversary' ? ', the adversary is testing the work' : ', the coder is fixing ' + (n === 1 ? 'it' : 'them'));
    } else if (ended) {
      if (fixed) note.append(b(String(fixed)), (fixed === 1 ? ' bug' : ' bugs') + ' caught and fixed before handoff'); else note.append('the checks found no bugs');
    } else if (p.doing === 'adversary') note.append((reviewer && reviewer.decision === 'accept' ? 'passed the review, ' : '') + 'the adversary is testing it');
    else if (p.doing === 'review') note.append('the review is checking the work');
    else if (reviewer && reviewer.decision === 'accept') note.append('passed the review');
    else note.append(plural(fixed, 'bug') + ' caught and fixed on the way');
    const tile = div('q-t q-all', div('q-l', ended ? 'Overall performance' : 'Overall so far'),
      p.score != null ? this.dial(p.score, 'Overall performance', true) : null,
      p.score != null ? div('q-big mono', String(p.score)) : div('q-word', 'No score yet'), note);
    if (n) {
      const list = div('q-open');
      for (const title of p.open.slice(0, OPEN_MAX)) list.appendChild(el('div', { title }, span('', title.replace(/\.$/, ''))));
      if (n > OPEN_MAX) list.appendChild(div('q-rest', `and ${n - OPEN_MAX} more`));
      tile.appendChild(list);
    }
    return tile;
  }

  // One role: its score and the one thing behind it, or what it is doing while nobody has checked its work.
  roleTile(r) {
    const ended = this.data.ended, p = this.data.perf, known = r.score != null;
    let word = '', note = '', hint = '';
    if (r.id === 'coder') {
      word = p.doing === 'coder' ? 'Coding' : 'Waiting';
      note = !known ? 'scored after the review' : r.bugs ? r.bugs + ' missed, caught later' : ended ? 'nothing missed' : 'nothing missed so far';
      hint = [[r.again, 'sent back again'], [r.restarts, 'restarted'], [r.denied, 'denied commands']].filter((x) => x[0]).map((x) => x[1] + ': ' + x[0]).join(', ');
    } else if (r.id === 'supervisor') {
      word = r.stopped ? 'Stepped in' : 'On watch';
      note = !known ? (ended ? 'nobody reviewed the work after it' : 'scored after the review') : r.slipped ? plural(r.slipped, 'bug') + ' slipped past it'
        : r.stopped ? 'stepped in ' + (r.stopped === 1 ? 'once' : r.stopped + ' times') : plural(r.passed, 'step') + ' checked';
    } else if (r.id === 'reviewer') {
      word = !r.decision ? 'Reviewing' : r.decision === 'accept' ? 'Accepted' : 'Sent it back';
      note = known ? (r.slipped ? plural(r.slipped, 'bug') + ' slipped past it' : 'nothing slipped past it') : r.since != null ? 'since ' + fmtT(r.since)
        : ended ? 'nobody checked the review' : p.doing === 'adversary' ? 'scored after the adversary' : 'nobody has checked it yet';
    } else {
      word = r.since != null ? 'Looking for bugs' : r.done ? 'Found nothing' : 'Claims sent';
      note = known ? `${r.kept} of ${r.claims} claims confirmed` : r.since != null ? 'since ' + fmtT(r.since) : r.done ? 'no claims to confirm' : ended ? 'nobody checked them' : 'they are being checked';
    }
    return el('div', { class: 'q-t', title: hint || null }, div('q-l', r.label), known ? this.dial(r.score, r.label, false) : div('q-word', word), div('q-c', note));
  }

  // ---- the page ----
  openPage() {
    if (this.page) return;
    this.closeCard();
    this.page = true;
    untip();
    if (!this.pageEl) this.buildPage();
    this.pageEl.hidden = false;
    for (const node of this.o.behind()) node.inert = true;
    this.pageKey = '';
    this.renderPage(true);
    this.pageEl.querySelector('.back').focus({ preventScroll: true });
    this.dirty = true;
    this.load();
  }

  closePage() {
    if (!this.page) return false;
    this.page = false;
    untip();
    this.pageEl.hidden = true;
    for (const node of this.o.behind()) node.inert = false;
    this.quiet = true;
    this.badge.focus({ preventScroll: true });
    this.quiet = false;
    return true;
  }

  // Esc closes the page, or the card (app.js closeTopmost).
  escape() { return this.closePage() || this.closeCard(); }

  buildPage() {
    const tabs = el('div', { class: 'sp-tabs', role: 'tablist' });
    for (const [key, label] of [['overview', 'Overview'], ['advanced', 'Advanced stats']]) {
      tabs.appendChild(el('button', { type: 'button', role: 'tab', 'data-tab': key, onclick: () => this.setTab(key) }, label));
    }
    this.pageAsof = div('sp-asof mono');
    this.pageBody = div('sp-body');
    this.pageEl = el('div', { class: 'statsPage', id: 'statsPage', role: 'dialog', 'aria-label': 'Savings and checks', hidden: true },
      el('header', { class: 'sp-head' },
        el('button', { type: 'button', class: 'back', onclick: () => this.closePage() }, '← Back to run'),
        div('sp-title', el('h2', null, 'Savings and checks'), this.pageAsof),
        tabs),
      this.pageBody);
    document.body.appendChild(this.pageEl);
  }

  setTab(tab) { this.tab = tab; this.renderPage(true); this.pageEl.scrollTop = 0; }

  renderPage(force) {
    if (!this.page) return;
    const d = this.data;
    const key = d ? JSON.stringify([d.now, d.spent.requests, this.tab, this.adv, !!d.ledger]) : 'none';
    if (!force && (key === this.pageKey || this.pageEl.querySelector('.chart:hover, .bug-track:hover'))) return;  // a chart or a card being read stays as it is
    this.pageKey = key;
    this.pageAsof.textContent = [this.o.title(), this.asof()].filter(Boolean).join(' · ');
    for (const tab of this.pageEl.querySelectorAll('.sp-tabs button')) {
      const on = tab.dataset.tab === this.tab;
      tab.classList.toggle('on', on);
      tab.setAttribute('aria-selected', on ? 'true' : 'false');
    }
    const top = this.pageEl.scrollTop;
    untip();
    if (!this.recorded()) {
      const unknown = d && d.unknownUsage ? d.unknownUsage.turns : 0;
      this.pageBody.replaceChildren(div('card', el('p', { class: 'note' }, unknown
        ? `The engine of this run reported no token usage for ${plural(unknown, 'turn')}, so savings and checks cannot be counted for them.`
        : d
        ? 'This run was recorded by an older Bello: it kept no per-request usage, so savings and checks cannot be counted for it.'
        : 'Waiting for the first numbers of the run…')));
    } else if (this.tab === 'overview') this.renderOverview();
    else this.renderAdvanced();
    this.pageEl.scrollTop = top;
  }

  section(title, ev, why, ...body) {
    return div('card', el('h3', null, span('', title), ev || null), why ? el('p', { class: 'why' }, why) : null, ...body);
  }

  // A number with light around it: the words that lead to it, the number, and one line under it. The light is green
  // where something was saved or fixed, plain for a count, and faint where the number is zero.
  lit(tone, kind, lead, big, sub, why) {
    const size = big.length > 7 ? ' n8' : big.length > 5 ? ' n6' : '';
    return el('div', { class: 'lit ' + tone, title: why },
      el('span', { class: 'lit-lead', title: KIND_WORD[kind] + ': ' + KIND[kind] }, mark(kind), lead),
      div('lit-num' + size, div('glow'), big),
      div('lit-sub', ...[].concat(sub)));
  }

  // A section under one number with light around it: the sentence the number stands in, and the chart it sums up.
  glowing(name, tone, lead, big, sub, ...body) {
    return el('section', { class: 'glowSec ' + tone, 'data-sec': name },
      el('h3', { class: 'gl-title' }, span('gl-lead', lead), span('gl-num', div('glow'), big), span('gl-sub', sub)), ...body);
  }

  renderOverview() {
    const d = this.data, e = d.early, t = d.time;
    const $ = (v) => this.money(v), ref = modelText(d.mix.ref), mixed = d.saved.sources.some((x) => x.id === 'models');
    const heroes = div('hero',
      this.lit(d.saved.weighted > 0 ? 'green' : 'dim', 'd', 'This run saved', $(d.saved.weighted), [b('−' + fmtPct(d.saved.pct, 1)), ' of what it would have ' + (d.unit ? 'cost' : 'used')],
        'What this run would have cost ' + (mixed ? `with every role on ${ref} and ` : '') + 'without Bello\'s savers, minus what it cost.'),
      d.unit ? this.lit('plain', 'd', 'It spent', $(d.spent.weighted), 'at API list prices' + (d.spent.usd != null ? ' · the engine reported ' + fmtUsd(d.spent.usd) : ''),
        'Every request of the run at its own model\'s API list price.')
        : this.lit('plain', 'm', 'It spent', $(d.spent.weighted), 'price-weighted tokens' + (d.spent.usd != null ? ' ≈ ' + fmtUsd(d.spent.usd) : ''),
          'Price-weighted tokens: a cache read counts 0.1, a cache write 1.25, output 5.'),
      this.lit(e.caught ? 'green' : 'dim', 'e', 'The checks caught', String(e.caught), (e.caught === 1 ? 'bug' : 'bugs') + ' before handoff',
        'Confirmed problems found before handoff. What fixing them later would have cost is an estimate.'),
      this.lit(t.saved > 0 ? 'green' : 'dim', 'd', 'Smart Execution saved', fmtBrief(t.saved), 'of wall time',
        'Wall time saved by running tools side by side and by holding long waits without model calls.'));
    const savers = div('chart'), roles = div('chart');

    // what every saver could save together: what the run saved, and what the switched-off ones would have added
    const more = d.potential.reduce((a, p) => a + p.weighted, 0), reach = d.saved.weighted + more, without = d.saved.baseline + more;
    const bands = this.roleBands();
    const body = [heroes,
      this.gallery(),
      this.glowing('savers', reach > 0 ? 'green' : 'dim', 'You can save up to', fmtPct(without ? reach / without : 0, 1),
        `with every saver switched on · ${$(reach)} of the ${$(without)} this run would have ${d.unit ? 'cost' : 'used'}`,
        savers, div('legendGrid', ...this.savers().map((x) => this.saverItem(x)))),
      this.glowing('roles', 'plain', 'The checks took', fmtPct(d.spent.weighted ? d.checks.weighted / d.spent.weighted : 0),
        `of the ${$(d.spent.weighted)} this run spent` + (e.caught ? ` · the price of the ${plural(e.caught, 'bug')} caught before handoff` : ''),
        roles, div('legendGrid', ...bands.map((x) => this.roleItem(x))))];
    const unknown = d.unknownUsage ? d.unknownUsage.turns : 0;
    if (unknown) body.splice(1, 0, div('card', el('p', { class: 'note' },
      `These numbers leave out ${plural(unknown, 'turn')} whose engine reported no token usage; nothing is estimated for them.`)));
    const was = this.pageBody.querySelector('.bug-track'), left = was ? was.scrollLeft : 0;
    this.pageBody.replaceChildren(...body);
    const row = this.pageBody.querySelector('.bug-track');
    if (left && row) row.scrollLeft = left;  // (a run that moves draws the page again: the row of cards stays where it was scrolled to)

    // the charts are sized by their boxes, so they are drawn once those are in the page
    const times = [0].concat(d.series.map((p) => p.t)), tMax = Math.max(d.now, 60);
    // (the moments of the run: the coder says the work is ready, and a check finds something)
    const moments = d.markers.map((mk, i) => ({ t: mk.t, label: i ? 'Ready again' : 'Coder says ready', color: CY }));
    const found = new Map();
    for (const r of this.bugs()) {
      const at = found.get(r.by + r.t) || { t: r.t, by: r.by, n: 0 };
      at.n++;
      found.set(r.by + r.t, at);
    }
    for (const at of found.values()) {
      moments.push({ t: at.t, color: RED, label: at.by === 'adversary' ? 'Adversary finds ' + plural(at.n, 'bug') : at.by === 'reviewer' ? 'Review sends the work back' : 'Supervisor steps in' });
    }

    // the savers: what each has saved so far, the estimate on top and hatched
    const counted = d.series.some((p) => p.saved);
    const saverBands = (counted ? d.saved.sources : [{ id: 'all', label: 'Saved', v: d.saved.weighted, kind: 'derived' }]).map((x) => {
      const est = x.kind === 'estimate';
      return { name: x.label, color: SRC[x.id] || GREEN, kind: est ? 'hatch' : '', halo: '#14231C',
        values: [0].concat(d.series.map((p) => counted ? (p.saved[x.id] || 0) : p.cumBaseline - p.cumActual)),
        text: x.label + (est ? ' ≈ ' : ' ') + $(x.v), sub: est ? `an estimate, between ${$(x.lo)} and ${$(x.hi)}` : '' };
    }).filter((band) => band.values.some((v) => v > 0));
    stackChart(savers, saverBands, { times, tMax, height: 340, look: 'light', glow: GREEN, markers: moments, fmt: $, unit: d.unit || 1, title: (d.unit ? 'Saved' : 'Tokens saved') + ' so far, by saver',
      total: [$(d.saved.weighted), 'saved'],
      label: `${d.unit ? 'Saved' : 'Tokens saved'} over the run, by saver: ${d.saved.sources.filter((x) => x.v > 0).map((x) => x.label + ' ' + $(x.v)).join(', ') || 'nothing yet'}. ${$(d.saved.weighted)} in all.` });

    // the spend: every role's running total, the coder at the foot
    const sum = {};
    const spendBands = bands.map((x) => ({ name: x.label, color: x.color, values: [0], text: x.label, halo: '#0E1013' }));
    for (const p of d.series) {
      bands.forEach((x, i) => { sum[x.id] = (sum[x.id] || 0) + x.of(p); spendBands[i].values.push(sum[x.id]); });
    }
    stackChart(roles, spendBands, { times, tMax, height: 340, look: 'light', glow: '#F2F4F7', markers: moments, fmt: $, unit: d.unit || 1,
      title: d.unit ? 'Spent so far, by role, at API list prices' : 'Price-weighted tokens spent so far, by role', total: [$(d.spent.weighted), 'spent'],
      label: 'Spend over the run, stacked by role: ' + bands.map((x) => x.label + ' ' + $(x.weighted)).join(', ') + '.' });
  }

  table(head, rows, empty) {
    const t = el('table', { class: 't' });
    t.appendChild(el('tr', null, ...head.map((cell) => el('th', { class: typeof cell === 'string' ? '' : 'num' }, typeof cell === 'string' ? cell : cell[0]))));
    for (const row of rows) {
      t.appendChild(el('tr', null, ...row.map((cell, i) => {
        const td = el('td', { class: typeof head[i] === 'string' ? '' : 'num' });
        td.append(...(Array.isArray(cell) ? cell : [cell]).filter((x) => x != null));
        return td;
      })));
    }
    if (!rows.length) t.appendChild(el('tr', null, el('td', { colspan: head.length }, empty || 'Nothing yet.')));
    return t;
  }

  // ---- Caught early: a card per bug, in a row that scrolls sideways once there are more than three ----
  // Up to three cards share the row; four to six stand in one row that scrolls; from seven on they are smaller and
  // stand in two rows. A swipe scrolls it, and so do the arrows and a drag with the mouse.
  gallery() {
    const d = this.data, bugs = this.bugs(), n = bugs.length;
    const fixed = bugs.filter((r) => r.outcome === 'fixed').length, falseN = d.early.falseFiltered;
    const blocked = d.blocked.map((x) => x.title + ' (blocked at ' + fmtT(x.t) + ')').join('; ');
    const summary = (n ? [plural(n, 'bug') + ' found before handoff', fixed === n ? 'all fixed' : fixed + ' fixed, ' + (n - fixed) + ' being fixed'] : ['The checks have found nothing so far'])
      .concat(falseN ? [plural(falseN, 'false alarm') + ' filtered'] : []).join(' · ');
    const two = n >= 7, per = n <= 3 ? n : two ? 4.25 : 3.3, scrolls = n > 3;
    const track = el('div', { class: 'bug-track' + (two ? ' two' : '') + (scrolls ? ' drag' : ''), tabindex: scrolls ? '0' : null, role: 'list', 'aria-label': 'Bugs caught early' });
    styled(track, { '--col': n <= 1 ? 'min(720px, 100%)' : n <= 3 ? `calc((100% - ${(n - 1) * 12}px) / ${n})` : `calc((100% - ${Math.floor(per) * 12}px) / ${per})` });
    const max = Math.max(1, ...bugs.map((r) => r.high || 0));
    for (const r of bugs) track.appendChild(this.bugCard(r, bugs, max));
    const head = div('sec-head', div('', el('h3', null, 'Caught early'), el('p', { class: 'sec-sub' }, summary)));
    if (scrolls) {
      const page = (dir) => track.scrollBy({ left: dir * track.clientWidth * 0.9, behavior: 'smooth' });
      const arrow = (label, dir, path) => {
        const icon = svg('svg', { width: 16, height: 16, viewBox: '0 0 16 16', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.6, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' });
        svg('path', { d: path }, icon);
        return el('button', { type: 'button', 'aria-label': label, onclick: () => page(dir) }, icon);
      };
      head.appendChild(div('bug-nav', arrow('Previous bugs', -1, 'M10 3 5 8l5 5'), arrow('Next bugs', 1, 'm6 3 5 5-5 5')));
      // a drag with the mouse scrolls the row, as a swipe does on a touch screen
      let drag = null;
      track.addEventListener('pointerdown', (ev) => { if (ev.pointerType === 'mouse' && ev.button === 0) drag = { x: ev.clientX, left: track.scrollLeft }; });
      track.addEventListener('pointermove', (ev) => {
        if (!drag || Math.abs(ev.clientX - drag.x) < 4) return;
        track.classList.add('dragging');
        track.scrollLeft = drag.left - (ev.clientX - drag.x);
      });
      const drop = () => { drag = null; track.classList.remove('dragging'); };
      track.addEventListener('pointerup', drop);
      track.addEventListener('pointerleave', drop);
    }
    return el('section', { class: 'sec', 'data-sec': 'caught' }, head, n ? track : null,
      blocked ? el('p', { class: 'note' }, 'Also: ' + blocked + '.') : null);
  }

  bugCard(r, bugs, max) {
    // the checker's report says of each finding what causes it, what was seen and why it matters
    const NAMES = { cause: 'Cause', observed: 'Seen', 'why it matters': 'Risk' };
    const known = Object.keys(NAMES).map((key) => (r.points || []).find((p) => p[0].toLowerCase() === key)).filter(Boolean);
    const points = div('bug-points');
    const sentence = (text) => text.charAt(0).toUpperCase() + text.slice(1);
    for (const p of known) points.appendChild(div('bug-point', span('k', NAMES[p[0].toLowerCase()]), span('t', sentence(p[1]))));
    if (!known.length) {
      for (const text of (r.points || []).slice(0, 3).map((p) => p[0] + ': ' + p[1]).concat(r.points && r.points.length ? [] : r.note ? [r.note] : [])) {
        points.appendChild(div('bug-point bare', span('t', text)));
      }
    }
    const foot = div('bug-footIn', el('span', { class: 'bug-state ' + r.outcome }, el('i'),
      r.outcome === 'fixed' ? 'Fixed' + (r.fixedAt != null ? ' ' + fmtT(r.fixedAt) : '') : 'Being fixed'));
    if (r.high > 0) {
      foot.append(el('span', { class: 'bug-range', role: 'img', 'aria-label': `Avoided if found later: ${this.money(r.low)} to ${this.money(r.high)}`, title: this.money(r.low) + '–' + this.money(r.high) },
        styled(span('r'), { left: (r.low / max) * 100 + '%', width: Math.max(1, ((r.high - r.low) / max) * 100) + '%' }), styled(span('m'), { left: (r.mid / max) * 100 + '%' })),
        span('bug-later', '≈ ' + this.money(r.mid) + ' avoided'));
    } else {
      // (the findings of one report share one cold restart: it is counted at the first of them)
      const first = bugs.find((x) => x !== r && x.by === r.by && x.t === r.t && x.high > 0);
      if (first) foot.append(span('bug-later quiet', 'one restart with ' + first.id));
    }
    return el('article', { class: 'bug', role: 'listitem' },
      div('bug-top', span('bug-id', r.id), span('bug-by', r.byLabel), span('bug-at', fmtT(r.t))),
      el('h4', null, r.title.replace(/\.$/, '')), points, div('bug-foot', foot));
  }

  // ---- the savers under their chart: what is on, what it saved on this run, and the switched-off ones ----
  savers() {
    const d = this.data, out = [];
    const add = (name, on, value, note, more) => out.push(Object.assign({ name, on, value, note }, more));
    const amount = (v) => v > 0 ? this.money(v) : d.unit ? '$0' : '0';  // (a saver that is on and saved nothing says so plainly)
    add('Review, adversary and supervisor', true, '≈ ' + this.money(d.early.mid), `Found ${plural(d.early.caught, 'bug')} before handoff; the checks cost ${this.money(d.checks.weighted)}.`, { color: SRC.rework, hatch: true });
    if (d.triage.on) add('Cheap triage', true, amount(d.triage.weighted), `${d.triage.noops} of ${d.triage.calls} supervisor wakes needed no full review.`, { color: SRC.triage });
    else add('Cheap triage', false, 'not counted', 'Off for this run: every wake went to the full runtime supervisor.');
    if (d.se.on) {
      add('Smart Execution', true, amount(d.se.weighted), d.se.longWaits || d.se.batches ? 'Runs independent tools in parallel and waits for long commands without model calls.'
        : 'No long command or subagent wait in this run.', { color: SRC.se });
    } else add('Smart Execution', false, 'not counted', 'Off for this run: every wait for a long command was a model call, and those calls are in the spend.', { cmd: 'bello --async-tools' });
    if (d.mix.budget) {
      add('Model mix · Efficient Budget', true, '66.3% in tests', ['Every role runs on GPT-5.6 Luna. In Bello\'s tests, not on this run, this setup used 66.3% less of the weekly Codex limit than raw GPT-5.6 Sol XHigh at the same quality. ',
        el('a', { href: BUDGET_URL, target: '_blank', rel: 'noreferrer' }, 'The measurement')], { color: GREY });
    } else if (d.mix.shown) {
      const models = d.saved.sources.find((x) => x.id === 'models');
      add('Cheaper models', true, this.money(models ? models.v : 0), `The same requests with every role on ${modelText(d.mix.ref)}, the dearest model of this run, would have cost more. It compares prices, not results.`,
        { color: SRC.models });
    }
    if (d.distiller.on) add('Log distiller', true, amount(d.distiller.weighted), 'Shortens tool output before the coder and its subagents read it.', { color: SRC.distiller });
    if (d.nnc.on) add('No Need For Context', true, amount(d.nnc.weighted), 'Summarizes older history once the context passes the threshold.', { color: SRC.nnc });
    const p = d.potential.find((x) => x.id === 'distiller');
    if (p) add(p.label, false, p.shown ? '≈ ' + this.money(p.weighted) : '< 3%', p.quality, { cmd: p.how });
    return out;
  }

  saverItem(x) {
    return el('div', { class: 'saver ' + (x.on ? 'on' : 'off'), title: x.title },
      div('saver-top', styled(el('i', { class: x.on ? (x.hatch ? 'hatch' : '') : 'none' }), { '--c': x.color || GREEN }), span('saver-name', x.name), span('saver-state', x.on ? 'on' : 'off')),
      div('saver-value', x.value), div('saver-note', ...[].concat(x.note)), x.cmd ? el('code', null, x.cmd) : null);
  }

  // The bands of the spend chart, from its foot: the coder, its subagents as one, then every check from the dearest.
  roleBands() {
    const d = this.data, GREYS = ['#C9CED6', '#98A1AD', '#6F7885', '#505865', '#383F49', '#2B3038'];
    let grey = 0;
    // (a map server older than this page's files names no bands: the three groups stand in for them)
    const rows = d.bands || ['coder', 'subagents', 'checks'].filter((g) => d.byGroup[g].n).map((g) => ({ id: g, group: g, label: g[0].toUpperCase() + g.slice(1), model: '',
      n: d.byGroup[g].n, weighted: d.byGroup[g].weighted }));
    return rows.map((x) => Object.assign({}, x, { color: x.group === 'checks' ? GREYS[Math.min(grey++, GREYS.length - 1)] : GROUP[x.group],
      of: (p) => (d.bands ? (p.byBand || {})[x.id] : p.byG[x.id]) || 0 }));
  }

  roleItem(x) {
    const total = this.data.spent.weighted;
    return el('div', { class: 'saver on' },
      div('saver-top', styled(el('i'), { '--c': x.color }), span('saver-name', x.label), span('saver-state', x.model ? modelText(x.model) : '')),
      div('saver-value', this.money(x.weighted), el('small', null, fmtPct(total ? x.weighted / total : 0))),
      div('saver-note', plural(x.n, 'request')));
  }

  // ---- Advanced: Savers, Rework math, Request ledger, Method and data ----
  renderAdvanced() {
    const nav = div('adv-nav');
    for (const [key, label] of [['mech', 'Savers'], ['rework', 'Rework math'], ['ledger', 'Request ledger'], ['method', 'Method and data']]) {
      nav.appendChild(el('button', { type: 'button', class: this.adv === key ? 'on' : '', 'data-adv': key, onclick: () => { this.adv = key; this.renderPage(true); } }, label));
    }
    const body = this.adv === 'mech' ? this.advMech() : this.adv === 'rework' ? this.advRework() : this.adv === 'ledger' ? this.advLedger() : this.advMethod();
    this.pageBody.replaceChildren(nav, body);
  }

  advMech() {
    const d = this.data, P = d.P, tr = d.triage;
    const waits = this.section('Smart Execution · long waits held', EV.d(),
      `A command over ${fmtDur(P.backgroundAfter)}, or a wait for subagents. A plain agent polls it every ${fmtDur(P.pollInterval)}; each poll re-sends the whole context.`,
      div('scroll', this.table(['When', 'Thread', 'Wait for', ['Wait'], ['Polls'], ['Saved']],
        d.se.waits.map((w) => [mono(fmtT(w.t)), w.label, w.kind === 'subagents' ? 'subagents' : 'a command', fmtDur(w.dur), String(w.polls), this.money(w.weighted)]),
        d.se.on ? 'No long wait yet.' : 'Smart Execution is off for this run.')),
      el('p', { class: 'note' }, `Total ${plural(d.se.polls, 'poll')}, ${this.money(d.se.weighted)}. Parallel batches: ${d.se.batches}, wall time saved ${fmtDur(d.se.parallelSec)} (per batch: the sum of the durations minus the longest).`));
    const triage = this.section('Cheap triage', EV.d(), 'Every supervisor wake goes to a small model first. A wake it closes saves one full review; every triage call is a cost.',
      this.table(['', ['']], [
        ['Wakes screened', String(tr.calls)], ['Closed without a full review', String(tr.noops)], ['Escalated', String(tr.escalations)],
        ['Full reviews run', String(tr.fullReviews)],
        [tr.avgSource === 'measured' ? 'Average full review (measured)' : 'Average full review (no full review ran: the skipped packets at the cache-write price)', this.money(tr.avgFull)],
        ['Gross saving', this.money(tr.gross)], ['Triage cost', '−' + this.money(tr.cost)], [b('Net'), b(this.money(tr.weighted))]]),
      tr.on ? null : el('p', { class: 'note' }, 'Cheap triage is off for this run.'));
    const kinds = d.distiller.kinds;
    const distiller = d.distiller.on
      ? this.section('Log distiller · on', EV.d(), 'What the distiller cut from tool outputs, counted once at the cache-write price and then at the cache-read price for every later request that would have re-sent it.',
        this.table(['', ['']], [['Tokens cut', fmtTok(d.distiller.cut)], [b('Saved'), b(this.money(d.distiller.weighted))]]))
      : this.section('Log distiller · off · what it would cut', EV.e(), 'Each tool output stays in the context and is re-sent with every later request, so a cut is counted once at the cache-write price and then at the cache-read price per re-send.',
        this.table(['Tool', ['Outputs'], ['Original'], ['Keeps'], ['Avg re-sends'], ['Would save']],
          kinds.map((k) => [k.kind, String(k.n), fmtTok(k.orig), fmtPct(k.keep), (k.resends / k.n).toFixed(1), this.money(k.weighted)]), 'No tool output it would shorten yet.'),
        el('p', { class: 'note' }, 'The kept shares are assumptions per kind of tool until a run with the distiller on measures them. File reads, edits and command help pass through unchanged.'));
    const nnc = this.section('No Need For Context · ' + (d.nnc.on ? 'on' : 'off · replay'), d.nnc.on ? EV.d() : EV.e(),
      d.nnc.on ? 'Each compression: the context before and after, and what the summary call and the cache rebuild cost.'
        : `The recorded context of each role is replayed with the threshold ${fmtTok(P.nnc.threshold)} and the tail ${fmtTok(P.nnc.retain)}; the summary call and the cache rebuild are subtracted.`,
      this.table(['Thread', d.nnc.on ? 'Fired at' : 'Would fire at', ['Before'], ['After'], ['Its cost']],
        d.nnc.rows.map((r) => [r.label, mono(fmtT(r.t)), fmtTok(r.before), fmtTok(r.after), this.money(r.cost)]),
        `No role has reached the threshold yet (the coder is at ${fmtTok(d.nnc.coderCtx)}).`),
      el('p', { class: 'note' }, `Net so far: ${this.money(d.nnc.weighted)}.`));
    return el('div', null, div('grid2b', waits, triage), div('grid2b', distiller, nnc), this.advMix());
  }

  advMix() {
    const mix = this.data.mix, ref = modelText(mix.ref);
    const why = 'Each request\'s recorded tokens at its own model\'s API list price, and the same tokens at the price of the dearest model of the run. '
      + 'It compares prices, not results: that model might have needed more or fewer tokens, and might have done better or worse.';
    if (!mix.rows.length) {
      return this.section('Cheaper models', EV.d(), why, el('p', { class: 'note' }, mix.unpriced.length
        ? 'Not counted: Bello knows no list price for ' + mix.unpriced.map((name) => name || 'a model the run did not name').join(', ') + '.' : 'No request yet.'));
    }
    return this.section('Cheaper models', EV.d(), why,
      this.table(['Role', 'Model', ['Requests'], ['At its own price'], ['On ' + ref]],
        mix.rows.map((r) => [r.label, modelText(r.model), String(r.n), usdText(r.usd), usdText(r.refUsd)])
          .concat([[b('Total'), '', '', b(usdText(mix.usd)), b(usdText(mix.refUsd))]])),
      el('p', { class: 'note' }, mix.shown ? `${fmtPct(mix.pct, 1)} cheaper. It is part of what the run saved; the row of cheap triage is counted in the triage's own saving. ` : 'One price for every role, so there is nothing to save here. ',
        `List prices as of ${mix.asOf}, long prompts at their higher price. A subscription is not billed by them.`));
  }

  advRework() {
    const d = this.data, P = d.P, ready = d.markers.length ? fmtT(d.markers[0].t) : '';
    const where = (r) => r.kind === 'false' ? 'would cost one repair cycle' : r.counterfactual === 'readiness' ? 'the completion review' + (ready ? ' (' + ready + ')' : '') : 'after handoff, by you';
    return this.section('Rework avoided, finding by finding', EV.e(),
      'The fix itself is paid in both worlds, so it is not counted. What early detection avoids is the extra context the fix would carry later, the work built on the defect in between, and a cold restart after handoff.',
      this.table(['Finding', 'If not caught here, found at', ['Fix turns k'], ['ΔS context added'], ['Reload k·ΔS·' + P.w.read], ['Dependent work W'], ['Cold rebuild'], ['Low / mid / high']],
        d.early.rows.map((r) => [[b(r.id), ' ' + r.title], where(r), String(r.k), fmtTok(r.dS), this.money(r.reload),
          this.money(r.depW) + (r.depN ? ' (' + plural(r.depN, 'turn') + ')' : ''), r.rebuild ? this.money(r.rebuild) : '—',
          [this.money(r.low) + ' / ', b(this.money(r.mid)), ' / ' + this.money(r.high)]]), 'The checks have found nothing so far.'),
      el('span', { class: 'formula' }, `mid-run catch:    avoided = k·ΔS·${P.w.read} + ρ·W        ρ = ${P.rework.low} / ${P.rework.mid} / ${P.rework.high}\n`
        + 'end-of-run catch: avoided = cold rebuild (task + files at the cache-write price) + 0…1 × one more review\n'
        + `false alarm:      avoided = 0.5 / 1 / 1.5 × the average measured fix cost (${this.money(d.early.meanFix)})`),
      el('p', { class: 'note' }, 'ΔS is the context that piled up between the catch and the moment the defect would otherwise surface. W is the price-weighted spend of later requests that touched the files the fix changed. '
        + 'ρ is the share of that work that would be redone; it is the one free parameter, so the range is shown everywhere. Findings of one adversary report share one cold restart and one review.'));
  }

  advLedger() {
    const rows = this.data.ledger || [];
    const usd = rows.some((r) => r.usd != null);
    const head = ['Time', 'Role', 'Model', ['Input'], ['Cache read'], ['Cache write'], ['Output'], [this.data.unit ? 'Cost' : 'Weighted']].concat(usd ? [['≈ $']] : [], ['Tag']);
    // An engine that reports output once per turn (Claude Code) records no output for a single request: the turn's
    // whole output stands at its last request, marked; the turn's other requests show a dash, never a made-up zero.
    const perTurn = rows.some((r) => r.out == null || r.outOf === 'turn');
    const out = (r) => r.out == null ? span('quiet', '—') : r.outOf === 'turn' ? [span('quiet', 'turn '), fmtTok(r.out)] : fmtTok(r.out);
    return this.section(`Request ledger · last ${rows.length}`, EV.m(), 'Every model request: the base of every other number.',
      div('scroll tall', this.table(head, rows.map((r) => [mono(fmtT(r.t)), r.role, r.model, fmtTok(r.input), fmtTok(r.read), fmtTok(r.write), out(r), this.money(r.weighted)]
        .concat(usd ? [r.usd != null ? r.usd.toFixed(3) : ''] : [], [r.tag ? span('pill', r.tag) : ''])), this.data.ledger ? 'No request yet.' : 'Loading…')),
      perTurn ? el('p', { class: 'note' }, 'Claude Code reports output once per turn, not per request. ', b('turn'), ' marks a turn\'s whole output, shown at its last request; ',
        'the other requests of that turn show a dash. The last column counts that output once, in the marked row.') : null);
  }

  advMethod() {
    const P = this.data.P;
    const term = (name, ...text) => [el('dt', null, name), el('dd', null, ...text)];
    const formula = (text) => el('span', { class: 'formula' }, text);
    const src = [
      ['Spent by role and model', 'measured', 'activity.jsonl: a context record per request (fresh input, cache read, cache write) and the turn\'s usage (output).', 'Available. Codex: from its token-usage updates. Dollars at API list prices; a cost the engine itself reports (Pi) is named beside them.'],
      ['Cheaper models, and dollars', 'derived', 'the same request records, and the API list prices Bello ships (as of ' + this.data.mix.asOf + ').', 'When every model of the run has a known price; else the numbers are price-weighted tokens.'],
      ['Cheap triage', 'derived', 'review records of the triage and of the full runtime reviews; the triage threads\' own usage.', 'Available.'],
      ['Performance', 'derived', 'review records of the supervisor, the completion review and the adversary; the checker\'s verdicts; the commands allowed or denied.', 'A role has a score once another role has checked its work.'],
      ['Smart Execution', 'derived', 'batch records (calls that ran side by side), command durations, waits for subagents.', 'Available.'],
      ['Log distiller', 'measured when on', 'distill records: bytes before and after. Off: the sizes of the tool outputs.', 'Off: an estimate with assumed kept shares per kind of tool.'],
      ['No Need For Context', 'measured when on', 'compaction records: tokens before and after.', 'Off: a replay of the recorded context.'],
      ['Findings and catches', 'measured counts', 'runtime reviews that stepped in, completion reviews that sent the work back, the findings checker\'s count of kept and rejected claims.', 'No record per finding yet: titles come from the checker\'s report, severity is not recorded.'],
      ['Files per request', 'measured', 'the paths of file reads and edits, and file names in commands.', 'Approximate for shell commands.'],
      ['Risky commands blocked', 'measured', 'approval records that were denied.', 'Available.'],
    ];
    return div('grid2b',
      div('card method', el('h3', null, span('', 'How each number is counted')), el('dl', null,
        ...term('The unit', (this.data.unit ? `Dollars at API list prices. What the run spent is every request at its own model's price; what did not happen is priced on ${modelText(this.data.mix.ref)}, the dearest model of the run. `
          : 'Tokens weighted by price, since a model of this run has no list price Bello knows. ') + `A raw count of tokens would be dominated by cheap cache reads. One fresh input token weighs ${P.w.fresh}, a cache write ${P.w.write}, a cache read ${P.w.read}, an output token ${P.w.out}.`),
        ...term('Saved', formula('saved / (spent + saved)'), 'The denominator is this run with every role on its dearest model and without the savers that are on. The checks are not subtracted: they buy quality, and their cost is shown next to what they caught. '
          + 'A subscription is not billed at API prices; the percent still says how much less the run used.'),
        ...term('Smart Execution', formula(`Σ long waits ⌊wait / ${P.pollInterval} s⌋ × (context × ${P.w.read} + ${P.pollMsg} × ${P.w.write} + ${P.pollOut} × ${P.w.out})`),
          `Assumption: a plain agent backgrounds commands over ${P.backgroundAfter} s and polls every ${P.pollInterval} s. Time: per batch, the sum of the durations minus the longest, plus half a poll interval per long wait.`),
        ...term('Cheap triage', formula('wakes closed without a full review × average full review − all triage calls')),
        ...term('Cheaper models', formula('Σ requests at the dearest model\'s price − Σ the same requests at their own model\'s price'),
          'The dearest model is the one of this run that would make the same tokens cost the most. It compares prices, not results: that model might have needed more or fewer tokens. The requests of cheap triage are left out, since its own saving holds them.'),
        ...term('Performance', formula(`100 × (good + ${P.score.prior}) / (good + ${P.score.prior} + log₂(2 + missed) + errors)`),
          'Every role is expected to miss something, and the roles after it are there to catch that: each further miss counts less, an error counts in full, and no score reaches 0 or 100. A role has a score once another role has checked its work. ',
          b('Coder'), `: good is what the review required and log₂(1 + the steps the supervisor let through); missed, what the checks found after it; errors, a restart, work sent back twice in a row and a denied command (${P.score.half}). `,
          b('Runtime supervisor'), `: good is what it stopped in time and log₂(1 + the steps it checked); missed (at ${P.score.watch} of the weight), what the review found; errors, a remark it repeated (${P.score.half}). `,
          b('Completion review'), ': good is what it found and every accept that held; missed, what the adversary found after it. ',
          b('Adversary'), `: good is its confirmed claims; errors, its rejected ones and the downgraded ones (${P.score.half}). `,
          b('Overall'), ': good is what the review required, log₂(1 + the steps let through) and log₂(1 + the bugs fixed); missed, the bugs still open; errors, a restart and work sent back twice in a row. '
          + 'The weights are Bello\'s choice: they are not fitted to a benchmark\'s results.'),
        ...term('Log distiller (off)', formula(`Σ outputs (original − kept) × (${P.w.write} + ${P.w.read} × (later requests − 1))`)),
        ...term('No Need For Context (off)', 'A replay of the recorded context per role with the threshold; minus the summary call and the cache rebuild.'),
        ...term('Rework avoided', 'See the Rework math tab. Always shown with its range.'),
        ...term('Shown only when it matters', 'A switched-off saver is named only above 3% of the run: below that it would not pay.'))),
      div('card', el('h3', null, span('', 'Where the data comes from')), el('p', { class: 'why' }, 'What Bello records for a run today, and what each number still lacks.'),
        this.table(['Metric', 'Kind', 'Source', 'Status'], src.map((r) => [b(r[0]), r[1], el('span', { class: 'note' }, r[2]), el('span', { class: 'note' }, r[3])])),
        el('h3', { class: 'gap' }, span('', 'Left out on purpose')),
        el('p', { class: 'note' }, 'Raw token totals as a headline (cache reads inflate them). Counts of tool calls and lines (no cost or quality meaning). "Hours of your time saved" (no evidence in the run). '
          + 'A quality change on one run (it needs an A/B run; Bello\'s benchmarks say what each saver costs in quality).')));
  }
}
