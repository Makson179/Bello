// Savings and checks: the header badge, the card it opens on hover and the full stats page with its Advanced tabs.
// Every number comes from one place, the map server's /api/stats (supervisor/ui/stats.py), so the three always agree.
//
// The badge says what the run saved so far. Hovering or focusing it opens the card (four squares and the saver worth
// switching on); a click on either opens the page. Everything is built through DOM calls: the page's Content Security
// Policy allows no inline styles and no markup from strings.

import { el } from './fmt.js';
import { dur, fmtDur, fmtPct, fmtT, fmtTok, fmtUsd, hbars, hover, lineChart, svg, untip, waterfall } from './charts.js';

// the card: one hue, told apart by lightness, a gap and the hatch (an estimate); green only for what was saved
const CY = '#38bdf8';
const SRC = { se: '#38bdf8', triage: '#1d6a94', distiller: '#2f8fc0', nnc: '#155a7d', rework: '#7dd3fc' };
const SRC_SHORT = { se: 'Smart Exec.', triage: 'Triage', distiller: 'Distiller', nnc: 'NNC', rework: 'Rework ≈' };
const GROUP = { coder: '#38bdf8', subagents: '#7dd3fc', checks: '#1d6a94' };
const GHOST = '#6e7b89';
const BULBS = ['#ff5f57', '#ffcf4a', '#4ade80', '#38bdf8', '#f8fafc', '#ff8fd0'];
const CARD_MS = 1000, PAGE_MS = 8000, BADGE_MS = 3000;   // how often the numbers are asked for again while a run moves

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
const EV = {
  m: () => el('span', { class: 'ev m', title: 'Read from the run: usage, times, durations' }, 'measured'),
  d: () => el('span', { class: 'ev d', title: 'Computed from measured data with a stated assumption' }, 'derived'),
  e: () => el('span', { class: 'ev e', title: 'A counterfactual estimate with a range' }, 'estimate'),
};

// A small garland along the card's top edge: a sagging wire and a bulb in every span.
function garland(host, width) {
  const step = 30, sag = 6, r = 2.8, h = 18, y0 = 3;
  const root = svg('svg', { viewBox: `0 0 ${width} ${h}`, preserveAspectRatio: 'none', width: '100%', height: h });
  let d = `M0 ${y0}`;
  for (let x = 0; x < width; x += step) d += ` Q ${x + step / 2} ${y0 + sag} ${x + step} ${y0}`;
  svg('path', { d, stroke: '#3c4a3a', 'stroke-width': 1.4, fill: 'none' }, root);
  let i = 0;
  for (let x = step / 2; x < width; x += step, i++) {
    const c = BULBS[i % BULBS.length], y = y0 + sag / 2 + 2;
    const g = svg('g', { class: 'bulb' }, root);
    g.style.animationDelay = ((i * 0.37) % 2.6).toFixed(2) + 's';
    svg('rect', { x: x - 1.6, y: y - 3, width: 3.2, height: 3, fill: '#596b57', rx: 0.6 }, g);
    svg('circle', { cx: x, cy: y + 3, r, fill: c }, g);
    svg('circle', { cx: x, cy: y + 3, r: r * 2.4, fill: c, opacity: 0.16 }, g);
  }
  host.replaceChildren(root);
}

function gift() {
  const g = svg('svg', { class: 'q-gift', width: 30, height: 30, viewBox: '0 0 10 10', 'shape-rendering': 'crispEdges', 'aria-hidden': 'true' });
  for (const [x, y, w, h, fill, opacity] of [[1, 3, 8, 2, '#4ade80'], [2, 5, 6, 4, '#22a85a'], [4.5, 3, 1, 6, '#eafff1'], [1, 4.4, 8, 0.6, '#eafff1', 0.5],
    [3, 1, 1, 2, '#eafff1'], [6, 1, 1, 2, '#eafff1'], [4, 2, 2, 1, '#eafff1']]) svg('rect', { x, y, width: w, height: h, fill, opacity }, g);
  return g;
}

export class Stats {
  // opts: api(path), moving(), mode() -> 'live' | 'replay' | 'recorded run', title() -> the task's short title,
  // festive() -> whether the New Year mood is on, behind() -> what the stats page covers
  constructor(button, opts) {
    this.o = opts;
    this.data = null;        // the latest /api/stats answer
    this.enabled = false;    // the server counts savings (connect)
    this.card = false; this.page = false; this.tab = 'overview'; this.adv = 'mech';
    this.at = -1e9; this.loading = false; this.dirty = true; this.timer = 0; this.shown = ''; this.cardKey = ''; this.pageKey = '';
    this.badge = button;
    this.wrap = el('div', { class: 'savedWrap', id: 'savedWrap' });
    button.replaceWith(this.wrap);
    button.className = 'savedBadge';
    button.removeAttribute('title');
    button.setAttribute('aria-haspopup', 'dialog');
    button.setAttribute('aria-expanded', 'false');
    this.cardEl = el('div', { class: 'savedCard', id: 'savedCard', role: 'dialog', 'aria-label': 'Savings and checks' });
    this.cardGarland = div('cardGarland');
    this.cardGarland.setAttribute('aria-hidden', 'true');
    this.cardBody = div('vbody');
    this.cardEl.append(this.cardGarland, this.cardBody);
    this.wrap.append(button, this.cardEl);
    this.pageEl = null;
    this.wrap.addEventListener('mouseenter', () => this.openCard());
    this.wrap.addEventListener('mouseleave', () => this.closeCard());
    // (the keyboard's focus opens the card; the focus the page itself gives back to the badge does not)
    button.addEventListener('focus', () => { if (!this.quiet && button.matches(':focus-visible')) this.openCard(); });
    button.addEventListener('blur', () => { if (!this.wrap.matches(':hover')) this.closeCard(); });
    button.addEventListener('click', () => this.openPage());
    this.cardEl.addEventListener('click', () => this.openPage());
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
  top() { return this.recorded() ? (this.data.potential || []).filter((p) => p.shown)[0] || null : null; }
  bugs() { return this.recorded() ? this.data.early.rows.filter((r) => r.kind !== 'false') : []; }
  asof() { return 'as of ' + fmtT(this.data ? this.data.now : 0) + ' · ' + this.o.mode(); }

  // ---- the badge: [sparkline]  Saved  1.05M  −26% / +16% more with Log distiller ----
  renderBadge() {
    const d = this.data, ok = this.recorded();
    const top = this.top();
    const saved = ok ? d.saved.weighted : 0;
    const more = !ok ? (d ? 'not recorded by this Bello' : '') : top ? '+' + fmtPct(top.pct) + ' more with ' + (top.short || top.label)
      : plural(d.early.caught, 'bug') + ' caught';
    const pts = ok ? d.series.map((p) => p.cumBaseline - p.cumActual) : [];
    const key = JSON.stringify([ok, ok ? fmtTok(saved) : '', ok ? fmtPct(d.saved.pct) : '', more, pts.length, pts.length ? Math.round(pts[pts.length - 1]) : 0]);
    if (key === this.shown) return false;
    this.shown = key;
    const w = 46, h = 20, max = Math.max(1, ...pts);
    const line = svg('svg', { class: 'nb-spark', width: w, height: h, viewBox: `0 0 ${w} ${h}`, 'aria-hidden': 'true' });
    const points = (pts.length ? [0].concat(pts) : [0, 0]).map((p, i, all) => `${((i / Math.max(1, all.length - 1)) * w).toFixed(1)},${(h - (p / max) * (h - 3) - 1.5).toFixed(1)}`).join(' ');
    svg('polyline', { points, fill: 'none', stroke: ok ? CY : GHOST, 'stroke-width': 1.6 }, line);
    const value = span('nb-v', span('nb-word', 'Saved'), mono(ok ? fmtTok(saved) : '–', 'nb-num'));
    if (ok && saved > 0) value.appendChild(el('em', { class: 'mono' }, '−' + fmtPct(d.saved.pct)));
    this.badge.replaceChildren(span('nb nb-row', line, span('nb-col', value, span('nb-s' + (top ? ' nb-more' : ''), more))));
    this.badge.setAttribute('aria-label', ok
      ? `Saved ${fmtTok(saved)} price-weighted tokens, ${fmtPct(d.saved.pct)} of what the run would have used without Bello's savers. ${plural(d.early.caught, 'bug')} caught. Open the stats.`
      : 'Savings and checks: nothing recorded yet. Open the stats.');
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
    const festive = this.o.festive();
    this.cardEl.classList.toggle('festive', festive);
    if (festive) garland(this.cardGarland, Math.max(200, this.cardGarland.clientWidth || 456)); else this.cardGarland.replaceChildren();
    if (performance.now() - this.at >= CARD_MS) this.load();
  }

  closeCard() {
    if (!this.card) return false;
    this.card = false;
    this.wrap.classList.remove('open');
    this.badge.setAttribute('aria-expanded', 'false');
    return true;
  }

  renderCard() {
    const d = this.data;
    const key = d ? JSON.stringify([d.now, d.saved, d.time, d.early.rows.length, d.early.fixed, this.o.mode(), this.o.festive()]) : 'none';
    if (key === this.cardKey) return;
    this.cardKey = key;
    const card = div('nv-card q');
    if (this.o.festive()) {
      const snow = div('nv-snow');
      snow.setAttribute('aria-hidden', 'true');
      for (let i = 0; i < 22; i++) snow.appendChild(styled(el('i', { class: i % 5 === 0 ? 'p' : '' }), { left: ((i * 137.5) % 100).toFixed(1) + '%', top: ((i * 61.8 + 13) % 100).toFixed(1) + '%' }));
      card.appendChild(snow);
    }
    card.appendChild(div('nv-head', div('', div('nv-title', 'Savings and checks'), div('nv-asof mono', this.asof())), span('nv-open', 'Open stats →')));
    if (!this.recorded()) {
      card.appendChild(div('q-co calm bottom', span('', d ? 'This run was recorded by an older Bello: it kept no per-request usage, so there is nothing to count here.'
        : 'Waiting for the first numbers of the run…')));
    } else {
      card.append(div('q-grid', this.savedTile(), this.timeTile(), this.countTile(), this.whoTile()), this.callout());
    }
    this.cardBody.replaceChildren(card);
  }

  tile(label, right, ...body) {
    return div('q-t', div('q-l', span('', label), right || null), ...body);
  }

  savedTile() {
    const d = this.data.saved;
    const sources = d.sources.filter((x) => x.v > 0 || ['se', 'triage', 'rework'].includes(x.id));
    const total = sources.reduce((a, x) => a + x.v, 0) || 1;
    const bar = div('q-stack');
    const legend = div('q-leg');
    for (const x of sources) {
      const est = x.kind === 'estimate';
      if (x.v > 0) bar.appendChild(styled(el('b', { class: est ? 'hatch' : '', title: x.label + ' ' + fmtTok(x.v) }), { flex: String(x.v / total), '--c': SRC[x.id] || CY }));
      legend.appendChild(span('', styled(el('i', { class: est ? 'hatch' : '' }), { '--c': SRC[x.id] || CY }), SRC_SHORT[x.id] || x.label));
    }
    return this.tile('Saved', null,
      div('q-big mono', fmtTok(d.weighted)),
      div('q-sub', mono('−' + fmtPct(d.pct, 1), 'q-green'), ' of ' + fmtTok(d.baseline)),
      bar, legend);
  }

  timeTile() {
    const t = this.data.time, max = Math.max(t.parallelSec, t.lagSec, 1);
    const row = (name, value, color) => div('', span('', name),
      span('q-bar', styled(el('b'), { width: Math.max(2, Math.min(100, (value / max) * 100)).toFixed(1) + '%', '--c': color })),
      el('em', { class: 'mono' }, dur(value)));
    return this.tile('Time saved', null,
      div('q-big mono', (t.saved >= 1 ? '−' : '') + dur(t.saved)),
      div('q-c', this.data.se.on ? 'faster with Smart Execution' : 'Smart Execution is off for this run'),
      div('q-rows q-rows2', row('no poll lag', t.lagSec, CY), row('parallel tools', t.parallelSec, '#1d6a94')));
  }

  countTile() {
    const bugs = this.bugs(), n = bugs.length, fixed = bugs.filter((x) => x.outcome === 'fixed').length, open = n - fixed;
    const falseN = this.data.early.falseFiltered;
    const tag = span('q-tag cy', 'before handoff');
    if (!n) return this.tile('Bugs found', tag, div('q-big mono', '0'), div('q-c', 'checks have found nothing so far' + (falseN ? ' · ' + plural(falseN, 'false alarm') + ' filtered' : '')));
    const segs = div('q-segs');
    for (const x of bugs) segs.appendChild(el('i', { class: x.outcome === 'fixed' ? 'f' : 'o', title: x.title + ' · ' + x.outcome }));
    const note = div('q-c');
    if (open) note.append(b(String(open)), ' being fixed now · '); else note.append('all fixed · ');
    note.append(plural(falseN, 'false alarm') + ' filtered');
    return this.tile('Bugs found', tag,
      div('q-frac', div('', mono(String(fixed), 'q-fx'), el('small', null, 'fixed')), span('q-sl', '/'), div('', mono(String(n)), el('small', null, 'found'))),
      segs, note);
  }

  whoTile() {
    const bugs = this.bugs(), now = this.data.now;
    const T = Math.max(now, 60), X = (t) => 6 + (Math.min(t, T) / T) * 188;
    const strip = svg('svg', { class: 'q-strip', width: 200, height: 34, viewBox: '0 0 200 34' });
    svg('path', { d: `M6 14 H${X(now).toFixed(1)}`, stroke: CY, 'stroke-width': 1.8, fill: 'none' }, strip);
    for (const x of bugs) {
      const c = svg('circle', { cx: X(x.t).toFixed(1), cy: 14, r: 5, fill: x.outcome === 'fixed' ? CY : '#111923', stroke: CY, 'stroke-width': 1.8 }, strip);
      svg('title', null, c, x.title + ' · ' + fmtT(x.t));
    }
    svg('text', { x: 6, y: 31, class: 'q-axis' }, strip, '00:00');
    svg('text', { x: 194, y: 31, class: 'q-axis', 'text-anchor': 'end' }, strip, fmtT(now));
    const who = div('q-who');
    for (const x of this.data.early.by) who.appendChild(div('', el('b', { class: 'mono' }, String(x.n)), span('', x.label), el('small', null, x.when)));
    if (!bugs.length) who.appendChild(div('q-c', 'The runtime supervisor checks during coding; the completion review and the adversary check when the work is declared ready.'));
    return this.tile('Who caught them', null, strip, who);
  }

  // The one switched-off saver worth the most on this run, or a calm line when none would pay.
  callout() {
    const shown = (this.data.potential || []).filter((p) => p.shown);
    if (!shown.length) return div('q-co calm bottom', span('', 'Every saver that applies here is on, or would save under 3%.'));
    const t = shown[0];
    const box = el('div', { class: 'q-co bottom', role: 'note' }, gift(),
      div('q-co-t', b('Switch on ' + t.label), span('', '≈ ', mono(fmtTok(t.weighted)), ' more on this run so far · ' + t.quality)),
      div('q-co-v', mono('+' + fmtPct(t.pct)), el('code', null, t.kind === 'proposal' ? 'proposed mode' : t.how)));
    if (shown.length > 1) {
      const more = div('q-co-more', 'Also: ');
      shown.slice(1).forEach((m, i) => { more.append((i ? ' · ' : '') + m.label + ' ', mono('+' + fmtPct(m.pct))); });
      box.appendChild(more);
    }
    return box;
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
    if (!force && (key === this.pageKey || this.pageEl.querySelector('.chart:hover'))) return;  // a chart being read stays as it is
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
      this.pageBody.replaceChildren(div('card', el('p', { class: 'note' }, d
        ? 'This run was recorded by an older Bello: it kept no per-request usage, so savings and checks cannot be counted for it.'
        : 'Waiting for the first numbers of the run…')));
    } else if (this.tab === 'overview') this.renderOverview();
    else this.renderAdvanced();
    this.pageEl.scrollTop = top;
  }

  section(title, ev, why, ...body) {
    return div('card', el('h3', null, span('', title), ev || null), why ? el('p', { class: 'why' }, why) : null, ...body);
  }

  renderOverview() {
    const d = this.data, e = d.early, t = d.time;
    const usd = d.spent.usd != null ? ' ≈ ' + fmtUsd(d.spent.usd) : '';
    const hero = (title, ev, why, big, small, ...sub) => div('card', el('h3', null, span('', title), ev), el('p', { class: 'why' }, why),
      div('big', big, small ? el('small', null, small) : null), div('sub2', ...sub));
    const heroes = div('hero',
      hero('Saved', EV.d(), 'What this run would have used without Bello\'s savers, minus what it used.', fmtTok(d.saved.weighted), '−' + fmtPct(d.saved.pct, 1),
        'of ', b(fmtTok(d.saved.baseline)), el('br'), 'derived ' + fmtTok(d.saved.derived) + ' + rework estimate ' + fmtTok(d.saved.estimated)),
      hero('Spent', EV.m(), 'Price-weighted tokens: a cache read counts 0.1, a cache write 1.25, output 5.', fmtTok(d.spent.weighted), usd.trim(),
        plural(d.spent.requests, 'model request') + ' · ' + fmtTok(d.spent.raw) + ' raw tokens', el('br'), 'checks ', b(fmtPct(d.spent.weighted ? d.checks.weighted / d.spent.weighted : 0)), ' of the spend'),
      hero('Caught early', EV.e(), 'Confirmed problems found before handoff, and what fixing them later would have cost.', String(e.caught), plural(e.caught, 'bug').replace(/^\d+ /, ''),
        `${e.fixed} fixed, ${e.caught - e.fixed} in progress · ${plural(e.falseFiltered, 'false alarm')} filtered · ${plural(e.blocked, 'risky command')} blocked`, el('br'), '≈ ', b(fmtTok(e.mid)), ' rework avoided'),
      hero('Time', EV.d(), 'Wall time saved by Smart Execution, next to the time the checks added.', fmtDur(t.saved), 'saved',
        'parallel tools ', b(fmtDur(t.parallelSec)), ' · no poll lag ', b(fmtDur(t.lagSec)), el('br'), 'checks added ', b(fmtDur(t.checksAdded)), ' while the coder waited'));
    const line = div('chart'), water = div('chart'), roles = div('chart');
    const legend = (...items) => { const box = div('chartLegend'); for (const [cls, color, text] of items) box.appendChild(span('', styled(el('i', { class: cls }), { '--c': color }), text)); return box; };
    const body = [heroes,
      div('grid21',
        this.section('Usage over the run', EV.d(), 'The gap is what the savers kept off the bill. Markers are the run\'s catches and the moments the coder declared the work ready.',
          line, legend(['', '#a9b4c0', 'Without savers'], ['', CY, 'Actual'], ['hatch', CY, 'Saved'])),
        this.section('Where the savings come from', EV.d(), 'From what the run would have used to what it used. Grey dashed bars are savers that are switched off or proposed.', water)),
      div('grid2b',
        this.section('Caught early', EV.e(), 'Each confirmed finding, what fixing it cost now (measured), and what it would have cost if it were found later (a range).', this.findingsTable()),
        this.section('Savers and switches', null, 'What is on, what it saved on this run, and what the switched-off ones would have saved. Quality notes come from Bello\'s own benchmarks.', this.switches())),
      div('grid2b',
        this.section('Spend by role', EV.m(), 'Where the tokens go. The checks are the price of the catches above.', roles,
          legend(['', GROUP.coder, 'Coder'], ['', GROUP.subagents, 'Subagents'], ['', GROUP.checks, 'Checks'])),
        this.section('Cache', EV.m(), `A cache read is 10× cheaper. A pause longer than ${d.P.cacheTtl / 60} minutes makes the next request write the whole context again.`, this.cacheBox())),
      el('p', { class: 'note' }, 'The numbers follow the run. Every ledger, formula and assumption is under ',
        el('button', { type: 'button', class: 'linkish', onclick: () => this.setTab('advanced') }, 'Advanced stats'), '.')];
    this.pageBody.replaceChildren(...body);

    // the charts are sized by their boxes, so they are drawn once those are in the page
    const pts = (f) => [[0, 0]].concat(d.series.map((p) => [p.t, f(p)]));
    const markers = e.rows.map((r) => ({ t: r.t, label: r.id + ': ' + r.title, color: r.kind === 'false' ? GHOST : '#7dd3fc' }))
      .concat(d.markers.map((m) => ({ t: m.t, label: m.label, color: '#4ade80' })));
    lineChart(line, [
      { name: 'Actual', color: CY, pts: pts((p) => p.cumActual), label: 'Actual' },
      { name: 'Without savers', color: '#a9b4c0', pts: pts((p) => p.cumBaseline), dash: '5 4', label: 'Without savers' },
    ], { height: 270, tMax: Math.max(d.now, 60), gap: CY, markers });

    const steps = [{ label: 'Without savers', value: d.saved.baseline, total: true, color: '#5b6878' }];
    for (const s of d.saved.sources) {
      if (s.v <= 0 && !['se', 'triage', 'rework'].includes(s.id)) continue;
      const est = s.kind === 'estimate';
      steps.push({ label: s.label, value: -s.v, color: SRC[s.id] || CY, kind: est ? 'hatch' : '',
        tip: [[s.label, est ? '· estimate' : '· derived'], est ? fmtTok(s.lo) + '–' + fmtTok(s.hi) : fmtTok(s.v)] });
    }
    steps.push({ label: 'Spent', value: d.spent.weighted, total: true, color: CY });
    const shown = d.potential.filter((p) => p.shown);
    const SHORT = { distiller: 'Distiller', keepwarm: 'Keep warm', nnc: 'NNC' };
    for (const p of shown) steps.push({ label: SHORT[p.id] || p.label, value: -p.weighted, kind: 'ghost', color: GHOST, tip: [[p.label, p.kind === 'proposal' ? '· proposed' : '· off'], '≈ ' + fmtTok(p.weighted)] });
    if (shown.length) steps.push({ label: 'Possible', value: d.spent.weighted - shown.reduce((a, p) => a + p.weighted, 0), total: true, kind: 'ghost', color: GHOST, tip: [['With every switch on', '']] });
    waterfall(water, steps, { height: 300 });

    hbars(roles, d.byRole.map((r) => ({ label: r.label, value: r.weighted, color: GROUP[r.group] || CY,
      valueLabel: fmtTok(r.weighted) + ' · ' + fmtPct(d.spent.weighted ? r.weighted / d.spent.weighted : 0),
      tip: [[r.label, r.model ? '· ' + r.model : ''], plural(r.n, 'request') + ' · in ' + fmtTok(r.input) + ' (cache read ' + fmtTok(r.read) + ') · out ' + fmtTok(r.out)]
        .concat(r.usd != null ? ['≈ ' + fmtUsd(r.usd)] : []) })), { rowH: 28, labelW: 150 });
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

  findingsTable() {
    const d = this.data, rows = d.early.rows, max = Math.max(1, ...rows.map((r) => r.high || 0));
    const range = (r) => {
      const box = el('div', { class: 'range', title: fmtTok(r.low) + '–' + fmtTok(r.high) });
      box.append(styled(div('r'), { left: (r.low / max) * 100 + '%', width: Math.max(1, ((r.high - r.low) / max) * 100) + '%' }), styled(div('m'), { left: (r.mid / max) * 100 + '%' }));
      return [box, el('span', { class: 'note mono' }, '≈ ' + fmtTok(r.mid))];
    };
    const blocked = d.blocked.map((x) => x.title + ' (blocked at ' + fmtT(x.t) + ')').join('; ');
    const box = el('div', null, this.table(['Finding', 'Found by', 'Status', ['Fix cost'], 'Avoided if found later'], rows.map((r) => [
      [b(r.title), r.note ? el('br') : null, r.note ? el('span', { class: 'note' }, r.note) : null],
      [r.byLabel, el('br'), el('span', { class: 'note mono' }, fmtT(r.t))],
      el('span', { class: 'status-' + r.outcome }, r.outcome),
      [r.kind === 'false' ? '—' : fmtTok(r.fixW), r.outcome === 'fixing' ? el('br') : null, r.outcome === 'fixing' ? el('span', { class: 'note' }, 'so far') : null],
      range(r),
    ]), 'The checks have found nothing so far.'));
    box.appendChild(el('p', { class: 'note' }, 'Also: ' + (blocked || 'no risky commands blocked') + '.'));
    return box;
  }

  switches() {
    const d = this.data, off = (id) => d.potential.find((p) => p.id === id);
    const rows = [];
    const add = (state, name, desc, value, ev, cmd, ghost) => rows.push(div('switch-row', span('sw ' + state), div('nm', b(name), span('', desc), cmd ? span('', el('code', null, cmd)) : null),
      div('', ev || null), div('val' + (ghost ? ' ghost' : ''), value)));
    if (d.se.on) add('on', 'Smart Execution', 'Runs independent tools in parallel and waits for long commands without model calls.', fmtTok(d.se.weighted), EV.d());
    else add('', 'Smart Execution', 'Off for this run: every wait for a long command was a model call, and those calls are in the spend.', 'not counted', null, 'bello --async-tools', true);
    if (d.triage.on) add('on', 'Cheap triage', `A small model screens the supervisor's wakes; ${d.triage.noops} of ${d.triage.calls} needed no full review.`, fmtTok(d.triage.weighted), EV.d());
    else add('', 'Cheap triage', 'Off for this run: every wake went to the full runtime supervisor.', 'not counted', null, '', true);
    add('on', 'Completion review, adversary and supervisor', `Found ${plural(d.early.caught, 'bug')}; the checks cost ${fmtTok(d.checks.weighted)}.`, '≈ ' + fmtTok(d.early.mid), EV.e());
    if (d.distiller.on) add('on', 'Log distiller', 'Shortens tool output before the coder and its subagents read it.', fmtTok(d.distiller.weighted), EV.d());
    if (d.nnc.on) add('on', 'No Need For Context', 'Summarizes older history once the context passes the threshold.', fmtTok(d.nnc.weighted), EV.d());
    for (const id of ['distiller', 'keepwarm', 'nnc']) {
      const p = off(id);
      if (!p) continue;
      add(p.kind === 'proposal' ? 'prop' : '', p.label, p.quality + (p.kind === 'proposal' ? ' A proposed mode: Bello does not have it yet.' : ''),
        p.shown ? '≈ ' + fmtTok(p.weighted) : '< 3%', EV.e(), p.kind === 'proposal' ? '' : p.how, true);
    }
    return el('div', null, ...rows);
  }

  cacheBox() {
    const d = this.data, kw = d.keepWarm;
    const sum = (f) => kw.rows.reduce((a, r) => a + r[f], 0);
    return el('div', null,
      div('cache-top', div('', div('big', fmtPct(d.cacheHit)), div('note', 'input served from cache')), div('', div('big', String(d.rebuilds)), div('note', 'full rebuilds after a pause'))),
      this.table(['When', 'Thread', ['Pause'], ['Rebuilt'], ['Extra cost']], kw.rows.map((r) => [mono(fmtT(r.t)), r.label, fmtDur(r.gap), fmtTok(r.size), fmtTok(r.extra)]), 'No rebuilds yet.'),
      el('p', { class: 'note' }, `A keep-warm ping every ${fmtDur(d.P.keepWarmEvery)} while the coder waits (for subagents or for the checks) would cost ${fmtTok(sum('pingCost'))} and avoid ${fmtTok(sum('extra'))}: a mode Bello does not have yet.`));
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
      div('scroll', this.table(['When', 'Thread', 'Wait for', ['Wait'], ['Polls'], ['Tokens']],
        d.se.waits.map((w) => [mono(fmtT(w.t)), w.label, w.kind === 'subagents' ? 'subagents' : 'a command', fmtDur(w.dur), String(w.polls), fmtTok(w.weighted)]),
        d.se.on ? 'No long wait yet.' : 'Smart Execution is off for this run.')),
      el('p', { class: 'note' }, `Total ${plural(d.se.polls, 'poll')}, ${fmtTok(d.se.weighted)}. Parallel batches: ${d.se.batches}, wall time saved ${fmtDur(d.se.parallelSec)} (per batch: the sum of the durations minus the longest).`));
    const triage = this.section('Cheap triage', EV.d(), 'Every supervisor wake goes to a small model first. A wake it closes saves one full review; every triage call is a cost.',
      this.table(['', ['']], [
        ['Wakes screened', String(tr.calls)], ['Closed without a full review', String(tr.noops)], ['Escalated', String(tr.escalations)],
        ['Full reviews run', String(tr.fullReviews)],
        [tr.avgSource === 'measured' ? 'Average full review (measured)' : 'Average full review (no full review ran: the skipped packets at the cache-write price)', fmtTok(tr.avgFull)],
        ['Gross saving', fmtTok(tr.gross)], ['Triage cost', '−' + fmtTok(tr.cost)], [b('Net'), b(fmtTok(tr.weighted))]]),
      tr.on ? null : el('p', { class: 'note' }, 'Cheap triage is off for this run.'));
    const kinds = d.distiller.kinds;
    const distiller = d.distiller.on
      ? this.section('Log distiller · on', EV.d(), 'What the distiller cut from tool outputs, counted once at the cache-write price and then at the cache-read price for every later request that would have re-sent it.',
        this.table(['', ['']], [['Tokens cut', fmtTok(d.distiller.cut)], [b('Saved'), b(fmtTok(d.distiller.weighted))]]))
      : this.section('Log distiller · off · what it would cut', EV.e(), 'Each tool output stays in the context and is re-sent with every later request, so a cut is counted once at the cache-write price and then at the cache-read price per re-send.',
        this.table(['Tool', ['Outputs'], ['Original'], ['Keeps'], ['Avg re-sends'], ['Would save']],
          kinds.map((k) => [k.kind, String(k.n), fmtTok(k.orig), fmtPct(k.keep), (k.resends / k.n).toFixed(1), fmtTok(k.weighted)]), 'No tool output it would shorten yet.'),
        el('p', { class: 'note' }, 'The kept shares are assumptions per kind of tool until a run with the distiller on measures them. File reads, edits and command help pass through unchanged.'));
    const nnc = this.section('No Need For Context · ' + (d.nnc.on ? 'on' : 'off · replay'), d.nnc.on ? EV.d() : EV.e(),
      d.nnc.on ? 'Each compression: the context before and after, and what the summary call and the cache rebuild cost.'
        : `The recorded context of each role is replayed with the threshold ${fmtTok(P.nnc.threshold)} and the tail ${fmtTok(P.nnc.retain)}; the summary call and the cache rebuild are subtracted.`,
      this.table(['Thread', d.nnc.on ? 'Fired at' : 'Would fire at', ['Before'], ['After'], ['Its cost']],
        d.nnc.rows.map((r) => [r.label, mono(fmtT(r.t)), fmtTok(r.before), fmtTok(r.after), fmtTok(r.cost)]),
        `No role has reached the threshold yet (the coder is at ${fmtTok(d.nnc.coderCtx)}).`),
      el('p', { class: 'note' }, `Net so far: ${fmtTok(d.nnc.weighted)}.` + (d.nnc.on ? '' : ' Shown on the badge only above 3% of the run.')));
    return el('div', null, div('grid2b', waits, triage), div('grid2b', distiller, nnc));
  }

  advRework() {
    const d = this.data, P = d.P, ready = d.markers.length ? fmtT(d.markers[0].t) : '';
    const where = (r) => r.kind === 'false' ? 'would cost one repair cycle' : r.counterfactual === 'readiness' ? 'the completion review' + (ready ? ' (' + ready + ')' : '') : 'after handoff, by you';
    return this.section('Rework avoided, finding by finding', EV.e(),
      'The fix itself is paid in both worlds, so it is not counted. What early detection avoids is the extra context the fix would carry later, the work built on the defect in between, and a cold restart after handoff.',
      this.table(['Finding', 'If not caught here, found at', ['Fix turns k'], ['ΔS context added'], ['Reload k·ΔS·' + P.w.read], ['Dependent work W'], ['Cold rebuild'], ['Low / mid / high']],
        d.early.rows.map((r) => [[b(r.id), ' ' + r.title], where(r), String(r.k), fmtTok(r.dS), fmtTok(r.reload),
          fmtTok(r.depW) + (r.depN ? ' (' + plural(r.depN, 'turn') + ')' : ''), r.rebuild ? fmtTok(r.rebuild) : '—',
          [fmtTok(r.low) + ' / ', b(fmtTok(r.mid)), ' / ' + fmtTok(r.high)]]), 'The checks have found nothing so far.'),
      el('span', { class: 'formula' }, `mid-run catch:    avoided = k·ΔS·${P.w.read} + ρ·W        ρ = ${P.rework.low} / ${P.rework.mid} / ${P.rework.high}\n`
        + 'end-of-run catch: avoided = cold rebuild (task + files at the cache-write price) + 0…1 × one more review\n'
        + `false alarm:      avoided = 0.5 / 1 / 1.5 × the average measured fix cost (${fmtTok(d.early.meanFix)})`),
      el('p', { class: 'note' }, 'ΔS is the context that piled up between the catch and the moment the defect would otherwise surface. W is the price-weighted spend of later requests that touched the files the fix changed. '
        + 'ρ is the share of that work that would be redone; it is the one free parameter, so the range is shown everywhere. Findings of one adversary report share one cold restart and one review.'));
  }

  advLedger() {
    const rows = this.data.ledger || [];
    const usd = rows.some((r) => r.usd != null);
    const head = ['Time', 'Role', 'Model', ['Input'], ['Cache read'], ['Cache write'], ['Output'], ['Weighted']].concat(usd ? [['≈ $']] : [], ['Tag']);
    // An engine that reports output once per turn (Claude Code) records no output for a single request: the turn's
    // whole output stands at its last request, marked; the turn's other requests show a dash, never a made-up zero.
    const perTurn = rows.some((r) => r.out == null || r.outOf === 'turn');
    const out = (r) => r.out == null ? span('quiet', '—') : r.outOf === 'turn' ? [span('quiet', 'turn '), fmtTok(r.out)] : fmtTok(r.out);
    return this.section(`Request ledger · last ${rows.length}`, EV.m(), 'Every model request: the base of every other number.',
      div('scroll tall', this.table(head, rows.map((r) => [mono(fmtT(r.t)), r.role, r.model, fmtTok(r.input), fmtTok(r.read), fmtTok(r.write), out(r), fmtTok(r.weighted)]
        .concat(usd ? [r.usd != null ? r.usd.toFixed(3) : ''] : [], [r.tag ? span('pill', r.tag) : ''])), this.data.ledger ? 'No request yet.' : 'Loading…')),
      perTurn ? el('p', { class: 'note' }, 'Claude Code reports output once per turn, not per request. ', b('turn'), ' marks a turn\'s whole output, shown at its last request; ',
        'the other requests of that turn show a dash. The weighted column counts that output once, in the marked row.') : null);
  }

  advMethod() {
    const P = this.data.P;
    const term = (name, ...text) => [el('dt', null, name), el('dd', null, ...text)];
    const formula = (text) => el('span', { class: 'formula' }, text);
    const src = [
      ['Spent by role and model', 'measured', 'activity.jsonl: a context record per request (fresh input, cache read, cache write) and the turn\'s usage (output).', 'Available. Codex: from its token-usage updates. Dollars only where the engine reports a cost (Pi): Bello has no price table.'],
      ['Cheap triage', 'derived', 'review records of the triage and of the full runtime reviews; the triage threads\' own usage.', 'Available.'],
      ['Smart Execution', 'derived', 'batch records (calls that ran side by side), command durations, waits for subagents.', 'Available.'],
      ['Log distiller', 'measured when on', 'distill records: bytes before and after. Off: the sizes of the tool outputs.', 'Off: an estimate with assumed kept shares per kind of tool.'],
      ['No Need For Context', 'measured when on', 'compaction records: tokens before and after.', 'Off: a replay of the recorded context.'],
      ['Findings and catches', 'measured counts', 'runtime reviews that stepped in, completion reviews that sent the work back, the findings checker\'s count of kept and rejected claims.', 'No record per finding yet: titles come from the checker\'s report, severity is not recorded.'],
      ['Files per request', 'measured', 'the paths of file reads and edits, and file names in commands.', 'Approximate for shell commands.'],
      ['Risky commands blocked', 'measured', 'approval records that were denied.', 'Available.'],
    ];
    return div('grid2b',
      div('card method', el('h3', null, span('', 'How each number is counted')), el('dl', null,
        ...term('Price-weighted tokens', `All headline numbers. A raw count would be dominated by cheap cache reads, which overstates savings about tenfold. Weights: fresh input ${P.w.fresh}, cache write ${P.w.write}, cache read ${P.w.read}, output ${P.w.out}.`),
        ...term('Saved %', formula('saved / (spent + saved)'), 'The denominator is this run without the savers that are on. The checks are not subtracted: they buy quality, and their cost is shown next to what they caught.'),
        ...term('Smart Execution', formula(`Σ long waits ⌊wait / ${P.pollInterval} s⌋ × (context × ${P.w.read} + ${P.pollMsg} × ${P.w.write} + ${P.pollOut} × ${P.w.out})`),
          `Assumption: a plain agent backgrounds commands over ${P.backgroundAfter} s and polls every ${P.pollInterval} s. Time: per batch, the sum of the durations minus the longest, plus half a poll interval per long wait.`),
        ...term('Cheap triage', formula('wakes closed without a full review × average full review − all triage calls')),
        ...term('Log distiller (off)', formula(`Σ outputs (original − kept) × (${P.w.write} + ${P.w.read} × (later requests − 1))`)),
        ...term('No Need For Context (off)', 'A replay of the recorded context per role with the threshold; minus the summary call and the cache rebuild.'),
        ...term('Keep cache warm (proposal)', formula(`rebuilt context × (${P.w.write} − ${P.w.read}) − pings × context × ${P.w.read}`)),
        ...term('Rework avoided', 'See the Rework math tab. Always shown with its range.'),
        ...term('Shown only when it matters', 'A switched-off saver appears on the badge and the card only above 3% of the run, so the panel does not nag about savings that would not pay.'))),
      div('card', el('h3', null, span('', 'Where the data comes from')), el('p', { class: 'why' }, 'What Bello records for a run today, and what each number still lacks.'),
        this.table(['Metric', 'Kind', 'Source', 'Status'], src.map((r) => [b(r[0]), r[1], el('span', { class: 'note' }, r[2]), el('span', { class: 'note' }, r[3])])),
        el('h3', { class: 'gap' }, span('', 'Left out on purpose')),
        el('p', { class: 'note' }, 'Raw token totals as a headline (cache reads inflate them). Counts of tool calls and lines (no cost or quality meaning). "Hours of your time saved" (no evidence in the run). '
          + 'A quality change on one run (it needs an A/B run; Bello\'s benchmarks say what each saver costs in quality).')));
  }
}

// ---- Design proposals: ?stats=a, ?stats=b or ?stats=c shows one concept of the badge, its card and the page, drawn
// from the same /api/stats answer. Without the parameter, or with any other value, the page is the one above,
// unchanged. A concept is a subclass of Stats in a block of its own below: it draws its own badge, card and page; how
// the numbers are asked for, and how the card and the page open and close, stay the base class's.
const DESIGNS = {};

export function makeStats(button, opts) {
  let key = '';
  try { key = new URLSearchParams(window.location.search).get('stats') || ''; } catch (e) { key = ''; }
  const Design = Object.prototype.hasOwnProperty.call(DESIGNS, key) ? DESIGNS[key] : null;
  return Design ? new Design(button, opts) : new Stats(button, opts);
}

// ==== concept A: begin ====
// Concept A, "The statement": the run's savings told as a statement you can check line by line. What the run would
// have used without Bello's savers, minus what each saver kept off the bill, equals what it used. Component amounts
// stand in an inner column, totals in the outer one, so the subtotals visibly add up. Every number carries its
// evidence mark: m measured, d derived, e estimate (always with its range).
{
  const C = { work: '#5EC8FF', sub: '#3B8DB9', sup: '#FFC266', rev: '#AEB6C1', saved: '#63DB98', defect: '#FF8E9C', surf: '#101317', grid: '#1E232A', axis: '#2A303A', base: '#7D8693', spent: '#C9CED6' };
  const SUPERVISION = new Set(['supervisor', 'triage']);
  const toneOf = (r) => r.group === 'coder' ? 'work' : r.group === 'subagents' ? 'sub' : SUPERVISION.has(r.id) ? 'sup' : 'rev';
  const TONES = [['work', 'Coder'], ['sub', 'Subagents'], ['sup', 'Supervision'], ['rev', 'Reviews']];
  const KIND = { m: 'measured', d: 'derived', e: 'estimate' };
  const evOf = (kind) => kind === 'estimate' ? 'e' : kind === 'derived' ? 'd' : 'm';
  const share = (x) => x >= 0.9995 ? '100%' : fmtPct(Math.max(0, x || 0), 1);
  const ratio = (a, base) => base > 0 ? a / base : 0;
  const reduced = () => !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  const mark = (ev) => el('i', { class: 'ax-ev ax-ev-' + ev, title: KIND[ev] }, ev);
  // a number that says what kind of number it is
  const amount = (text, ev, cls) => el('span', { class: 'ax-amt' + (cls ? ' ' + cls : ''), 'data-ev': ev }, text);
  const key = (tone, cls) => styled(el('i', { class: 'ax-key' + (cls ? ' ' + cls : '') }), { '--c': C[tone] || tone });
  const code = (text) => el('code', { class: 'ax-code' }, text);
  const tickTok = (t) => fmtTok(t).replace(/\.0+([MK])$/, '$1').replace(/(\.\d*?)0+([MK])$/, '$1$2');
  // four significant figures: the worked calculations must multiply out with the figures they show
  const prec = (t) => {
    const a = Math.abs(t || 0);
    if (a >= 1e6) return (t / 1e6).toFixed(a >= 1e7 ? 2 : 3) + 'M';
    if (a >= 1e3) return (t / 1e3).toFixed(a >= 1e5 ? 1 : a >= 1e4 ? 2 : 3) + 'K';
    return String(Math.round(t || 0));
  };
  // a range only when its ends differ as shown
  const span2 = (lo, hi) => lo != null && hi != null && fmtTok(lo) !== fmtTok(hi) ? fmtTok(lo) + '–' + fmtTok(hi) : '';
  const nodes = (...xs) => xs.filter((x) => x != null && x !== false && x !== '');
  const savers = (d) => [['se', d.se.on], ['triage', d.triage.on], ['distiller', d.distiller.on], ['nnc', d.nnc.on]].filter((x) => x[1]).length;

  // What a saver that has saved nothing yet waits for, from what the run gives.
  function waiting(d, id) {
    const P = d.P;
    if (id === 'se') return d.se.on ? 'on · saves on waits over ' + fmtDur(P.backgroundAfter) + ' · no such wait yet' : 'off for this run';
    if (id === 'triage') {
      if (!d.triage.on) return 'off for this run';
      return d.triage.calls ? 'on · ' + plural(d.triage.calls, 'wake') + ' screened, none closed yet' : 'on · screens supervisor wakes · none screened yet';
    }
    if (id === 'rework') {
      const ready = d.markers.filter((m) => m.kind === 'ready').length;
      return ready ? 'counts the bugs the checks catch · none' : 'checks run when the work is ready · not yet';
    }
    if (id === 'distiller') return 'on · shortens long tool outputs · none yet';
    if (id === 'nnc') return 'on · summarizes past ' + fmtTok(d.nnc.threshold) + ' of context · the coder is at ' + fmtTok(d.nnc.coderCtx);
    return 'nothing yet';
  }

  // The spend by role group, in the map's role colours.
  function groups(d) {
    const out = TONES.map(([tone, label]) => ({ tone, label, v: 0, n: 0, roles: [] }));
    for (const r of d.byRole) {
      const g = out.find((x) => x.tone === toneOf(r));
      g.v += r.weighted; g.n += r.n; g.roles.push(r);
    }
    return out.filter((g) => g.roles.length);
  }
  const groupNote = (g) => g.tone === 'work' ? plural(g.n, 'request') : g.tone === 'sub' ? plural(g.roles.length, 'subagent') + ' · ' + plural(g.n, 'request')
    : g.roles.map((r) => r.label.toLowerCase()).join(', ');

  // Round axis steps: 1, 2, 2.5 or 5 times a power of ten.
  function niceStep(max, count) {
    const raw = Math.max(1, max) / count, p = Math.pow(10, Math.floor(Math.log10(raw)));
    for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= raw) return m * p;
    return 10 * p;
  }

  // A small static garland along the card's top edge (no twinkle).
  function garland(host, width) {
    const h = 14, step = 34, sag = 5;
    const root = svg('svg', { width: '100%', height: h, viewBox: `0 0 ${width} ${h}`, preserveAspectRatio: 'none', 'aria-hidden': 'true' });
    let path = 'M0 2';
    for (let x = 0; x < width; x += step) path += ` Q ${x + step / 2} ${2 + sag * 2} ${x + step} 2`;
    svg('path', { d: path, stroke: '#3a4450', 'stroke-width': 1, fill: 'none' }, root);
    const bulbs = ['#FF8E9C', '#FFC266', '#63DB98', '#5EC8FF'];
    let i = 0;
    for (let x = step / 2; x < width; x += step, i++) svg('circle', { cx: x, cy: 2 + sag + 2.5, r: 2.2, fill: bulbs[i % bulbs.length], opacity: 0.85 }, root);
    host.replaceChildren(root);
  }

  class StatsA extends Stats {
    constructor(button, opts) {
      super(button, opts);
      this.wrap.classList.add('sx', 'sx-a');
      document.documentElement.classList.add('sx-a-on');
      this.shown = '';
      this.renderBadge();
    }

    // ---- the badge: Saved 5.56M 50.5% of 11.0M / a spent | saved rule / one calm line ----
    renderBadge() {
      const d = this.data, ok = this.recorded();
      let v = null;
      if (!d) v = { state: 'none', t1: 'Savings', t2: 'waiting for the first numbers' };
      else if (!ok) v = { state: 'old', t1: 'Savings not recorded', t2: 'an older Bello ran this' };
      else {
        const s = d.saved, bugs = this.bugs(), fixed = bugs.filter((x) => x.outcome === 'fixed').length, top = this.top();
        const t2 = bugs.length ? plural(bugs.length, 'bug') + ' caught' + (fixed === bugs.length ? (bugs.length > 1 ? ', all fixed' : ', fixed') : ', ' + fixed + ' fixed')
          : top ? (top.short || top.label) + ' off · would save ≈' + fmtTok(top.weighted)
            : plural(savers(d), 'saver') + ' on · ' + fmtTok(d.spent.weighted) + ' spent';
        v = s.weighted > 0
          ? { state: 'saved', num: fmtTok(s.weighted), pct: share(s.pct), base: fmtTok(s.baseline), spent: ratio(d.spent.weighted, s.baseline), t2 }
          : { state: 'early', t1: 'Nothing saved yet', t2: plural(savers(d), 'saver') + ' on · ' + fmtTok(d.spent.weighted) + ' spent' };
      }
      const k = JSON.stringify(v);
      if (k === this.shown) return false;
      this.shown = k;
      const rule = div('ax-brule');
      if (v.state === 'saved') rule.append(styled(el('i', { class: 'sp' }), { flexGrow: String(v.spent) }), styled(el('i', { class: 'sv' }), { flexGrow: String(1 - v.spent) }));
      else if (v.state === 'early') rule.append(styled(el('i', { class: 'sp' }), { flexGrow: '1' }));
      const line1 = v.state === 'saved'
        ? span('ax-b1', span('ax-bw', 'Saved'), span('ax-bv', v.num), span('ax-bp', v.pct + ' of ' + v.base))
        : span('ax-b1 quiet', span('ax-bw', v.t1));
      this.badge.replaceChildren(span('ax-badge ax-' + v.state, line1, rule, span('ax-b2', v.t2)));
      this.badge.setAttribute('aria-label', v.state === 'saved'
        ? `Saved ${v.num} price-weighted tokens, ${v.pct} of the ${v.base} the run would have used without Bello's savers. ${v.t2}. Open the savings report.`
        : `Savings: ${v.t1}, ${v.t2}. Open the savings report.`);
      return true;
    }

    // ---- the card: the mini statement ----
    openCard() {
      if (this.card || this.page) return;
      super.openCard();
      if (this.o.festive()) garland(this.cardGarland, Math.max(200, this.cardGarland.clientWidth || 420)); else this.cardGarland.replaceChildren();
    }

    cardModel() {
      const d = this.data;
      if (!d) return { state: 'none' };
      if (!this.recorded()) return { state: 'old' };
      const s = d.saved, base = s.baseline, rows = [];
      rows.push({ op: '', label: 'Without savers', amt: fmtTok(base), share: '100%', ev: 'd', cls: 'base' });
      for (const x of s.sources) {
        const est = x.kind === 'estimate';
        if (x.v > 0) rows.push({ op: '−', label: x.label, amt: (est ? '≈' : '') + fmtTok(x.v), share: share(ratio(x.v, base)), ev: evOf(x.kind), id: x.id,
          note: est ? span2(x.lo, x.hi) : '' });
        else rows.push({ op: '−', label: x.label, state: waiting(d, x.id), id: x.id });
      }
      rows.push({ op: '=', label: 'Spent', amt: fmtTok(d.spent.weighted), share: share(ratio(d.spent.weighted, base)), ev: 'm', cls: 'total' });
      const bugs = this.bugs(), fixed = bugs.filter((x) => x.outcome === 'fixed').length;
      const caught = bugs.length ? plural(bugs.length, 'bug') + ' caught' + (fixed === bugs.length ? ', ' + (bugs.length > 1 ? 'all ' : '') + 'fixed' : ', ' + fixed + ' fixed')
        : d.markers.some((m) => m.kind === 'ready') ? 'no bug caught' : 'no bug caught yet';
      const more = (d.potential || []).filter((p) => p.shown).map((p) => ({ label: p.label, amt: '≈' + fmtTok(p.weighted), pct: fmtPct(p.pct, 1), how: p.kind === 'proposal' ? 'a proposed mode' : p.how }))[0] || null;
      const bar = { base: Math.max(1, base), parts: [{ cls: 'sp', v: d.spent.weighted }].concat(s.sources.filter((x) => x.v > 0).map((x) => ({ cls: x.kind === 'estimate' ? 'sv est' : 'sv', v: x.v }))) };
      return {
        state: s.weighted > 0 ? 'saved' : 'early', saved: fmtTok(s.weighted), pct: share(s.pct), base: fmtTok(base), rows, bar,
        checks: { caught, cost: fmtTok(d.checks.weighted), share: fmtPct(ratio(d.checks.weighted, d.spent.weighted)) },
        more, quiet: !more && (d.potential || []).length ? 'every switched-off saver would save under ' + fmtPct(d.P.show) : '',
        spentNow: fmtTok(d.spent.weighted), requests: d.spent.requests,
      };
    }

    renderCard() {
      const m = this.cardModel();
      if (!this.cardAsof) this.cardAsof = div('ax-casof');
      this.cardAsof.textContent = this.data ? this.asof() : '';
      const k = JSON.stringify(m);
      if (k === this.cardKey) return;
      this.cardKey = k;
      const head = div('ax-chead', div('ax-ctitle', 'Savings statement'), span('ax-copen', 'Open the report →'));
      const card = div('ax-card', head, this.cardAsof);
      if (m.state === 'none' || m.state === 'old') {
        card.appendChild(el('p', { class: 'ax-calm' }, m.state === 'none' ? 'Waiting for the first numbers of the run. The statement appears with the first model request.'
          : 'This run was recorded by an older Bello. It kept no per-request usage, so there is no statement to draw up for it.'));
        this.cardBody.replaceChildren(card);
        return;
      }
      card.appendChild(m.state === 'saved'
        ? div('ax-clead', span('ax-cw', 'Saved'), amount(m.saved, 'd', 'ax-cbig'), span('ax-cp', m.pct + ' of what the run would have used'))
        : div('ax-clead early', span('ax-cw', 'Nothing saved yet'), span('ax-cp', fmtTok(this.data.spent.weighted) + ' spent in ' + plural(m.requests, 'request') + ' · each saver waits for its moment')));
      const st = div('ax-cst');
      for (const r of m.rows) {
        // as on the page, the leader dots run up to the figure (the range note sits just before it)
        const lb = span('ax-lb', span('', r.label));
        const row = div('ax-cr' + (r.cls ? ' ' + r.cls : '') + (r.state ? ' wait' : ''), span('ax-op', r.op), lb);
        if (r.state) row.append(span('ax-state', r.state));
        else {
          lb.append(...nodes(span('ax-dots'), r.note ? span('ax-cnote', r.note) : null, amount(r.amt, r.ev)));
          row.append(span('ax-sh', r.share), mark(r.ev));
        }
        st.appendChild(row);
      }
      card.appendChild(st);
      // one thin proportion bar: flex parts with 2 px gaps, any non-zero part at least 3 px wide
      const bar = div('ax-cbar' + (m.state === 'early' ? ' early' : ''));
      for (const p of m.bar.parts) if (p.v > 0) bar.appendChild(styled(el('i', { class: p.cls }), { flexGrow: String(ratio(p.v, m.bar.base)) }));
      const est = m.bar.parts.some((p) => p.v > 0 && p.cls.includes('est')), sv = m.bar.parts.some((p) => p.v > 0 && p.cls === 'sv');
      card.appendChild(div('ax-cbarw', bar, div('ax-cbarl', ...nodes(m.state === 'early' ? span('', key('spent', 'ring'), 'spent: all of it so far') : span('', key('spent'), 'spent'),
        sv ? span('', key('saved'), 'saved by a saver') : null, est ? span('', key('saved', 'hatch'), 'estimate') : null))));
      card.appendChild(div('ax-cline', span('ax-ck', 'Checks'), span('ax-cv one', m.checks.caught + ' · checks cost ', amount(m.checks.cost, 'm'), ' (' + m.checks.share + ' of spend)')));
      card.appendChild(m.more
        ? div('ax-cline more', span('ax-ck', 'Could save more'), span('ax-cv two', span('', m.more.label + ' is off: ', amount(m.more.amt, 'e'), ' · ' + m.more.pct + ' of the run'), span('ax-cmd', code(m.more.how))))
        : div('ax-cline more', span('ax-ck', 'Could save more'), span('ax-cv two quiet', m.quiet || 'every saver that applies is on')));
      card.appendChild(div('ax-clegend', span('', mark('m'), 'measured'), span('', mark('d'), 'derived'), span('', mark('e'), 'estimate'), span('ax-cprice', 'price-weighted tokens')));
      this.cardBody.replaceChildren(card);
    }

    // ---- the page ----
    buildPage() {
      // both tab strips are built once; a switch only moves the selection (focus never drops to the page)
      const strip = (cls, label, items, pick) => {
        const nav = el('div', { class: cls, role: 'tablist', 'aria-label': label });
        for (const [k, text, attr] of items) nav.appendChild(el('button', { type: 'button', role: 'tab', id: 'ax-' + attr + '-' + k, ['data-' + attr]: k, 'aria-controls': 'ax-panel', onclick: () => pick(k) }, text));
        nav.addEventListener('keydown', (ev) => {
          const all = [...nav.querySelectorAll('button')], i = all.indexOf(document.activeElement);
          if (i < 0 || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(ev.key)) return;
          ev.preventDefault();
          const j = ev.key === 'Home' ? 0 : ev.key === 'End' ? all.length - 1 : (i + (ev.key === 'ArrowRight' ? 1 : all.length - 1)) % all.length;
          all[j].focus();
          all[j].click();
        });
        return nav;
      };
      const tabs = strip('ax-tabs', 'Savings report', [['overview', 'Statement', 'tab'], ['advanced', 'Worked calculations', 'tab']], (k) => this.setTab(k));
      this.advNav = strip('ax-adv', 'Worked calculations', [['mech', 'Savers', 'adv'], ['rework', 'Rework math', 'adv'], ['ledger', 'Request ledger', 'adv'], ['method', 'Method and data', 'adv']],
        (k) => { this.adv = k; this.renderPage(true); this.pageEl.scrollTop = 0; });
      this.advWrap = div('ax-advw', div('ax-col', this.advNav));
      this.pageAsof = div('ax-asof');
      this.pageBody = el('div', { class: 'ax-body', role: 'tabpanel', id: 'ax-panel' });
      this.pageEl = el('div', { class: 'statsPage sx sx-a', id: 'statsPage', role: 'dialog', 'aria-label': 'Savings report', hidden: true },
        el('header', { class: 'ax-head' }, div('ax-headin',
          el('button', { type: 'button', class: 'back', onclick: () => this.closePage() }, '← Back to run'),
          div('ax-title', el('h2', null, 'Savings report'), this.pageAsof), tabs)),
        this.advWrap, this.pageBody);
      document.body.appendChild(this.pageEl);
    }

    renderPage(force) {
      if (!this.page) return;
      const d = this.data;
      // the "as of" line is updated in place; the body is rebuilt only when something it shows has changed
      this.pageAsof.textContent = [this.o.title(), d ? this.asof() : ''].filter(Boolean).join(' · ');
      const k = d ? JSON.stringify([d.spent.requests, d.spent.weighted, d.saved.weighted, d.saved.baseline, this.tab, this.adv, !!d.ledger, d.early.rows.length, d.markers.length,
        d.series.length, d.saved.weighted > 0 ? 0 : Math.floor(d.now / 60), this.recorded()]) : 'none';
      if (!force && (k === this.pageKey || this.pageEl.querySelector('.ax-chart:hover'))) return;
      this.pageKey = k;
      const sel = (sels, name, cur) => {
        for (const tab of this.pageEl.querySelectorAll(sels)) {
          const on = tab.dataset[name] === cur;
          tab.classList.toggle('on', on);
          tab.setAttribute('aria-selected', on ? 'true' : 'false');
          tab.tabIndex = on ? 0 : -1;
          if (on) this.pageBody.setAttribute('aria-labelledby', tab.id);
        }
      };
      sel('.ax-tabs button', 'tab', this.tab);
      const adv = this.tab === 'advanced' && this.recorded();
      this.advWrap.hidden = !adv;
      if (adv) sel('.ax-adv button', 'adv', this.adv);
      const top = this.pageEl.scrollTop;
      untip();
      if (!this.recorded()) {
        this.pageBody.replaceChildren(div('ax-col', el('p', { class: 'ax-lead calm' }, d
          ? 'This run was recorded by an older Bello. It kept no per-request usage, so there is no statement to draw up: nothing here is missing by mistake.'
          : 'Waiting for the first numbers of the run. The statement appears with the first model request.')));
      } else if (this.tab === 'overview') this.renderOverview();
      else this.renderAdvanced();
      this.pageEl.scrollTop = top;
    }

    sect(title, caption, ...body) {
      return el('section', { class: 'ax-sec' }, div('ax-sh2', el('h3', null, title), caption ? span('ax-cap', caption) : null), ...body);
    }

    // one line of a statement: op, label (with leader dots), a note, inner amount, outer amount, share, evidence mark
    // The label spans every empty column up to its amount, so the leader dots run to about 8 px before the figure:
    // inner amounts (the parts) end at the inner column's edge, outer amounts (the totals) at the outer one's.
    line(o) {
      const lb = span('ax-lb', ...nodes(o.keyTone ? key(o.keyTone, o.keyCls) : null, span('ax-lt', o.label), o.sub ? span('ax-ls', o.sub) : null));
      const row = div('ax-r' + (o.cls ? ' ' + o.cls : '') + (o.state ? ' wait' : o.inner ? ' inner' : ' outer'), span('ax-op', o.op || ''), lb);
      if (o.state) {
        row.appendChild(span('ax-state', o.state));
        return row;
      }
      const a = o.amt != null ? amount(o.amt, o.ev) : null;
      lb.append(...nodes(span('ax-dots'), o.note ? span('ax-nt', o.note) : null, a));
      row.append(span('ax-sh', o.share || ''), o.ev && a ? mark(o.ev) : span('ax-ev0'));
      return row;
    }

    renderOverview() {
      const d = this.data, s = d.saved;
      const col = div('ax-col', this.lead(), this.bridge(), this.statement(), this.checksSec(), this.timeSec(), this.moreSec(), this.gapSec(), this.cacheSec(),
        el('p', { class: 'ax-foot' }, 'Every formula with this run\'s numbers put in is under ',
          el('button', { type: 'button', class: 'ax-link', onclick: () => { this.setTab('advanced'); this.pageEl.querySelector('[data-tab="advanced"]').focus(); } }, 'Worked calculations'), '.'));
      this.pageBody.replaceChildren(col);
      this.drawGap(s);
    }

    lead() {
      const d = this.data, s = d.saved;
      if (s.weighted > 0) {
        return el('p', { class: 'ax-lead' }, 'Without Bello\'s savers this run would have used ', amount(fmtTok(s.baseline), 'd', 'b'), '. The savers kept ',
          amount(fmtTok(s.weighted), 'd', 'b g'), ' off the bill, ', el('b', null, share(s.pct)), ', so it used ', amount(fmtTok(d.spent.weighted), 'm', 'b'), '.');
      }
      const n = savers(d);
      return el('p', { class: 'ax-lead' }, 'Nothing saved yet. In ', el('b', null, d.now >= 60 ? fmtDur(Math.floor(d.now / 60) * 60) : 'its first minute'), ' the run has used ', amount(fmtTok(d.spent.weighted), 'm', 'b'),
        ' in ' + plural(d.spent.requests, 'model request') + (n ? '; ' + (n === 1 ? 'the saver that is on waits' : 'the ' + n + ' savers that are on wait') + ' for their moment, as the statement shows.' : '; no saver is on for this run.'));
    }

    // The baseline as one bar: the spent part by role group, then what each saver kept off, with round ticks.
    bridge() {
      const d = this.data, s = d.saved, base = Math.max(1, s.baseline);
      const bar = div('ax-bar'), labels = div('ax-blabels'), brackets = div('ax-bbr'), axis = div('ax-axis'), braces = div('ax-braces');
      const segs = [];
      for (const g of groups(d)) segs.push({ cls: 't-' + g.tone, v: g.v, label: g.label, ev: 'm', tone: g.tone });
      const spentEnd = d.spent.weighted;
      for (const x of s.sources) if (x.v > 0) segs.push({ cls: 'sv' + (x.kind === 'estimate' ? ' est' : ''), v: x.v, label: x.label, ev: evOf(x.kind), lo: x.lo, hi: x.hi });
      let at = 0;
      for (const g of segs) {
        const l = (at / base) * 100, w = (g.v / base) * 100;
        const node = styled(el('i', { class: 'ax-seg ' + g.cls }), { left: l.toFixed(3) + '%', width: `max(1px, calc(${w.toFixed(3)}% - 2px))` });
        hover(node, [[g.label, '· ' + KIND[g.ev]], (g.ev === 'e' ? '≈ ' : '') + fmtTok(g.v) + ' · ' + share(g.v / base) + ' of the baseline' + (g.lo != null ? ' · range ' + fmtTok(g.lo) + '–' + fmtTok(g.hi) : '')]);
        bar.appendChild(node);
        if (w >= 9) labels.appendChild(styled(div('ax-bl', span('ax-bln', g.label), amount((g.ev === 'e' ? '≈' : '') + fmtTok(g.v), g.ev, 'ax-blv')), { left: l.toFixed(3) + '%', maxWidth: `calc(${w.toFixed(3)}% - 6px)` }));
        at += g.v;
      }
      const brace = (from, to, title, value, ev, cls) => styled(div('ax-brace ' + cls, span('ax-brt', title + ' '), amount(value, ev, 'ax-brv')),
        { left: (from / base * 100).toFixed(3) + '%', width: `calc(${((to - from) / base * 100).toFixed(3)}% - 2px)` });
      braces.appendChild(brace(0, spentEnd, 'Spent', fmtTok(spentEnd) + ' · ' + share(spentEnd / base), 'm', 'spent'));
      if (s.weighted > 0) braces.appendChild(brace(spentEnd, base, 'Saved', fmtTok(s.weighted) + ' · ' + share(s.pct), 'd', 'saved'));
      // the switched-off savers act on the coder's context and tool outputs: a dashed bracket for each, ending at the
      // right edge of the coder's part, each in its own lane under the segment labels (they never meet)
      const shown = (d.potential || []).filter((p) => p.shown && p.weighted > 0);
      const coder = segs.find((g) => g.tone === 'work'), coderEnd = coder ? coder.v : spentEnd;
      shown.forEach((p, lane) => {
        const w = Math.min(coderEnd, p.weighted), left = (coderEnd - w) / base * 100;
        const what = p.kind === 'proposal' ? 'Proposed mode, ' + (p.short || p.label) : (p.short || p.label) + ' off';
        // whose spending a saver would cut is said only where the ledger says it: No Need For Context's rows name their
        // thread, the warm cache is the coder's; the distiller's estimate names no role, so its bracket says no more
        const rows = p.id === 'nnc' ? (d.nnc.rows || []) : p.id === 'keepwarm' ? (d.keepWarm.rows || []) : [];
        const coders = rows.length > 0 && rows.every((r) => r.label === 'Coder');
        const node = styled(div('ax-off' + (coderEnd / base < 0.3 ? ' l' : ''), span('ax-offt', what + ' · would cut ≈' + fmtTok(p.weighted) + (coders ? ' from the coder\'s part' : ''))),
          { left: left.toFixed(3) + '%', width: `calc(${(w / base * 100).toFixed(3)}% - 2px)`, top: (2 + lane * 30) + 'px' });
        node.setAttribute('data-ev', 'e');
        brackets.appendChild(node);
      });
      styled(brackets, { height: (shown.length * 30) + 'px' });
      const step = niceStep(base, 5);
      for (let t = 0; t <= base + 1e-6; t += step) axis.appendChild(styled(span('ax-tick', tickTok(t)), { left: (t / base * 100).toFixed(3) + '%' }));
      const legend = div('ax-legend');
      for (const g of groups(d)) legend.appendChild(span('', key(g.tone), g.label));
      if (s.derived > 0 || s.estimated > 0) legend.appendChild(span('ax-lsep'));
      if (s.derived > 0) legend.appendChild(span('', key('saved'), 'kept off by a saver'));
      if (s.estimated > 0) legend.appendChild(span('', key('saved', 'hatch'), 'estimate'));
      if (shown.length) legend.appendChild(span('', key('rev', 'dash'), 'a switched-off saver'));
      return el('figure', { class: 'ax-bridge' }, braces, bar, labels, brackets, axis, legend);
    }

    statement() {
      const d = this.data, s = d.saved, base = Math.max(1, s.baseline);
      // a total that includes the rework estimate says so beside its figure
      const incl = s.estimated > 0 ? 'incl. ≈' + fmtTok(s.estimated) + ' estimate' : '';
      const rows = [this.line({ label: 'Without Bello\'s savers', sub: 'spent + kept off', note: incl, amt: fmtTok(s.baseline), share: '100%', ev: 'd', cls: 'strong' })];
      const parts = [];
      for (const x of s.sources) {
        const est = x.kind === 'estimate';
        if (x.v > 0) parts.push(this.line({ op: '−', label: x.label, inner: true, amt: (est ? '≈' : '') + fmtTok(x.v), ev: evOf(x.kind), share: share(x.v / base),
          sub: est ? (span2(x.lo, x.hi) ? 'range ' + span2(x.lo, x.hi) : '') : x.id === 'triage' ? d.triage.noops + ' of ' + plural(d.triage.calls, 'wake') + ' closed' : x.id === 'se' ? plural(d.se.longWaits, 'long wait') + ' held' : '', keyTone: 'saved', keyCls: est ? 'hatch' : '' }));
        else rows.push(this.line({ op: '−', label: x.label, state: waiting(d, x.id), cls: 'wait' }));
      }
      // the parts that kept something off, then their subtotal under an accountant's rule (no subtotal while nothing is saved)
      if (parts.length) {
        parts[parts.length - 1].classList.add('last');
        rows.push(...parts, this.line({ label: 'Kept off the bill', note: incl, amt: fmtTok(s.weighted), ev: 'd', share: share(s.pct), cls: 'sub', op: '' }));
      }
      rows.push(this.line({ op: '=', label: 'Spent', sub: plural(d.spent.requests, 'request'), amt: fmtTok(d.spent.weighted), ev: 'm', share: share(d.spent.weighted / base), cls: 'strong total' }));
      for (const g of groups(d)) rows.push(this.line({ label: g.label, sub: groupNote(g), inner: true, amt: fmtTok(g.v), ev: 'm', share: share(g.v / base), keyTone: g.tone, cls: 'part' }));
      const legend = div('ax-evlegend', span('', mark('m'), 'measured: read from the run'), span('', mark('d'), 'derived: computed from measured data'), span('', mark('e'), 'estimate: a counterfactual, with its range'));
      return this.sect('The statement', 'price-weighted tokens · share of the ' + fmtTok(s.baseline) + ' baseline', legend, div('ax-st', ...rows));
    }

    checksSec() {
      const d = this.data, e = d.early, rows = [];
      const checks = d.byRole.filter((r) => r.group === 'checks');
      for (const r of checks) rows.push(this.line({ label: r.label, sub: plural(r.n, 'request'), inner: true, amt: fmtTok(r.weighted), ev: 'm', keyTone: toneOf(r), cls: 'part', share: share(ratio(r.weighted, d.spent.weighted)) }));
      if (rows.length) rows[rows.length - 1].classList.add('last');
      rows.push(this.line({ label: 'The checks cost', amt: fmtTok(d.checks.weighted), ev: 'm', share: share(ratio(d.checks.weighted, d.spent.weighted)), cls: 'sub' }));
      const bugs = e.rows, max = Math.max(1, ...bugs.map((r) => r.high || 0));
      // later findings of one adversary report: one cold restart and one review are counted with the first of them
      const with1 = (r) => r.counterfactual === 'handoff' && !(r.high > 0) ? bugs.find((x) => x !== r && x.counterfactual === 'handoff' && x.t === r.t && x.high > 0) || null : null;
      const finds = div('ax-finds');
      for (const r of bugs) {
        const range = div('ax-range');
        range.append(styled(el('i', { class: 'r' }), { left: (r.low / max * 100).toFixed(2) + '%', width: Math.max(0.6, (r.high - r.low) / max * 100).toFixed(2) + '%' }),
          styled(el('i', { class: 'm' }), { left: (r.mid / max * 100).toFixed(2) + '%' }));
        finds.appendChild(div('ax-find', span('ax-ft', fmtT(r.t)), span('ax-fby', r.byLabel || r.by),
          div('ax-fti', el('b', null, r.id ? r.id + ' ' : ''), r.title, r.note ? el('small', null, r.note) : null),
          span('ax-fst st-' + r.outcome, r.outcome), div('ax-fav', range, with1(r) ? span('ax-fr', span('ax-frr', 'counted with ' + with1(r).id))
            : span('ax-fr', amount('≈' + fmtTok(r.mid), 'e'), span('ax-frr', span2(r.low, r.high))))));
      }
      if (!bugs.length) {
        const ready = d.markers.filter((m) => m.kind === 'ready');
        finds.appendChild(el('p', { class: 'ax-calm' }, ready.length ? 'No bug caught. The completion review and the adversary checked the work when the coder declared it ready (' + ready.map((m) => fmtT(m.t)).join(', ') + ').'
          : 'No bug caught yet. The runtime supervisor watches during coding; the completion review and the adversary check when the coder declares the work ready, which has not happened yet.'));
      }
      const head = bugs.length ? div('ax-findh', span('', 'When'), span('', 'Found by'), span('', 'Finding'), span('', 'Status'), span('', 'Rework avoided if found later')) : null;
      const caught = [e.caught ? plural(e.caught, 'bug') + ' caught, ' + e.fixed + ' fixed' : '', e.falseFiltered ? plural(e.falseFiltered, 'false alarm') + ' filtered' : '',
        e.blocked ? plural(e.blocked, 'risky command') + ' blocked' : ''].filter(Boolean).join(' · ') || 'nothing caught yet';
      return this.sect('Checks: cost and catches', 'price-weighted tokens · share of the ' + fmtTok(d.spent.weighted) + ' spend', div('ax-st', ...rows),
        div('ax-subh', span('', 'What they caught'), span('ax-cap', caught)), head, finds);
    }

    timeSec() {
      const d = this.data, t = d.time;
      return this.sect('Time', 'wall time', div('ax-st',
        t.saved >= 1 ? this.line({ label: 'Saved by Smart Execution', sub: 'no poll lag ' + fmtDur(t.lagSec) + ' · parallel tools ' + fmtDur(t.parallelSec), amt: fmtDur(t.saved), ev: 'd', keyTone: 'saved' })
          : this.line({ label: 'Saved by Smart Execution', state: d.se.on ? 'on · no long wait or parallel batch yet' : 'off for this run', cls: 'wait' }),
        t.checksAdded >= 1 ? this.line({ label: 'Added by the checks', sub: 'while the coder waited for them', amt: fmtDur(t.checksAdded), ev: 'm', keyTone: 'rev' })
          : this.line({ label: 'Added by the checks', state: 'the coder has not waited for a check yet', cls: 'wait' })));
    }

    moreSec() {
      const d = this.data, base = Math.max(1, d.saved.baseline), rows = [];
      for (const p of d.potential || []) {
        rows.push(div('ax-more' + (p.shown ? '' : ' small'), span('ax-mk'), div('ax-mt', el('b', null, p.label), span('ax-mq', p.quality + (p.kind === 'proposal' ? ' A mode Bello does not have yet.' : ''))),
          p.kind === 'proposal' ? span('ax-mc quiet', 'proposed mode') : code(p.how),
          span('ax-mv', p.weighted > 0 ? amount('≈' + fmtTok(p.weighted), 'e') : el('span', { class: 'ax-amt quiet', 'data-ev': 'e' }, 'none so far'), span('ax-sh', p.weighted > 0 ? fmtPct(p.pct, 1) : ''), mark('e'),
            p.shown || !(p.weighted > 0) ? null : span('ax-mu', 'under ' + fmtPct(d.P.show) + ' · not offered'))));
      }
      if (!rows.length) rows.push(el('p', { class: 'ax-calm' }, 'Every saver that applies here is on.'));
      return this.sect('Could save more', 'switched-off savers · ≈ what they would have kept off this run · share of ' + fmtTok(base), div('ax-mores', ...rows));
    }

    gapSec() {
      this.gapHost = div('ax-chart');
      const last = this.data.series[this.data.series.length - 1];
      const legend = div('ax-legend', span('', key('base'), 'without savers'), span('', key('spent'), 'spent'), last && last.cumBaseline > last.cumActual ? span('', key('saved', 'wash'), 'kept off the bill') : null,
        this.data.markers.length ? span('', key('rev', 'tick'), 'work declared ready') : null, this.data.early.rows.length ? span('', key('defect', 'dot'), 'bug caught') : null);
      return this.sect('How the gap grew', 'cumulative price-weighted tokens over the run', this.gapHost, legend);
    }

    // The cumulative chart: two lines and the gap between them; end labels never sit on each other (leader lines).
    drawGap() {
      const d = this.data, host = this.gapHost;
      if (!host) return;
      const W = Math.max(480, host.clientWidth || 960), H = 250, L = 52, R = 168, T = 14, B = 26;
      const pts = [{ t: 0, a: 0, b: 0 }].concat(d.series.map((p) => ({ t: p.t, a: p.cumActual, b: p.cumBaseline })));
      const tMax = Math.max(60, d.now, pts[pts.length - 1].t), vTop = Math.max(1, ...pts.map((p) => p.b));
      const step = niceStep(vTop, 5), vMax = Math.ceil(vTop / step) * step;
      const X = (t) => L + (t / tMax) * (W - L - R), Y = (v) => T + (1 - v / vMax) * (H - T - B);
      const root = svg('svg', { width: W, height: H, viewBox: `0 0 ${W} ${H}`, class: 'ax-svg', role: 'img', 'aria-label': 'Cumulative usage with and without the savers' });
      for (let v = 0; v <= vMax + 1e-6; v += step) {
        svg('line', { x1: L, x2: W - R, y1: Y(v), y2: Y(v), class: v ? 'gl' : 'ax' }, root);
        svg('text', { x: L - 8, y: Y(v) + 4, 'text-anchor': 'end', class: 'tk' }, root, tickTok(v));
      }
      const tStep = niceStep(tMax / 60, 6) * 60;
      for (let t = 0; t <= tMax + 1e-6; t += tStep) svg('text', { x: X(t), y: H - 8, 'text-anchor': t ? 'middle' : 'start', class: 'tk' }, root, fmtT(t));
      const path = (f) => pts.map((p, i) => (i ? 'L' : 'M') + X(p.t).toFixed(1) + ' ' + Y(f(p)).toFixed(1)).join(' ');
      svg('path', { d: path((p) => p.b) + ' ' + pts.slice().reverse().map((p) => 'L' + X(p.t).toFixed(1) + ' ' + Y(p.a).toFixed(1)).join(' ') + ' Z', class: 'wash' }, root);
      for (const m of d.markers) svg('line', { x1: X(m.t), x2: X(m.t), y1: T, y2: H - B, class: 'mk' }, root);
      svg('path', { d: path((p) => p.b), class: 'lb' }, root);
      svg('path', { d: path((p) => p.a), class: 'la' }, root);
      const last = pts[pts.length - 1];
      for (const r of d.early.rows) {
        const near = pts.reduce((a, p) => Math.abs(p.t - r.t) < Math.abs(a.t - r.t) ? p : a, pts[0]);
        const c = svg('circle', { cx: X(r.t), cy: Y(near.a), r: 4, class: 'bug' }, root);
        svg('title', null, c, (r.id ? r.id + ': ' : '') + r.title + ' · ' + fmtT(r.t));
      }
      for (const [v, cls] of [[last.b, 'eb'], [last.a, 'ea']]) svg('circle', { cx: X(last.t), cy: Y(v), r: 4, class: cls }, root);
      // end labels: wanted at their line's end, pushed apart to 30 px, joined to the end by a leader line when moved
      const labs = [{ y: Y(last.b), t1: 'Without savers', t2: fmtTok(last.b) }, { y: Y(last.a), t1: 'Spent', t2: fmtTok(last.a) }];
      if (last.b - last.a > 0) labs.push({ y: (Y(last.b) + Y(last.a)) / 2, t1: 'Kept off', t2: fmtTok(last.b - last.a), g: true });
      labs.sort((p, q) => p.y - q.y);
      const gap = 30;
      for (let i = 0; i < labs.length; i++) labs[i].ly = Math.max(labs[i].y, i ? labs[i - 1].ly + gap : T + 8);
      const over = labs.length ? labs[labs.length - 1].ly - (H - B - 6) : 0;
      if (over > 0) for (const l of labs) l.ly -= over;
      for (let i = 1; i < labs.length; i++) if (labs[i].ly < labs[i - 1].ly + gap) labs[i].ly = labs[i - 1].ly + gap;
      const lx = X(last.t) + 22;
      for (const l of labs) {
        if (Math.abs(l.ly - l.y) > 1) svg('path', { d: `M${X(last.t) + 7} ${l.y.toFixed(1)} L${lx - 12} ${l.y.toFixed(1)} L${lx - 4} ${l.ly.toFixed(1)}`, class: 'leader' }, root);
        else svg('line', { x1: X(last.t) + 7, x2: lx - 4, y1: l.y, y2: l.y, class: 'leader' }, root);
        svg('text', { x: lx, y: l.ly - 2, class: 'el' + (l.g ? ' kept' : '') }, root, l.t1);
        svg('text', { x: lx, y: l.ly + 12, class: 'ev2' }, root, l.t2);
      }
      host.replaceChildren(root);
    }

    cacheSec() {
      const d = this.data, kw = d.keepWarm;
      const rows = [
        this.line({ label: 'Input served from the cache', sub: 'a cache read costs ' + d.P.w.read + ' of fresh input', amt: fmtPct(d.cacheHit, 1), ev: 'm' }),
        this.line({ label: 'Full rebuilds after a pause', sub: 'a pause over ' + fmtDur(d.P.cacheTtl) + ' re-writes the context', amt: String(d.rebuilds), ev: 'm' }),
      ];
      if (kw.rows.length) {
        const sum = (f) => kw.rows.reduce((a, r) => a + (r[f] || 0), 0);
        rows.push(this.line({ label: 'Keep the cache warm (a proposed mode)', sub: 'pings would cost ' + fmtTok(sum('pingCost')), amt: '≈' + fmtTok(sum('extra')), ev: 'e', cls: 'part' }));
      }
      return this.sect('Cache', 'measured', div('ax-st', ...rows));
    }

    // ---- Worked calculations: Savers, Rework math, Request ledger, Method and data ----
    renderAdvanced() {
      const body = this.adv === 'mech' ? this.wMech() : this.adv === 'rework' ? this.wRework() : this.adv === 'ledger' ? this.wLedger() : this.wMethod();
      this.pageBody.replaceChildren(div('ax-col', body));
    }

    // an equation set as statement lines
    calc(lines) { return div('ax-st calc', ...lines.map((o) => this.line(o))); }
    eq(text) { return el('div', { class: 'ax-eq' }, text); }
    rounded() { return el('p', { class: 'ax-note' }, 'Figures rounded to four digits for display; every total is computed from the exact values.'); }
    sum(label, text, ev) { return div('ax-sum', span('', label), amount(text, ev), mark(ev)); }
    table(head, rows, empty) {
      const t = el('table', { class: 'ax-t' });
      t.appendChild(el('tr', null, ...head.map((h) => { const c = typeof h === 'string' ? h : h[0]; return el('th', { class: typeof h === 'string' ? '' : 'n' }, ...(Array.isArray(c) ? c : [c])); })));
      for (const r of rows) t.appendChild(el('tr', null, ...r.map((c, i) => { const td = el('td', { class: typeof head[i] === 'string' ? '' : 'n' }); td.append(...(Array.isArray(c) ? c : [c]).filter((x) => x != null)); return td; })));
      if (!rows.length) t.appendChild(el('tr', { class: 'empty' }, el('th', { colspan: head.length, class: 'emptycell' }, empty || 'Nothing yet.')));
      return t;
    }

    wMech() {
      const d = this.data, P = d.P, tr = d.triage, se = d.se;
      const triage = this.sect('Cheap triage', tr.on ? 'on · derived' : 'off for this run',
        this.eq('net = wakes closed without a full review × average full review − all triage calls'),
        !tr.calls ? el('p', { class: 'ax-calm' }, tr.on ? 'Triage has screened no wake yet. The first wake the small model screens fills these lines in.' : 'Cheap triage is off for this run: every wake went to the full runtime supervisor.') : this.calc([
          { label: 'Wakes closed without a full review', sub: 'of ' + tr.calls + ' screened · ' + tr.escalations + ' escalated', amt: String(tr.noops), inner: true, ev: 'm' },
          { op: '×', label: 'Average full review', sub: tr.avgSource === 'measured' ? 'measured' : 'no full review ran: the skipped packets at the cache-write price', amt: prec(tr.avgFull), inner: true, ev: 'd', cls: 'last' },
          { op: '=', label: 'Gross', amt: prec(tr.gross), ev: 'd' },
          { op: '−', label: 'The triage calls', sub: plural(tr.calls, 'call'), amt: prec(tr.cost), ev: 'm' },
          { op: '=', label: 'Cheap triage kept off', amt: prec(tr.weighted), ev: 'd', cls: 'strong total' },
        ]), tr.calls ? this.rounded() : null);
      const waits = se.waits.map((w) => [mono(fmtT(w.t)), w.label, w.kind === 'subagents' ? 'subagents' : 'a command', fmtDur(w.dur), String(w.polls), amount(prec(w.weighted), 'd')]);
      const sum = se.waits.length ? se.waits.map((w) => prec(w.weighted)).join(' + ') + ' = ' + prec(se.weighted) : '';
      const seSec = this.sect('Smart Execution', se.on ? 'on · derived' : 'off for this run',
        this.eq(`per long wait: ⌊wait ÷ ${P.pollInterval} s⌋ polls × (context × ${P.w.read} + ${P.pollMsg} × ${P.w.write} + ${P.pollOut} × ${P.w.out})`),
        el('p', { class: 'ax-note' }, `A plain agent backgrounds a command over ${fmtDur(P.backgroundAfter)} (or a wait for subagents) and polls it every ${fmtDur(P.pollInterval)}; every poll re-sends the whole context. Smart Execution waits without model calls.`),
        this.table(['When', 'Thread', 'Waited for', ['Wait'], ['Polls'], [nodes(mark('d'), ' Kept off')]], waits, se.on ? 'No wait over ' + fmtDur(P.backgroundAfter) + ' yet.' : 'Smart Execution is off for this run.'),
        sum ? this.sum('Sum', sum, 'd') : null,
        !(se.batches || d.time.lagSec) ? el('p', { class: 'ax-note' }, 'Time: no parallel batch and no long wait yet.') : el('p', { class: 'ax-note' }, `Time: ${plural(se.batches, 'parallel batch').replace('batchs', 'batches')} saved ${fmtDur(se.parallelSec)} (per batch the sum of the durations minus the longest); no poll lag saved ${fmtDur(d.time.lagSec)} (half a poll interval per long wait).`));
      const ds = d.distiller, kinds = ds.kinds || [];
      const dist = this.sect('Log distiller', ds.on ? 'on · derived' : 'off · what it would have cut · estimate',
        this.eq(`per output: (original − kept) × (${P.w.write} + ${P.w.read} × (later requests − 1))`),
        ds.on ? this.calc([{ label: 'Tokens cut', amt: fmtTok(ds.cut), ev: 'm', inner: true }, { op: '=', label: 'Kept off', amt: fmtTok(ds.weighted), ev: 'd', cls: 'strong total' }])
          : this.table(['Kind of tool', ['Outputs'], ['Original'], ['Keeps'], ['Avg re-sends'], [nodes(mark('e'), ' Would keep off')]],
            kinds.map((k) => [k.kind, String(k.n), fmtTok(k.orig), fmtPct(k.keep), (k.n ? k.resends / k.n : 0).toFixed(1), amount('≈' + prec(k.weighted), 'e')]), 'No tool output it would shorten yet.'),
        !ds.on && kinds.length ? this.sum('Sum', kinds.map((k) => '≈' + prec(k.weighted)).join(' + ') + ' = ≈' + prec(ds.weighted), 'e') : null,
        ds.on ? null : el('p', { class: 'ax-note' }, 'The kept shares are assumptions per kind of tool until a run with the distiller on measures them.'));
      const nn = d.nnc;
      const nnc = this.sect('No Need For Context', nn.on ? 'on · derived' : 'off · a replay of the recorded context · estimate',
        el('p', { class: 'ax-note' }, `Threshold ${fmtTok(P.nnc.threshold)}, tail kept ${fmtTok(P.nnc.retain)}; the summary call and the cache rebuild are subtracted.`),
        this.table(['Thread', nn.on ? 'Fired at' : 'Would fire at', ['Before'], ['After'], ['Its cost']], nn.rows.map((r) => [r.label, mono(fmtT(r.t)), fmtTok(r.before), fmtTok(r.after), fmtTok(r.cost)]),
          'No role has reached the threshold yet (the coder is at ' + fmtTok(nn.coderCtx) + ').'),
        this.sum(nn.on ? 'Net' : 'Net, would keep off', (nn.on ? '' : '≈') + fmtTok(nn.weighted), nn.on ? 'd' : 'e'));
      return div('ax-adv-body', triage, seSec, dist, nnc);
    }

    wRework() {
      const d = this.data, P = d.P, e = d.early, max = Math.max(1, ...e.rows.map((r) => r.high || 0)), R = P.rework;
      const ready = d.markers.filter((m) => m.kind === 'ready').map((m) => fmtT(m.t));
      const three = (f) => prec(f(R.low)) + ' / ' + prec(f(R.mid)) + ' / ' + prec(f(R.high));
      const avoided = (r) => ({ op: '=', label: 'Avoided', sub: 'low · mid · high', note: prec(r.low) + ' · ' + prec(r.mid) + ' · ' + prec(r.high), amt: '≈' + prec(r.mid), ev: 'e', cls: 'strong total' });
      // each finding gets only the lines of its own formula
      const lines = (r) => {
        if (r.kind === 'false') return [
          { label: 'Average measured fix', sub: 'over the fixed findings', amt: prec(e.meanFix), ev: 'd', inner: true },
          { op: '×', label: 'Share of one repair cycle', sub: '0.5 / 1 / 1.5', note: prec(r.low) + ' / ' + prec(r.mid) + ' / ' + prec(r.high), amt: '1', inner: true, cls: 'last' },
          avoided(r)];
        if (r.counterfactual === 'readiness') return [
          { label: 'Fix turns k', amt: String(r.k), ev: 'm', inner: true },
          { op: '×', label: 'Context added ΔS', sub: 'until the completion review', amt: prec(r.dS), ev: 'm', inner: true },
          { op: '×', label: 'Cache-read weight', amt: String(P.w.read), inner: true, cls: 'last' },
          { op: '=', label: 'Reload', amt: prec(r.reload), ev: 'd' },
          { op: '+', label: 'Redone work ρ × W', sub: 'W ' + prec(r.depW) + (r.depN ? ' over ' + plural(r.depN, 'request') : '') + ' · ρ ' + R.low + ' / ' + R.mid + ' / ' + R.high,
            note: three((x) => x * r.depW), amt: prec(R.mid * r.depW), ev: 'e' },
          avoided(r)];
        const review = r.high - r.low;
        return [
          { label: 'Cold rebuild', sub: 'the task and the files at the cache-write price', amt: prec(r.rebuild || 0), ev: 'd' },
          { op: '+', label: 'One more review × 0 / 0.5 / 1', sub: 'one review ' + prec(review), note: '0 / ' + prec(review / 2) + ' / ' + prec(review), amt: prec(r.mid - r.low), ev: 'e' },
          avoided(r)];
      };
      const where = (r) => r.kind === 'false' ? 'rejected by the findings checker, so it never cost a repair cycle'
        : r.counterfactual === 'readiness' ? 'otherwise it would have surfaced at the completion review' + (ready.length ? ' (' + ready[0] + ')' : '') : 'otherwise it would have surfaced after handoff';
      const blocks = e.rows.map((r) => {
        const head = div('ax-rwh', el('b', null, (r.id || '') + ' '), span('', r.title), span('ax-cap', 'found ' + fmtT(r.t) + ' by ' + (r.byLabel || r.by) + ' · ' + where(r)));
        if (r.counterfactual === 'handoff' && !(r.high > 0)) {
          const first = e.rows.find((x) => x !== r && x.counterfactual === 'handoff' && x.t === r.t && x.high > 0);
          return el('article', { class: 'ax-rw' }, head, el('p', { class: 'ax-note' }, 'Counted with ' + (first && first.id ? first.id + ', ' : '') + 'the first finding of the same report: one cold restart and at most one more review cover every finding of a report.'));
        }
        const range = div('ax-range wide');
        range.append(styled(el('i', { class: 'r' }), { left: (r.low / max * 100).toFixed(2) + '%', width: Math.max(0.6, (r.high - r.low) / max * 100).toFixed(2) + '%' }),
          styled(el('i', { class: 'm' }), { left: (r.mid / max * 100).toFixed(2) + '%' }));
        return el('article', { class: 'ax-rw' }, head, this.calc(lines(r)), div('ax-rwr', span('ax-cap', '0'), range, span('ax-cap', fmtTok(max))));
      });
      if (!blocks.length) blocks.push(el('p', { class: 'ax-calm' }, 'No bug caught yet, so there is nothing to work out. Each finding will get its own worked lines here.'));
      else blocks.push(this.rounded());
      return div('ax-adv-body',
        this.sect('Rework avoided, finding by finding', 'estimate · always with its range', ...blocks),
        this.sect('The formulas', '',
          this.eq(`would have surfaced at the completion review:   avoided = k · ΔS · ${P.w.read} + ρ · W      ρ = ${R.low} / ${R.mid} / ${R.high}`),
          this.eq('would have surfaced after handoff:              avoided = cold rebuild + 0 / 0.5 / 1 × one more review'),
          this.eq(`a false alarm:                                  avoided = 0.5 / 1 / 1.5 × the average measured fix (${fmtTok(e.meanFix)})`),
          el('p', { class: 'ax-note' }, 'The fix itself is paid in both worlds, so it is not counted. ΔS is the context that piled up between the catch and the moment the defect would otherwise surface; W is the spend of later requests that touched the files the fix changed; ρ is the share of that work redone, the one free parameter, so the range is shown everywhere.')));
    }

    wLedger() {
      const rows = this.data.ledger || [], usd = rows.some((r) => r.usd != null);
      const roles = new Map(this.data.byRole.map((r) => [r.label, toneOf(r)]));
      const max = Math.max(1, ...rows.map((r) => r.weighted || 0));
      const head = ['Time', 'Role', 'Model', ['Input'], ['Cache read'], ['Cache write'], ['Output'], [nodes(mark('m'), ' Weighted')], 'Of the largest'].concat(usd ? [['≈ $']] : [], ['Tag']);
      const perTurn = rows.some((r) => r.out == null || r.outOf === 'turn');
      const out = (r) => r.out == null ? span('quiet', '—') : r.outOf === 'turn' ? [span('quiet', 'turn '), fmtTok(r.out)] : fmtTok(r.out);
      const model = (m) => m ? el('span', { class: 'quiet', title: m }, m.replace(/^claude-/, '')) : '';
      const t = this.table(head, rows.map((r) => [mono(fmtT(r.t)), [key(roles.get(r.role) || 'work'), r.role], model(r.model), fmtTok(r.input), fmtTok(r.read), fmtTok(r.write), out(r),
        amount(fmtTok(r.weighted), 'm'), span('ax-wbar', styled(el('i'), { width: Math.max(1, r.weighted / max * 100).toFixed(1) + '%', '--c': C[roles.get(r.role) || 'work'] }))]
        .concat(usd ? [r.usd != null ? r.usd.toFixed(3) : ''] : [], [r.tag ? span('ax-tag', r.tag) : ''])), this.data.ledger ? 'No request yet.' : 'Loading the ledger…');
      t.classList.add('ledger');
      return div('ax-adv-body', this.sect('Request ledger', 'the last ' + plural(rows.length, 'request') + ' · newest first · measured', div('ax-scroll', t),
        perTurn ? el('p', { class: 'ax-note' }, 'Claude Code reports output once per turn, not per request. "turn" marks a turn\'s whole output, shown at its last request; the other requests of that turn show a dash. The weighted column counts that output once, in the marked row.') : null));
    }

    wMethod() {
      const P = this.data.P;
      const term = (name, ...text) => div('ax-def', el('dt', null, name), el('dd', null, ...text));
      const src = [
        ['Spent, by role and model', 'm', 'a context record per request (fresh input, cache read, cache write) and the turn\'s output'],
        ['Cheap triage', 'd', 'the triage and full runtime review records; the triage threads\' own usage'],
        ['Smart Execution', 'd', 'batch records, command durations, waits for subagents'],
        ['Log distiller', 'd / e', 'on: bytes before and after; off: tool output sizes with assumed kept shares'],
        ['No Need For Context', 'd / e', 'on: compaction records; off: a replay of the recorded context'],
        ['Findings and rework', 'e', 'reviews that stepped in, the findings checker\'s kept and rejected claims; ρ is a range'],
      ];
      return div('ax-adv-body',
        this.sect('Evidence marks', '', div('ax-evlegend col', span('', mark('m'), el('b', null, 'measured'), ' read from the run: usage, requests, times, the cache'),
          span('', mark('d'), el('b', null, 'derived'), ' computed from measured data with a stated assumption: what the savers that are on kept off'),
          span('', mark('e'), el('b', null, 'estimate'), ' a counterfactual with a range: rework avoided, the switched-off savers'),
          span('', key('saved', 'hatch'), el('b', null, 'hatched'), ' an estimate in a bar'), span('', key('rev', 'dash'), el('b', null, 'dashed'), ' a saver that is switched off'))),
        this.sect('Definitions', '', el('dl', { class: 'ax-defs' },
          term('Price-weighted tokens', `Every amount on this page. Weights: fresh input ${P.w.fresh}, cache write ${P.w.write}, cache read ${P.w.read}, output ${P.w.out}. A raw count would be dominated by cheap cache reads.`),
          term('Without savers (the baseline)', 'spent + kept off by the savers that are on (derived) + rework avoided (estimate).'),
          term('Saved %', 'kept off ÷ (spent + kept off). The checks are not subtracted: they buy quality, and their cost is shown next to what they caught.'),
          term('Shown only when it matters', `A switched-off saver is offered on the badge and the card only above ${fmtPct(P.show)} of the run.`))),
        this.sect('Where the data comes from', '', this.table(['Number', 'Kind', 'Source'], src.map((r) => [el('b', null, r[0]), r[1].split(' / ').flatMap((x, i) => i ? [' / ', mark(x)] : [mark(x)]), span('quiet', r[2])]))));
    }
  }

  DESIGNS.a = StatsA;
}
// ==== concept A: end ====


// ==== concept B: begin ====
// Concept B, "The run, minute by minute": the savings and the checks told along the run's time axis, like the map
// itself. The gap between "without savers" and "actual" opens at moments, and each moment is explained where it happens.
{
  const C = { blue: '#5EC8FF', grey: '#AEB6C1', amber: '#FFC266', green: '#63DB98', red: '#FF8E9C', base: '#A9B1BC', muted: '#8C95A2' };
  const trim = (x) => String(+x.toFixed(2));
  const tickTok = (v) => v >= 1e6 ? trim(v / 1e6) + 'M' : v >= 1e3 ? trim(v / 1e3) + 'K' : String(Math.round(v));
  const minsIn = (s) => (s < 60 ? Math.max(0, Math.round(s)) + ' s' : Math.floor(s / 60) + ' min') + ' in';
  const triLabelOf = (d) => (d.byRole.find((r) => r.id === 'triage') || {}).label || 'Cheap triage';
  const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : '');
  // every number says what kind it is: a filled dot measured, a ring derived, a dashed ring (and ≈) an estimate
  const mark = (kind, node) => { node.setAttribute('data-ev', kind); node.classList.add('ek', 'ek-' + kind); return node; };
  const val = (kind, text, cls) => mark(kind, el('span', { class: 'bv' + (cls ? ' ' + cls : '') }, text));
  const key = (k) => el('i', { class: 'key key-' + k, 'aria-hidden': 'true' });
  const evHead = (text, kind) => [mark(kind, el('span', null, text))];
  // inside svg the html ::after marks do not render: an svg number carries its mark as a glyph
  const EVG = { m: '\u25CF', d: '\u25CB', e: '\u25CC' };
  const evText = (kind, t) => { mark(kind, t); if (/\d/.test(t.textContent)) svg('tspan', { class: 'evg evg-' + kind, dx: 4 }, t, EVG[kind]); return t; };
  // the time axis ends on a round step past now: a live run's curves grow to the right instead of rescaling on every refresh
  function snapT(now) {
    const T = Math.max(now || 0, 60), steps = [60, 120, 300, 600, 900, 1200, 1800, 3600, 7200];
    const step = steps.find((x) => T / x <= 8) || 7200;
    return Math.ceil(T / step - 1e-6) * step;
  }
  const tickAnchor = (t, x, xmax) => (t === 0 ? 'start' : x > xmax - 18 ? 'end' : 'middle');

  function niceStep(raw) {
    if (!(raw > 0)) return 1;
    const p = Math.pow(10, Math.floor(Math.log10(raw))), f = raw / p;
    return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * p;
  }
  function yAxis(vmax, n) {
    const step = niceStep(Math.max(vmax, 1000) / n), top = Math.max(step, Math.ceil(vmax / step) * step), ticks = [];
    for (let v = 0; v <= top + step / 2; v += step) ticks.push(v);
    return { top, ticks };
  }
  function xTicks(T, n) {
    const steps = [60, 120, 300, 600, 900, 1200, 1800, 3600, 7200];
    const step = steps.find((s) => T / s <= n) || 7200, out = [];
    for (let t = 0; t <= T + 1; t += step) out.push(t);
    return out;
  }
  // labels that would collide are pushed apart; their leader lines keep pointing at the true value
  function spread(items, gap, lo, hi) {
    items.sort((a, b) => a.y - b.y);
    for (const it of items) it.ly = it.y;
    for (let pass = 0; pass < 40; pass++) {
      let moved = false;
      for (let i = 1; i < items.length; i++) {
        const dy = items[i].ly - items[i - 1].ly;
        if (dy < gap - 0.01) { const push = (gap - dy) / 2; items[i - 1].ly -= push; items[i].ly += push; moved = true; }
      }
      for (const it of items) it.ly = Math.max(lo, Math.min(hi, it.ly));
      if (!moved) break;
    }
    return items;
  }
  const roleKind = (r) => (!r ? 'coder' : r.group === 'coder' ? 'coder' : r.group === 'subagents' ? 'sub'
    : r.id === 'triage' ? 'tri' : r.id === 'supervisor' ? 'sup' : 'rev');
  const KIND_COLOR = { coder: C.blue, sub: C.blue, rev: C.grey, sup: C.amber, tri: C.amber };
  const roleColor = (r) => KIND_COLOR[roleKind(r)];

  // ---- what happened when: the moments the chart numbers ----
  function gapMoments(d) {
    const s = d.series || [], derived = d.saved.derived || 0, out = [];
    let prev = 0, pt = 0;
    const steps = s.map((p) => { const g = p.cumBaseline - p.cumActual, o = { t0: pt, t1: p.t, v: g - prev }; prev = g; pt = p.t; return o; });
    const ledger = d.ledger || [];
    const first = ledger.length ? Math.min(...ledger.map((r) => r.t)) : Infinity;
    const triLabel = triLabelOf(d), base = Math.max(1, derived), runs = [];
    let cur = null;
    for (const o of steps) {  // consecutive samples that widen the gap make one window
      if (o.v > 0.02 * base) { if (cur && cur.t1 === o.t0) { cur.t1 = o.t1; cur.v += o.v; } else { cur = { t0: o.t0, t1: o.t1, v: o.v }; runs.push(cur); } } else cur = null;
    }
    for (const x of runs.filter((o) => o.v >= 0.12 * base).sort((a, b) => b.v - a.v).slice(0, 3)) {
      const parts = ['samples ' + fmtT(x.t0) + '\u2013' + fmtT(x.t1)];
      const held = (d.se.waits || []).filter((w) => w.t < x.t1 && w.t + w.dur > x.t0);
      if (d.ledger && x.t0 >= first - 1) {
        const n = ledger.filter((r) => r.role === triLabel && r.t > x.t0 && r.t <= x.t1).length;
        if (n) parts.push(plural(n, 'triage call'));
      }
      if (held.length) parts.push('a held wait');
      out.push({ t: x.t1, t0: x.t0, kind: 'gap', mark: 'gap', who: 'Gap', title: 'The gap grew by ' + fmtTok(x.v), sub: parts.join(' · '), amount: x.v, ev: 'd', share: true });
    }
    return out;
  }
  function moments(d, gaps) {
    const out = [];
    for (const w of d.se.waits || []) {
      out.push({ t: w.t, end: w.t + w.dur, kind: 'se', mark: 'se', who: 'Smart Execution',
        title: w.kind === 'subagents' ? 'Waited for subagents without polling' : 'Held a ' + fmtDur(w.dur) + ' command without polling',
        sub: fmtDur(w.dur) + ' · ' + plural(w.polls, 'poll') + ' not sent · ' + w.label, amount: w.weighted, ev: 'd' });
    }
    for (const r of d.early.rows || []) {
      const bug = r.kind !== 'false';
      out.push({ t: r.t, kind: 'find', mark: bug ? 'find' : 'false', who: r.byLabel || cap(r.by),
        title: (r.byLabel || cap(r.by)) + (bug ? ' found a bug' : ' raised a false alarm') + (r.outcome ? ' · ' + r.outcome : ''),
        sub: r.title, amount: bug ? r.mid : null, ev: 'e', approx: true, fixedAt: r.fixedAt, confirmedAt: r.confirmedAt, outcome: r.outcome });
    }
    for (const m of d.markers || []) out.push({ t: m.t, kind: 'ready', mark: 'ready', who: 'Coder', title: 'Coder declared the work ready', sub: 'the completion review and the adversary check the work' });
    for (const x of d.blocked || []) out.push({ t: x.t, kind: 'block', mark: 'block', who: 'Approval', title: 'Risky command blocked', sub: x.title || 'a command' });
    for (const r of (d.keepWarm && d.keepWarm.rows) || []) {
      out.push({ t: r.t, kind: 'cache', mark: 'cache', who: 'Cache', title: 'Cache rebuilt after a ' + dur(r.gap) + ' pause', sub: r.label + ' · ' + fmtTok(r.size) + ' written again', amount: r.extra, ev: 'm', cost: true });
    }
    for (const r of d.nnc.rows || []) {
      out.push({ t: r.t, kind: 'nnc', mark: d.nnc.on ? 'nnc-on' : 'nnc', who: 'No Need For Context',
        title: d.nnc.on ? 'No Need For Context compressed ' + r.label : 'No Need For Context would fire here (off)',
        sub: r.label + ' context ' + fmtTok(r.before) + ' → ' + fmtTok(r.after) + ' · its cost ' + fmtTok(r.cost), ev: d.nnc.on ? 'd' : 'e' });
    }
    if (gaps) out.push(...gapMoments(d));
    return out.sort((a, b) => a.t - b.t);
  }
  // what each saver waits for, while it has nothing to show yet
  function waitsFor(d) {
    const P = d.P, tr = d.triage, rows = [];
    rows.push(['se', 'Smart Execution', d.se.on ? (d.se.longWaits ? plural(d.se.longWaits, 'long wait') + ' held' : 'on · saves on waits over ' + fmtDur(P.backgroundAfter) + ' · no such wait yet') : 'off for this run']);
    rows.push(['tri', 'Cheap triage', tr.on ? (tr.calls ? plural(tr.calls, 'wake') + ' screened · ' + tr.noops + ' closed' : 'on · saves when it closes a supervisor wake · no wake yet') : 'off for this run']);
    rows.push(['ready', 'Checks', d.markers.length ? 'the work was declared ready at ' + fmtT(d.markers[0].t) : 'the completion review and the adversary run when the coder declares the work ready · not yet']);
    rows.push(['nnc', 'No Need For Context', (d.nnc.on ? 'on' : 'off') + ' · fires past ' + fmtTok(P.nnc.threshold) + ' of context · the coder is at ' + fmtTok(d.nnc.coderCtx)]);
    return rows;
  }

  // ---- the figure: two cumulative lines, the gap as a wash, end labels with leader lines ----
  function drawRun(host, d, o) {
    const W = Math.max(300, Math.floor(o.width || host.clientWidth || 600)), H = o.height;
    const L = o.padL, R = o.padR, top = o.padT, pb = o.padB, pw = W - L - R, ph = H - top - pb;
    const T = snapT(d.now);
    const X = (t) => L + (Math.max(0, Math.min(t, T)) / T) * pw;
    const pts = [[0, 0, 0]].concat((d.series || []).map((p) => [p.t, p.cumActual, p.cumBaseline]));
    const last = pts[pts.length - 1], saved = Math.max(0, last[2] - last[1]);
    const ya = yAxis(Math.max(last[2], last[1], 1), o.yTicks || 4);
    const Y = (v) => top + ph - (v / ya.top) * ph;
    const root = svg('svg', { width: W, height: H, viewBox: `0 0 ${W} ${H}`, class: 'bx-svg', role: 'img', 'aria-label': o.label || 'Usage over the run' });
    for (const v of ya.ticks) {
      svg('line', { x1: L, x2: L + pw, y1: Y(v), y2: Y(v), class: v ? 'g' : 'ax' }, root);
      svg('text', { x: L - 8, y: Y(v) + 3.5, 'text-anchor': 'end', class: 'tk' }, root, tickTok(v));
    }
    for (const t of xTicks(T, o.xTicks || 6)) {
      svg('line', { x1: X(t), x2: X(t), y1: top + ph, y2: top + ph + 4, class: 'ax' }, root);
      svg('text', { x: X(t), y: top + ph + 16, 'text-anchor': tickAnchor(t, X(t), L + pw), class: 'tk' }, root, fmtT(t));
    }
    const bands = svg('g', null, root);
    const P = (i) => pts.map((p) => `${X(p[0]).toFixed(1)},${Y(p[i]).toFixed(1)}`);
    if (saved > 0) {
      svg('polygon', { points: P(2).concat(P(1).reverse()).join(' '), class: 'wash' }, root);
      svg('polyline', { points: P(2).join(' '), class: 'ln-base' }, root);
    }
    svg('polyline', { points: P(1).join(' '), class: 'ln-act' }, root);
    const ex = X(last[0]);
    if (saved > 0) svg('circle', { cx: ex, cy: Y(last[2]), r: 3.5, class: 'dot-base' }, root);
    svg('circle', { cx: ex, cy: Y(last[1]), r: 3.5, class: 'dot-act' }, root);
    // end labels: never drawn on top of each other
    const items = [{ y: Y(last[1]), k: 'act', name: 'Actual', v: fmtTok(last[1]), ev: 'm' }];
    if (saved > 0) {
      items.push({ y: Y(last[2]), k: 'base', name: o.short ? 'Without' : 'Without savers', v: fmtTok(last[2]), ev: 'd' });
      items.push({ y: (Y(last[2]) + Y(last[1])) / 2, k: 'gap', name: 'Saved', v: fmtTok(saved) + (o.short ? '' : ' · ' + fmtPct(d.saved.pct, 1)), ev: 'd' });
    }
    spread(items, o.labelGap || 15, top + 4, top + ph);
    const lx = ex + 16;
    for (const it of items) {
      svg('path', { d: `M${ex + 5} ${it.y.toFixed(1)} L${ex + 11} ${it.y.toFixed(1)} L${lx - 3} ${it.ly.toFixed(1)}`, class: 'leader' }, root);
      if (it.k === 'gap') svg('rect', { x: lx, y: it.ly - 4, width: 8, height: 8, rx: 2, class: 'key-gap-s' }, root);
      else svg('line', { x1: lx, x2: lx + 9, y1: it.ly, y2: it.ly, class: it.k === 'act' ? 'ln-act' : 'ln-base' }, root);
      const tx = svg('text', { x: lx + 14, y: it.ly + 4, class: 'endl' }, root);
      if (!o.short) svg('tspan', { class: 'nm' }, tx, it.name + ' ');
      svg('tspan', { class: 'v' }, tx, it.v);
      evText(it.ev, tx);
    }
    if (saved <= 0 && o.empty) svg('text', { x: L + 10, y: top + 14, class: 'tk note' }, root, o.empty);
    host.replaceChildren(root);
    return { root, bands, X, Y, T, L, pw, top, ph, W, pts };
  }

  // a lane of marks on the run's time axis (the card's event lane, the overview's rows)
  function laneMarks(g0, list, X, y, h) {
    const readies = list.filter((e) => e.kind === 'ready').map((e) => [X(e.t), e.t]);
    for (const e of list) {
      const x = X(e.t), g = svg('g', { class: 'lm' }, g0);
      if (e.title) hover(g, tipLines(e));
      if (e.kind === 'se') {
        const x2 = Math.max(x + 3, X(e.end));
        svg('rect', { x, y: y + h / 2 - 3, width: x2 - x, height: 6, rx: 3, class: 'm-se' }, g);
      } else if (e.kind === 'find') {
        if (e.fixedAt > e.t) {
          let fx = X(e.fixedAt);
          const q = readies.find((r) => Math.abs(r[0] - fx) < 8);  // a ready flag on the same spot: the ring steps aside, keeping the order in time
          if (q) fx = e.fixedAt <= q[1] ? q[0] - 8 : q[0] + 9;
          svg('line', { x1: x, x2: fx, y1: y + h / 2, y2: y + h / 2, class: 'm-fixline' }, g);
          svg('circle', { cx: fx, cy: y + h / 2, r: 3.5, class: 'm-fixed' }, g);
        }
        svg('circle', { cx: x, cy: y + h / 2, r: 4, class: e.mark === 'false' ? 'm-false' : 'm-find' }, g);
      } else if (e.kind === 'ready') {
        svg('path', { d: `M${x} ${y + 2} V${y + h - 2} M${x} ${y + 2} h6 l-2 3 l2 3 h-6`, class: 'm-ready' }, g);
      } else if (e.kind === 'block') {
        svg('path', { d: `M${x - 3.5} ${y + h / 2 - 3.5} l7 7 M${x + 3.5} ${y + h / 2 - 3.5} l-7 7`, class: 'm-block' }, g);
      } else if (e.kind === 'cache') {
        svg('rect', { x: x - 1.5, y: y + 3, width: 3, height: h - 6, rx: 1.5, class: 'm-cache' }, g);
      } else if (e.kind === 'nnc') {
        svg('circle', { cx: x, cy: y + h / 2, r: 4, class: e.mark === 'nnc-on' ? 'm-nnc-on' : 'm-nnc' }, g);
      }
    }
  }

  const tipLines = (e) => [[fmtT(e.t), e.title], e.sub].concat(e.amount != null ? [(e.approx ? '≈ ' : '') + fmtTok(e.amount) + (e.cost ? ' extra cost' : e.kind === 'find' ? ' rework avoided (estimate)' : ' saved')] : []);

  class StatsB extends Stats {
    constructor(button, opts) {
      super(button, opts);
      this.wrap.classList.add('sx', 'sx-b');
      document.documentElement.classList.add('sx-b-on');
      this.bx = { card: null, parts: {} };
      this.shown = '';
      this.renderBadge();
    }

    // ---- the badge: a fixed-size mini chart of the two curves with the catches, and what was saved ----
    renderBadge() {
      const d = this.data, ok = this.recorded();
      if (!this.badge) return false;
      const saved = ok ? d.saved.weighted : 0;
      const bugs = ok ? this.bugs().length : 0;
      let line1, line2;
      if (!d) { line1 = ['Savings', 'waiting']; line2 = 'for the first numbers'; }
      else if (!ok) { line1 = ['Savings', 'not recorded']; line2 = 'by this older Bello'; }
      else if (saved > 0) { line1 = ['Saved', fmtTok(saved), fmtPct(d.saved.pct, 1)]; line2 = (bugs ? plural(bugs, 'bug') + ' caught' : 'no bugs found') + ' · spent ' + fmtTok(d.spent.weighted); }
      else { line1 = ['Saved', 'nothing yet']; line2 = minsIn(d.now) + ' · nothing to save yet'; }
      const s = ok ? d.series : [];
      const lastS = s.length ? s[s.length - 1] : null;
      const k = JSON.stringify([line1, line2, s.length, lastS ? [Math.round(lastS.cumActual / 1e3), Math.round(lastS.cumBaseline / 1e3)] : 0, bugs, ok ? snapT(d.now) : 0]);
      if (k === this.shown) return false;
      this.shown = k;
      const w = 56, h = 26, spark = svg('svg', { class: 'bxb-spark', width: w, height: h, viewBox: `0 0 ${w} ${h}`, 'aria-hidden': 'true' });
      svg('line', { x1: 0, x2: w, y1: h - 1.5, y2: h - 1.5, class: 'ax' }, spark);
      if (ok && s.length) {
        const T = snapT(d.now), top = Math.max(1, lastS.cumBaseline, lastS.cumActual);
        const X = (t) => (Math.min(t, T) / T) * (w - 4) + 1, Y = (v) => h - 2.5 - (v / top) * (h - 6);
        const pts = [[0, 0, 0]].concat(s.map((p) => [p.t, p.cumActual, p.cumBaseline]));
        const A = pts.map((p) => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`), B = pts.map((p) => `${X(p[0]).toFixed(1)},${Y(p[2]).toFixed(1)}`);
        if (saved > 0) { svg('polygon', { points: B.concat(A.slice().reverse()).join(' '), class: 'wash' }, spark); svg('polyline', { points: B.join(' '), class: 'ln-base' }, spark); }
        svg('polyline', { points: A.join(' '), class: 'ln-act' }, spark);
        for (const r of this.bugs()) svg('circle', { cx: X(r.t), cy: h - 1.5, r: 2.2, class: 'm-find' }, spark);
      }
      const v = span('bxb-v', span('bxb-word', line1[0]), el('span', { class: 'bxb-num' + (saved > 0 ? '' : ' quiet') }, line1[1]));
      if (line1[2]) v.append(span('bxb-sep', '·'), span('bxb-pct', line1[2]));
      this.badge.replaceChildren(span('bxb', spark, span('bxb-col', v, span('bxb-s', line2))));
      this.badge.setAttribute('aria-label', ok
        ? (saved > 0 ? `Saved ${fmtTok(saved)} price-weighted tokens, ${fmtPct(d.saved.pct, 1)} of what the run would have used without Bello's savers. ` : 'Nothing saved yet. ')
          + `${plural(bugs, 'bug')} caught. Open the stats.`
        : 'Savings and checks: nothing recorded yet. Open the stats.');
      return true;
    }

    // ---- the card: the run so far as a small chart, its event lane and the latest moments ----
    openCard() {
      if (this.card || this.page) return;
      this.card = true;
      this.cardKey = '';
      this.wrap.classList.add('open');
      this.badge.setAttribute('aria-expanded', 'true');
      this.cardEl.classList.toggle('festive', this.o.festive());
      this.cardGarland.replaceChildren();  // no blinking garland: the card stays still
      this.renderCard();
      if (performance.now() - this.at >= CARD_MS) this.load();
    }

    renderCard() {
      const d = this.data, ok = this.recorded();
      const state = !d ? 'wait' : !ok ? 'old' : 'ok';
      const bx = this.bx;
      if (!bx.card || bx.state !== state) {
        bx.state = state; bx.parts = {};
        const asof = span('bxc-asof', '');
        const head = div('bxc-head', div('bxc-t', span('bxc-title', 'Savings and checks'), asof), span('bxc-open', 'Open the report →'));
        bx.asof = asof;
        if (state !== 'ok') {
          bx.card = div('bxc bxc-calm', head, el('p', { class: 'bxc-msg' }, state === 'wait' ? 'Waiting for the first numbers of the run…'
            : 'This run was recorded by an older Bello: it kept no per-request usage, so there is nothing to count here.'));
        } else {
          bx.top = div('bxc-top'); bx.src = div('bxc-src'); bx.legend = div('bxc-leg'); bx.chart = div('bxc-chart'); bx.list = div('bxc-list'); bx.more = div('bxc-more');
          bx.card = div('bxc', head, bx.top, bx.src, bx.legend, bx.chart, bx.list, bx.more);
        }
        this.cardBody.replaceChildren(bx.card);
      }
      if (bx.asof) bx.asof.textContent = d ? this.asof() : '';
      if (state !== 'ok') return;
      const set = (name, k, build) => { if (bx.parts[name] === k) return; bx.parts[name] = k; build(); };
      const saved = d.saved.weighted, early = !(saved > 0);
      set('top', JSON.stringify([fmtTok(saved), fmtPct(d.saved.pct, 1), fmtTok(d.saved.baseline), fmtTok(d.spent.weighted), d.spent.requests, this.bugs().length]), () => {
        const left = early
          ? div('bxc-kpi', span('bxc-l', 'Saved'), span('bxc-big quiet', 'nothing yet'), span('bxc-s', 'no saver has had its moment yet'))
          : div('bxc-kpi', span('bxc-l', 'Saved'), val('d', fmtTok(saved), 'bxc-big'), span('bxc-s', fmtPct(d.saved.pct, 1) + ' of ', val('d', fmtTok(d.saved.baseline)), ' without savers'));
        const bugs = this.bugs(), fixed = bugs.filter((r) => r.outcome === 'fixed').length;
        const right = div('bxc-kpi r', span('bxc-l', 'Spent'), val('m', fmtTok(d.spent.weighted), 'bxc-mid'), span('bxc-s', plural(d.spent.requests, 'request')
          + ' · ' + (bugs.length ? plural(bugs.length, 'bug') + ' caught' + (fixed === bugs.length ? ', fixed' : '') : 'no bugs found')));
        bx.top.replaceChildren(left, right);
        bx.legend.replaceChildren(...[span('', key('act'), 'actual'), early ? null : span('', key('base'), 'without savers'), early ? null : span('', key('gap'), 'saved'),
          span('bxc-evl', mark('m', span('', 'measured')), mark('d', span('', 'derived')), mark('e', span('', 'estimate')))].filter(Boolean));
      });
      const srcs = d.saved.sources.filter((x) => x.v > 0).sort((a, b) => b.v - a.v);
      set('src', JSON.stringify(srcs.map((x) => [x.id, fmtTok(x.v)])), () => {
        if (!srcs.length) { bx.src.replaceChildren(span('bxc-srcn', 'From: each saver\u2019s share appears here once it saves')); return; }
        const parts = [span('bxc-srcn', 'From')];
        srcs.forEach((x, i) => {
          const est = x.kind === 'estimate';
          parts.push(span('bxc-srci' + (i ? '' : ' lead'), x.id === 'rework' ? 'Rework' : x.label, ' ', val(est ? 'e' : 'd', (est ? '\u2248 ' : '') + fmtTok(x.v))));
        });
        bx.src.replaceChildren(...parts);
      });
      const s = d.series, ls = s[s.length - 1] || { cumActual: 0, cumBaseline: 0 };
      const evs = moments(d, false), real = evs.filter((e) => !(e.kind === 'nnc' && !d.nnc.on));
      set('chart', JSON.stringify([s.length, Math.round(ls.cumActual / 500), Math.round(ls.cumBaseline / 500), snapT(d.now), evs.length]), () => {
        const f = drawRun(bx.chart, d, { width: 428, height: 112, padL: 34, padR: 78, padT: 8, padB: 22, yTicks: 3, xTicks: 4, short: true, labelGap: 14,
          empty: 'no gap yet: actual = without savers' });
        const g = svg('g', { class: 'lane' }, f.root);
        f.root.setAttribute('height', 112 + 22); f.root.setAttribute('viewBox', `0 0 ${f.W} ${112 + 22}`);
        svg('line', { x1: f.L, x2: f.L + f.pw, y1: 112 + 11, y2: 112 + 11, class: 'g' }, g);
        laneMarks(g, evs, f.X, 112 + 2, 18);
        if (!evs.length) svg('text', { x: f.L + 6, y: 112 + 8, class: 'tk' }, g, 'the moments of the run will be marked here');
      });
      set('list', JSON.stringify([early, real.map((e) => [e.kind, Math.round(e.t), e.amount != null ? fmtTok(e.amount) : '']).slice(-2), early ? waitsFor(d) : 0]), () => {
        if (early || !real.length) {
          const box = div('bxc-wait', div('bxc-h', 'What each saver waits for'));
          for (const [k, name, text] of waitsFor(d).slice(0, 3)) box.appendChild(div('bxc-row w', key(k), span('bxc-n', name), span('bxc-x', text)));
          bx.list.replaceChildren(box);
          return;
        }
        const box = div('bxc-ev', div('bxc-h', 'Latest moments'));
        for (const e of real.slice(-2).reverse()) {
          box.appendChild(div('bxc-row', span('bxc-tm', fmtT(e.t)), key(e.mark), div('bxc-x', span('bxc-n', e.title), span('bxc-sub', e.sub)),
            e.amount != null ? val(e.ev, (e.approx ? '≈ ' : '') + fmtTok(e.amount), 'bxc-amt') : span('bxc-amt', '')));
        }
        bx.list.replaceChildren(box);
      });
      const top = this.top();
      set('more', JSON.stringify(top ? [top.id, fmtTok(top.weighted), fmtPct(top.pct)] : []), () => {
        bx.more.replaceChildren(top
          ? div('bxc-could', span('bxc-l', span('bxc-h2', 'Switched off · '), top.label), val('e', '≈ ' + fmtTok(top.weighted) + ' · +' + fmtPct(top.pct)), span('bxc-hint', el('code', null, top.kind === 'proposal' ? 'a proposed mode' : top.how), ' · ' + top.quality))
          : div('bxc-could calm', span('bxc-l', 'Could save more'), span('bxc-cn', 'Every saver that applies is on, or would save under 3%.')));
      });
    }

    // ---- the page ----
    buildPage() {
      super.buildPage();
      this.pageEl.classList.add('sx', 'sx-b');
      for (const tab of this.pageEl.querySelectorAll('.sp-tabs button')) if (tab.dataset.tab === 'advanced') tab.textContent = 'Advanced';
    }

    renderPage(force) {
      if (!this.page) return;
      const d = this.data;
      this.pageAsof.textContent = [this.o.title(), this.asof()].filter(Boolean).join(' · ');
      if (d && this.bxTime && this.bxTime.isConnected) this.bxTime.firstChild.textContent = fmtT(d.now);
      const ls = d && d.series && d.series.length ? d.series[d.series.length - 1] : null;
      const k = !d ? 'none' : !this.recorded() ? 'old|' + this.tab + '|' + this.adv : JSON.stringify([d.spent.requests, fmtTok(d.spent.weighted), fmtTok(d.saved.weighted), ls ? [ls.t, fmtTok(ls.cumActual), fmtTok(ls.cumBaseline)] : 0,
        snapT(d.now), (d.early.rows || []).length, (d.markers || []).length, (d.se.waits || []).length, this.tab, this.adv, d.ledger ? d.ledger.length : -1, window.innerWidth]);
      if (!force && (k === this.pageKey || this.pageEl.querySelector('.bx-fig:hover, .bx-strip:hover, .bx-lanes:hover'))) return;
      this.pageKey = k;
      for (const tab of this.pageEl.querySelectorAll('.sp-tabs button')) {
        const on = tab.dataset.tab === this.tab;
        tab.classList.toggle('on', on);
        tab.setAttribute('aria-selected', on ? 'true' : 'false');
      }
      const top = this.pageEl.scrollTop, sc = this.pageEl.querySelector('.bx-scroll'), scTop = sc ? sc.scrollTop : 0;
      untip();
      if (!this.recorded()) {
        this.pageBody.replaceChildren(div('bx-calm', el('p', null, d
          ? 'This run was recorded by an older Bello: it kept no per-request usage, so savings and checks cannot be counted for it.'
          : 'Waiting for the first numbers of the run…')));
      } else if (this.tab === 'overview') this.renderOverview();
      else this.renderAdvanced();
      this.pageEl.scrollTop = top;
      const sc2 = this.pageEl.querySelector('.bx-scroll');  // the ledger keeps its scroll when new requests arrive
      if (sc2 && scTop) sc2.scrollTop = scTop;
    }

    legendEv() {
      return div('bx-evlegend', span('bx-evt', 'Every number says what it is:'), mark('m', span('', 'measured (read from the run)')),
        mark('d', span('', 'derived (computed from measured data)')), mark('e', span('', '≈ estimate (a counterfactual, with a range)')));
    }

    renderOverview() {
      const d = this.data, e = d.early, saved = d.saved.weighted, early = !(saved > 0);
      const bugs = this.bugs(), fixed = bugs.filter((r) => r.outcome === 'fixed').length;
      const kpi = (label, value, ...sub) => div('bx-kpi', div('bx-kl', label), div('bx-kv', value), div('bx-ks', ...sub));
      const heads = div('bx-kpis',
        early ? kpi('Saved', span('quiet', 'nothing yet'), 'no saver has had its moment yet')
          : kpi('Saved', val('d', fmtTok(saved)), mark('d', span('', fmtPct(d.saved.pct, 1))), ' of ', val('d', fmtTok(d.saved.baseline)), ' without savers', this.topSource()),
        kpi('Spent', val('m', fmtTok(d.spent.weighted)), plural(d.spent.requests, 'request') + ' · ', val('m', fmtPct(d.cacheHit)), ' from cache'),
        bugs.length ? kpi('Caught', mark('m', span('', String(bugs.length), span('bx-ku', bugs.length === 1 ? ' bug' : ' bugs'))), (fixed === bugs.length ? 'all fixed' : fixed + ' fixed') + ' · ', val('e', '≈ ' + fmtTok(e.mid)), ' rework avoided')
          : kpi('Caught', span('quiet', 'nothing yet'), d.markers.length ? 'the checks have found nothing so far' : 'the checks run when the coder declares the work ready'),
        kpi('Time', this.bxTime = val('m', fmtT(d.now)), ...(!d.se.on ? ['Smart Execution is off'] : d.time.saved >= 1 ? ['Smart Execution saved ', val('d', fmtDur(d.time.saved))] : ['run time · no long wait to shorten yet'])));
      // the main figure
      const fig = div('bx-fig chart'), readout = div('bx-readout'), lanes = div('bx-lanes');
      const side = div('bx-side');
      const main = div('bx-main', div('bx-figcol', div('bx-fighead', el('h3', null, 'Usage over the run'), span('bx-unit', 'price-weighted tokens, cumulative · hover the chart for any moment')), readout, fig, lanes), side);
      const where = this.whereBox(), more = this.moreBox(), roles = this.rolesBox();
      this.pageBody.replaceChildren(heads, main, div('bx-three', where, more, roles), this.legendEv());

      // drawn once the boxes are in the page (they are sized by them)
      const H = Math.round(Math.max(210, Math.min(300, window.innerHeight * 0.34)));
      const evs = early ? moments(d, false) : moments(d, true);
      const f = drawRun(fig, d, { height: H, padL: 104, padR: 168, padT: 26, padB: 24, yTicks: 4, xTicks: 8, labelGap: 16,
        empty: 'No gap yet: what the run used is what it would have used without savers.' });
      // numbered moments on a rail above the plot, a hairline down to the curves
      const rail = svg('g', { class: 'rail' }, f.root);
      let prevX = -1e9;
      evs.forEach((ev, i) => {
        const x = f.X(ev.t);
        if (ev.kind === 'se') svg('rect', { x, y: f.top, width: Math.max(2, f.X(ev.end) - x), height: f.ph, class: 'band' }, f.bands);
        if (ev.kind === 'gap') svg('rect', { x: f.X(ev.t0), y: f.top, width: Math.max(2, x - f.X(ev.t0)), height: f.ph, class: 'band gapband' }, f.bands);
        const cx = Math.max(x, prevX + 21);
        prevX = cx;
        svg('line', { x1: x, x2: x, y1: f.top, y2: f.top + f.ph, class: 'evl' }, f.bands);
        const g = svg('g', { class: 'num', 'data-i': i + 1 }, rail);
        if (Math.abs(cx - x) > 0.5) svg('path', { d: `M${cx} ${f.top - 6} L${x} ${f.top}`, class: 'leader' }, g);
        svg('circle', { cx, cy: f.top - 13, r: 8, class: 'numc ' + ev.kind }, g);
        svg('text', { x: cx, y: f.top - 9.5, 'text-anchor': 'middle', class: 'numt' }, g, String(i + 1));
        hover(g, tipLines(ev));
      });
      this.crosshair(f, readout, d, evs.length > 0);
      this.drawLanes(lanes, d, f, evs);
      side.replaceChildren(early ? this.waitBox(d) : this.listBox(evs, f));
    }

    crosshair(f, readout, d, numbered) {
      const s = [[0, 0, 0]].concat(d.series.map((p) => [p.t, p.cumActual, p.cumBaseline]));
      const gap = s.some((q) => q[2] - q[1] > 0);
      const rest = () => readout.replaceChildren(...[span('', key('act'), 'actual'), gap ? span('', key('base'), 'without savers') : null, gap ? span('', key('gap'), 'saved, the gap') : null,
        span('bx-rhint', 'hover the chart for the exact values at any moment'), numbered ? span('bx-rn2', key('num'), 'numbered moments: listed right') : null].filter(Boolean));
      const show = (p, now) => readout.replaceChildren(...[span('bx-rt', (now ? 'now ' : 'at ') + fmtT(p[0])),
        span('', key('act'), 'Actual ', val('m', fmtTok(p[1]))), gap ? span('', key('base'), 'Without savers ', val('d', fmtTok(p[2]))) : null,
        gap ? span('', key('gap'), 'Saved, the gap ', val('d', fmtTok(Math.max(0, p[2] - p[1])))) : null].filter(Boolean));
      rest();
      const g = svg('g', { class: 'xh' }, f.root);
      const line = svg('line', { y1: f.top, y2: f.top + f.ph, class: 'xhl' }, g);
      const da = svg('circle', { r: 3.5, class: 'dot-act' }, g), db = svg('circle', { r: 3.5, class: 'dot-base' }, g);
      g.style.display = 'none';
      const zone = svg('rect', { x: f.L, y: f.top, width: f.pw, height: f.ph, class: 'zone' }, f.root);
      zone.addEventListener('mousemove', (ev) => {
        const r = f.root.getBoundingClientRect(), t = ((ev.clientX - r.left - f.L) / f.pw) * f.T;
        let p = s[s.length - 1];
        for (const q of s) if (q[0] >= t) { p = q; break; }
        const x = f.X(p[0]);
        line.setAttribute('x1', x); line.setAttribute('x2', x);
        da.setAttribute('cx', x); da.setAttribute('cy', f.Y(p[1])); db.setAttribute('cx', x); db.setAttribute('cy', f.Y(p[2]));
        db.style.display = p[2] - p[1] > 0 ? '' : 'none';
        g.style.display = '';
        show(p, p === s[s.length - 1]);
      });
      zone.addEventListener('mouseleave', () => { g.style.display = 'none'; rest(); });
    }

    // the rows under the figure, on the same time axis: requests per role group, waits, checks, cache, NNC
    drawLanes(host, d, f, evs) {
      const ledger = d.ledger, byLabel = new Map(d.byRole.map((r) => [r.label, r]));
      const rowsOf = (kind) => d.byRole.filter((r) => roleKind(r) === kind);
      const sum = (rs, k) => rs.reduce((a, r) => a + r[k], 0);
      const LH = 22, GAPY = 3;
      const lanes = [
        { k: 'coder', name: 'Coder', req: true }, { k: 'sub', name: 'Subagents', req: true }, { k: 'rev', name: 'Reviewers', req: true },
        { k: 'sup', name: 'Supervisor', req: true }, { k: 'tri', name: 'Cheap triage', req: true },
        { k: 'se', name: 'Smart Execution' }, { k: 'chk', name: 'Checks' }, { k: 'cache', name: 'Cache rebuilds' }, { k: 'nnc', name: d.nnc.on ? 'No Need For Ctx' : 'NNC (off)' },
      ].filter((l) => !l.req || rowsOf(l.k).length || l.k === 'coder');
      const H = lanes.length * (LH + GAPY) + 26;
      const root = svg('svg', { width: f.W, height: H, viewBox: `0 0 ${f.W} ${H}`, class: 'bx-svg lanes', role: 'img', 'aria-label': 'What happened when, by role and saver' });
      const maxW = ledger && ledger.length ? Math.max(...ledger.map((r) => r.weighted)) : 1;
      const first = ledger && ledger.length ? Math.min(...ledger.map((r) => r.t)) : 0;
      const partial = ledger && ledger.length < d.spent.requests;
      const nReq = lanes.filter((l) => l.req).length;
      if (partial && f.X(first) > f.L + 2) {
        svg('rect', { x: f.L, y: 0, width: f.X(first) - f.L, height: nReq * (LH + GAPY) - GAPY, class: 'nodata' }, root);
        if (f.X(first) - f.L > 120) svg('text', { x: f.L + 8, y: 14, class: 'tk' }, root, 'before the ledger (it keeps the last ' + ledger.length + ' requests)');
      }
      lanes.forEach((l, i) => {
        const y = i * (LH + GAPY), mid = y + LH / 2;
        svg('line', { x1: f.L, x2: f.L + f.pw, y1: y + LH, y2: y + LH, class: 'g' }, root);
        svg('text', { x: f.L - 10, y: mid + 4, 'text-anchor': 'end', class: 'ln' }, root, l.name);
        let right = '', ev = 'm';
        const g = svg('g', null, root);
        if (l.req) {
          const rs = rowsOf(l.k);
          right = plural(sum(rs, 'n'), 'request') + ' · ' + fmtTok(sum(rs, 'weighted'));
          if (!ledger) svg('text', { x: f.L + 8, y: mid + 4, class: 'tk' }, root, 'loading the request ledger…');
          else {
            for (const r of ledger) {
              if (roleKind(byLabel.get(r.role) || (r.role.startsWith('Subagent') ? { group: 'subagents' } : null)) !== l.k) continue;
              const hh = 4 + (LH - 6) * Math.sqrt(Math.max(0, r.weighted) / maxW);
              const m = svg('rect', { x: f.X(r.t) - 0.75, y: y + LH - 1 - hh, width: 1.5, height: hh, class: 'bar ' + l.k }, g);
              m.style.fill = KIND_COLOR[l.k];
            }
          }
        } else if (l.k === 'se') {
          const list = evs.filter((e) => e.kind === 'se');
          laneMarks(g, list, f.X, y, LH);
          // labels beside their spans, the biggest wait first; a label that would touch a span or another label is left to the tooltip and the list
          const used = list.map((e) => [f.X(e.t) - 2, Math.max(f.X(e.t) + 3, f.X(e.end)) + 2]);
          const free = (a, b) => a >= f.L && b <= f.L + f.pw && used.every((u) => b <= u[0] || a >= u[1]);
          for (const e of list.slice().sort((p, q) => (q.amount || 0) - (p.amount || 0))) {
            const x1 = f.X(e.t), x2 = Math.max(x1 + 3, f.X(e.end)), label = fmtDur(e.end - e.t) + ' · ' + plural(Math.round((d.se.waits.find((w) => w.t === e.t) || {}).polls || 0), 'poll') + ' · ' + fmtTok(e.amount);
            const room = label.length * 5.7 + 14;
            if (free(x2 + 6, x2 + 8 + room)) { evText('d', svg('text', { x: x2 + 8, y: mid + 4, class: 'tk lab' }, root, label)); used.push([x2 + 6, x2 + 8 + room]); }
            else if (free(x1 - 8 - room, x1 - 6)) { evText('d', svg('text', { x: x1 - 6 - room, y: mid + 4, class: 'tk lab' }, root, label)); used.push([x1 - 8 - room, x1 - 6]); }
          }
          right = !d.se.on ? 'off for this run' : d.se.longWaits ? plural(d.se.longWaits, 'wait') + ' · ' + fmtTok(d.se.weighted) + ' saved' : 'nothing held yet';
          ev = 'd';
          if (!list.length) svg('text', { x: f.L + 8, y: mid + 4, class: 'tk' }, root, d.se.on ? 'no wait over ' + fmtDur(d.P.backgroundAfter) + ' yet' : 'Smart Execution is off');
        } else if (l.k === 'chk') {
          const list = evs.filter((e) => e.kind === 'find' || e.kind === 'ready' || e.kind === 'block');
          laneMarks(g, list, f.X, y, LH);
          const bugs = this.bugs();
          right = (bugs.length || d.markers.length || d.blocked.length) ? plural(bugs.length, 'bug') + ' · ' + plural(d.markers.length, 'ready mark') + (d.blocked.length ? ' · ' + d.blocked.length + ' blocked' : '') : 'not yet';
          if (!list.length) svg('text', { x: f.L + 8, y: mid + 4, class: 'tk' }, root, 'the checks run when the coder declares the work ready');
        } else if (l.k === 'cache') {
          const list = evs.filter((e) => e.kind === 'cache');
          laneMarks(g, list, f.X, y, LH);
          right = d.rebuilds ? plural(d.rebuilds, 'rebuild') : 'none';
          if (!list.length) svg('text', { x: f.L + 8, y: mid + 4, class: 'tk' }, root, 'no pause over ' + fmtDur(d.P.cacheTtl) + ': the cache stayed warm');
        } else if (l.k === 'nnc') {
          const list = evs.filter((e) => e.kind === 'nnc');
          laneMarks(g, list, f.X, y, LH);
          ev = d.nnc.on ? 'd' : 'e';
          right = d.nnc.weighted > 0 ? (d.nnc.on ? '' : '≈ ') + fmtTok(d.nnc.weighted) + (d.nnc.on ? ' saved' : ' if on') : 'not reached yet';
          if (!list.length) svg('text', { x: f.L + 8, y: mid + 4, class: 'tk' }, root, 'no thread past ' + fmtTok(d.P.nnc.threshold) + ' yet (the coder is at ' + fmtTok(d.nnc.coderCtx) + ')');
        }
        evText(ev, svg('text', { x: f.L + f.pw + 16, y: mid + 4, class: 'rv' }, root, right));
      });
      const yb = lanes.length * (LH + GAPY);
      for (const t of xTicks(f.T, 8)) svg('text', { x: f.X(t), y: yb + 14, 'text-anchor': tickAnchor(t, f.X(t), f.L + f.pw), class: 'tk' }, root, fmtT(t));
      host.replaceChildren(root);
      if (partial) host.appendChild(el('p', { class: 'bx-note' }, 'Request rows come from the ledger, which keeps the last ' + ledger.length + ' of ' + d.spent.requests
        + ' requests (from ' + fmtT(first) + '); the totals on the right count every request. Bar height: the request\'s price-weighted tokens.'));
      else host.appendChild(el('p', { class: 'bx-note' }, 'One mark per model request; its height is the request\'s price-weighted tokens. Totals on the right count every request.'));
    }

    listBox(evs, f) {
      const box = div('bx-list', el('h3', null, 'What happened, when'));
      const tr = this.data.triage;
      if (tr.on && tr.weighted > 0) {  // the biggest saver works all along the run: it leads the list
        box.appendChild(div('bx-li thru', span('bx-n thru', '\u2211'), span('bx-tm', 'all run'), div('bx-lt', span('bx-ltt', 'Cheap triage closed ' + tr.noops + ' of ' + plural(tr.calls, 'supervisor wake')),
          span('bx-lts', 'each closed wake skips a full review; triage calls are paid')), val('d', fmtTok(tr.weighted), 'bx-la')));
      }
      if (!evs.length) box.appendChild(el('p', { class: 'bx-note' }, 'No moment to mark yet.'));
      evs.forEach((e, i) => {
        const row = div('bx-li ' + e.kind, span('bx-n ' + e.kind, String(i + 1)), span('bx-tm', fmtT(e.t)),
          div('bx-lt', e.share ? span('bx-ltt sh', 'The gap grew by ', val(e.ev, fmtTok(e.amount))) : span('bx-ltt', e.title), span('bx-lts', e.sub)),
          e.amount == null || e.share ? span('bx-la', '')
            : val(e.ev, (e.approx ? '\u2248 ' : '') + fmtTok(e.amount), 'bx-la'));
        row.addEventListener('mouseenter', () => { const n = f.root.querySelector(`.num[data-i="${i + 1}"]`); if (n) n.classList.add('hl'); });
        row.addEventListener('mouseleave', () => { const n = f.root.querySelector(`.num[data-i="${i + 1}"]`); if (n) n.classList.remove('hl'); });
        box.appendChild(row);
      });
      // display arithmetic on the series only: how much of the final gap the numbered windows hold
      const gaps = evs.filter((e) => e.share), s = this.data.series, ls = s[s.length - 1];
      if (gaps.length && ls) {
        const total = Math.max(0, ls.cumBaseline - ls.cumActual), inW = gaps.reduce((acc, e) => acc + e.amount, 0);
        box.appendChild(div('bx-recon', span('', 'Gap at the end ', val('d', fmtTok(total))), span('', ' = numbered windows ', val('d', fmtTok(inW))),
          span('', ' + the rest of the run ', val('d', fmtTok(Math.max(0, total - inW)))),
          el('p', { class: 'bx-note' }, 'Gap rows show where the curves moved apart; the savers\u2019 totals (\u2211, the waits) sit inside that gap, not on top of it.')));
      }
      return box;
    }

    topSource() {
      const d = this.data, src = d.saved.sources.filter((x) => x.v > 0).sort((a, b) => b.v - a.v)[0];
      if (!src || !(d.saved.weighted > 0)) return null;
      return div('bx-ktop', fmtPct(src.v / d.saved.weighted) + ' of it from ' + (src.id === 'triage' ? 'cheap triage' : src.label) + ' ', val(src.kind === 'estimate' ? 'e' : 'd', fmtTok(src.v)));
    }

    waitBox(d) {
      const box = div('bx-list', el('h3', null, 'What each saver waits for'));
      for (const [k, name, text] of waitsFor(d)) box.appendChild(div('bx-li w', key(k), div('bx-lt', span('bx-ltt', name), span('bx-lts', text))));
      box.appendChild(div('bx-li w', key('cache'), div('bx-lt', span('bx-ltt', 'Cache'), span('bx-lts', fmtPct(d.cacheHit) + ' of input served from cache · ' + plural(d.rebuilds, 'rebuild') + ' after a pause'))));
      box.appendChild(el('p', { class: 'bx-note' }, 'So far: ' + plural(d.spent.requests, 'request') + ', ' + fmtTok(d.spent.weighted) + ' spent. The moments will appear on the chart as they happen.'));
      return box;
    }

    whereBox() {
      const d = this.data, src = d.saved.sources.filter((s) => s.v > 0).sort((a, b) => b.v - a.v);
      const box = div('bx-card', el('h3', null, 'Where the savings come from'));
      if (!src.length) {
        box.appendChild(el('p', { class: 'bx-note' }, 'Nothing saved yet. Smart Execution saves on long waits, cheap triage on closed supervisor wakes, the checks when they catch a bug.'));
        return box;
      }
      const max = src[0].v;
      for (const s of src) {
        const est = s.kind === 'estimate';
        box.appendChild(div('bx-rank', span('bx-rn', s.label), val(est ? 'e' : 'd', (est ? '≈ ' : '') + fmtTok(s.v), 'bx-rv'), span('bx-rp', fmtPct(s.v / d.saved.weighted)),
          styled(div('bx-track', styled(el('b', { class: est ? 'est' : '' }), { width: Math.max(1.5, (s.v / max) * 100).toFixed(1) + '%' })), {})));
      }
      const sp = d.spent.weighted / Math.max(1, d.saved.baseline);
      box.appendChild(div('bx-split', div('bx-sl', span('', 'Without savers '), val('d', fmtTok(d.saved.baseline)), span('', ' = spent + saved')),
        div('bx-sbar', styled(el('b', { class: 'sp' }), { flex: String(sp) }), styled(el('b', { class: 'sv' }), { flex: String(1 - sp) })),
        div('bx-sk', span('', key('act'), 'spent ', val('m', fmtTok(d.spent.weighted)), ' · ' + fmtPct(sp, 1)), span('', key('gap'), 'saved ', val('d', fmtTok(d.saved.weighted)), ' · ' + fmtPct(d.saved.pct, 1)))));
      return box;
    }

    moreBox() {
      const d = this.data, box = div('bx-card', el('h3', null, 'Could save more'));
      const pot = (d.potential || []).slice().sort((a, b) => b.weighted - a.weighted);
      const max = Math.max(1, ...pot.map((p) => p.weighted), d.saved.weighted);
      for (const p of pot) {
        box.appendChild(div('bx-rank off', span('bx-rn', p.label + (p.kind === 'proposal' ? ' (proposed)' : '')), p.shown ? val('e', '≈ ' + fmtTok(p.weighted), 'bx-rv') : val('e', 'under 3%', 'bx-rv quiet'),
          span('bx-rp', p.shown ? '+' + fmtPct(p.pct) : ''), div('bx-track', styled(el('b', { class: 'off' }), { width: Math.max(1.5, (p.weighted / max) * 100).toFixed(1) + '%' })),
          div('bx-rq', p.kind === 'proposal' ? 'a mode Bello does not have yet · ' + p.quality : el('code', null, p.how), p.kind === 'proposal' ? null : ' ' + p.quality)));
      }
      if (!pot.length) box.appendChild(el('p', { class: 'bx-note' }, 'Every saver that applies here is on.'));
      return box;
    }

    rolesBox() {
      const d = this.data, box = div('bx-card', el('h3', null, 'Spent by role'));
      const rows = d.byRole.slice().sort((a, b) => b.weighted - a.weighted), max = Math.max(1, ...rows.map((r) => r.weighted));
      for (const r of rows.slice(0, 7)) {
        box.appendChild(div('bx-rank role', span('bx-rn', styled(el('i', { class: 'rk' }), { background: roleColor(r) }), r.label), val('m', fmtTok(r.weighted), 'bx-rv'),
          span('bx-rp', fmtPct(d.spent.weighted ? r.weighted / d.spent.weighted : 0)), div('bx-track', styled(el('b'), { width: Math.max(1.5, (r.weighted / max) * 100).toFixed(1) + '%', background: roleColor(r) }))));
      }
      if (rows.length > 7) {
        const rest = rows.slice(7);
        box.appendChild(el('p', { class: 'bx-note' }, 'and ' + rest.map((r) => r.label + ' ' + fmtTok(r.weighted)).join(', ')));
      }
      box.appendChild(div('bx-keys', span('', styled(el('i', { class: 'rk' }), { background: C.blue }), 'the work'), span('', styled(el('i', { class: 'rk' }), { background: C.grey }), 'reviewers'),
        span('', styled(el('i', { class: 'rk' }), { background: C.amber }), 'supervision')));
      return box;
    }

    // ---- Advanced ----
    renderAdvanced() {
      if (!this.bxNav) {
        this.bxNav = el('div', { class: 'adv-nav bx-subtabs', role: 'tablist' });
        for (const [k, label] of [['mech', 'Savers'], ['rework', 'Rework math'], ['ledger', 'Request ledger'], ['method', 'Method and data']]) {
          this.bxNav.appendChild(el('button', { type: 'button', role: 'tab', 'data-adv': k, onclick: () => { this.adv = k; this.renderPage(true); } }, label));
        }
        this.bxAdvBody = div('bx-advbody');
      }
      for (const btn of this.bxNav.children) {
        const on = btn.dataset.adv === this.adv;
        btn.classList.toggle('on', on);
        btn.setAttribute('aria-selected', on ? 'true' : 'false');
      }
      const body = this.adv === 'mech' ? this.bxMech() : this.adv === 'rework' ? this.bxRework() : this.adv === 'ledger' ? this.bxLedger() : this.bxMethod();
      if (this.pageBody.firstChild !== this.bxNav || this.pageBody.lastChild !== this.bxAdvBody) this.pageBody.replaceChildren(this.bxNav, this.bxAdvBody);
      this.bxAdvBody.replaceChildren(body);
      if (this.afterDraw) { const f = this.afterDraw; this.afterDraw = null; f(); }
    }

    // a run axis with marks, sized by its box once it is in the page
    strip(marks, opts = {}) {
      const host = div('bx-strip');
      const draws = this.draws || (this.draws = []);
      draws.push(() => {
        const d = this.data, W = Math.max(300, host.clientWidth || 600), H = opts.h || 46, L = 8, R = opts.r || 8, T = snapT(d.now);
        const X = (t) => L + (Math.max(0, Math.min(t, T)) / T) * (W - L - R);
        const root = svg('svg', { width: W, height: H, viewBox: `0 0 ${W} ${H}`, class: 'bx-svg' });
        svg('line', { x1: L, x2: W - R, y1: H - 18, y2: H - 18, class: 'ax' }, root);
        for (const t of xTicks(T, 8)) svg('text', { x: X(t), y: H - 4, 'text-anchor': tickAnchor(t, X(t), W - R), class: 'tk' }, root, fmtT(t));
        const g = svg('g', null, root);
        marks(g, X, H - 18, W - R);
        host.replaceChildren(root);
      });
      return host;
    }

    flushDraws() { const list = this.draws || []; this.draws = []; for (const f of list) f(); }

    bxMech() {
      const d = this.data, P = d.P, tr = d.triage;
      const evs = moments(d, false), wf = new Map(waitsFor(d).map((r) => [r[0], r[2]]));
      const quiet = (text) => el('p', { class: 'bx-wait' }, text + ' \u00b7 ' + plural(d.spent.requests, 'request') + ' so far');
      const seHas = (d.se.waits || []).length > 0, triHas = tr.calls > 0, nncHas = d.nnc.rows.length > 0;
      const se = div('bx-card wide', el('h3', null, 'Smart Execution · long waits held ', mark('d', span('', ''))),
        el('p', { class: 'bx-why' }, `A command over ${fmtDur(P.backgroundAfter)}, or a wait for subagents. A plain agent would poll it every ${fmtDur(P.pollInterval)}, re-sending the whole context each time; Smart Execution waits without a model call.`),
        ...(seHas ? [this.strip((g, X, y) => { laneMarks(g, evs.filter((e) => e.kind === 'se'), X, y - 16, 14); }),
          this.table(['When', 'Thread', 'Waited for', ['Wait'], evHead('Polls not sent', 'd'), evHead('Saved', 'd')],
            d.se.waits.map((w) => [mono(fmtT(w.t)), w.label, w.kind === 'subagents' ? 'subagents' : 'a command', fmtDur(w.dur), String(w.polls), fmtTok(w.weighted)])),
          el('p', { class: 'bx-note' }, `Total ${plural(d.se.polls, 'poll')} not sent, ${fmtTok(d.se.weighted)}.` + (d.se.batches ? ` Parallel batches: ${d.se.batches}, wall time saved ${fmtDur(d.se.parallelSec)} (per batch: the sum of the durations minus the longest).` : ''))]
          : [quiet('Smart Execution: ' + wf.get('se'))]));
      const ledger = d.ledger || [], triLabel = triLabelOf(d);
      const triRows = ledger.filter((r) => r.role === triLabel);
      const triage = div('bx-card', el('h3', null, 'Cheap triage · supervisor wakes screened ', mark('d', span('', ''))),
        el('p', { class: 'bx-why' }, 'Every supervisor wake goes to a small model first. A wake it closes saves one full review; every triage call is a cost.'),
        ...(!triHas ? [quiet('Cheap triage: ' + wf.get('tri'))] : [this.strip((g, X, y) => { for (const r of triRows) svg('rect', { x: X(r.t) - 0.75, y: y - 14, width: 1.5, height: 12, class: 'bar tri' }, g); }),
        el('p', { class: 'bx-note' }, d.ledger ? plural(triRows.length, 'triage call') + ' in the ledger' + (ledger.length < d.spent.requests ? ' (it keeps the last ' + ledger.length + ' requests)' : '') + '.' : 'Loading the ledger…'),
        this.table(['', ['']], [
          ['Wakes screened', mark('m', span('', String(tr.calls)))], ['Closed without a full review', mark('m', span('', String(tr.noops)))], ['Escalated', mark('m', span('', String(tr.escalations)))],
          ['Full reviews run', mark('m', span('', String(tr.fullReviews)))],
          [tr.avgSource === 'measured' ? 'Average full review' : 'Average full review (none ran: the skipped packets at the cache-write price)', mark(tr.avgSource === 'measured' ? 'm' : 'd', span('', fmtTok(tr.avgFull)))],
          ['Gross saving: closed × average', mark('d', span('', fmtTok(tr.gross)))], ['Triage cost', mark('m', span('', fmtTok(tr.cost)))], [b('Net saved'), mark('d', b(fmtTok(tr.weighted)))]])]));
      const kinds = d.distiller.kinds || [];
      const distiller = d.distiller.on
        ? div('bx-card', el('h3', null, 'Log distiller · on ', mark('d', span('', ''))), el('p', { class: 'bx-why' }, 'What the distiller cut from tool outputs, counted once at the cache-write price and then at the cache-read price for every later request that would have re-sent it.'),
          this.table(['', ['']], [['Tokens cut', mark('m', span('', fmtTok(d.distiller.cut)))], [b('Saved'), mark('d', b(fmtTok(d.distiller.weighted)))]]))
        : div('bx-card', el('h3', null, 'Log distiller · off · what it would cut ', mark('e', span('', ''))), el('p', { class: 'bx-why' }, 'Each tool output stays in the context and is re-sent with every later request. The kept shares are assumptions per kind of tool until a run with the distiller on measures them.'),
          this.table(['Tool', ['Outputs'], ['Original'], ['Keeps'], ['Re-sends'], evHead('Would save', 'e')],
            kinds.map((k) => [k.kind, String(k.n), fmtTok(k.orig), fmtPct(k.keep), (k.resends / Math.max(1, k.n)).toFixed(1), '≈ ' + fmtTok(k.weighted)]), 'No tool output it would shorten yet.'));
      const nnc = div('bx-card wide', el('h3', null, 'No Need For Context · ' + (d.nnc.on ? 'on' : 'off · where it would fire') + ' ', mark(d.nnc.on ? 'd' : 'e', span('', ''))),
        el('p', { class: 'bx-why' }, d.nnc.on ? 'Each compression: the context before and after, and what the summary call and the cache rebuild cost.'
          : `The recorded context of each role replayed with the threshold ${fmtTok(P.nnc.threshold)} and the tail ${fmtTok(P.nnc.retain)}; the summary call and the cache rebuild are subtracted.`),
        ...(nncHas ? [this.strip((g, X, y) => { laneMarks(g, evs.filter((e) => e.kind === 'nnc'), X, y - 16, 14); }),
          this.table(['Thread', d.nnc.on ? 'Fired at' : 'Would fire at', ['Before'], ['After'], ['Its cost']],
            d.nnc.rows.map((r) => [r.label, mono(fmtT(r.t)), fmtTok(r.before), fmtTok(r.after), fmtTok(r.cost)])),
          el('p', { class: 'bx-note' }, 'Net so far: ', mark(d.nnc.on ? 'd' : 'e', span('', (d.nnc.on ? '' : '\u2248 ') + fmtTok(d.nnc.weighted))), '.' + (d.nnc.on ? '' : ' Shown on the badge and the card only above 3% of the run.'))]
          : [quiet('No Need For Context: ' + wf.get('nnc'))]));
      this.afterDraw = () => this.flushDraws();
      return div('bx-adv', se, div('bx-two', triage, distiller), nnc);
    }

    bxRework() {
      const d = this.data, P = d.P, rows = d.early.rows;
      const box = div('bx-adv');
      box.appendChild(div('bx-card wide', el('h3', null, 'Rework avoided, finding by finding ', mark('e', span('', ''))),
        el('p', { class: 'bx-why' }, 'The fix itself is paid in both worlds, so it is not counted. Early detection avoids the extra context a later fix would carry, the work built on the defect in between, and a cold restart after handoff.')));
      if (!rows.length) box.appendChild(div('bx-card wide', el('p', { class: 'bx-note' }, 'The checks have found nothing so far. ' + (d.markers.length ? 'The work was declared ready at ' + fmtT(d.markers[0].t) + '.' : 'The completion review and the adversary run when the coder declares the work ready.'))));
      const readyT = d.markers.length ? d.markers[0].t : null;
      for (const r of rows) {
        const later = r.counterfactual === 'readiness' && readyT != null ? readyT : null;
        const handoff = r.counterfactual === 'handoff' && r.kind !== 'false';
        const tl = this.strip((g, X, y, xEnd) => {
          const yy = y - 9;
          const end = r.fixedAt > r.t ? r.fixedAt : r.t;
          svg('line', { x1: X(r.t), x2: X(end), y1: yy, y2: yy, class: 'm-fixline' }, g);
          if (r.confirmedAt > r.t) svg('circle', { cx: X(r.confirmedAt), cy: yy, r: 2.5, class: 'm-conf' }, g);
          if (r.fixedAt > r.t) svg('circle', { cx: X(r.fixedAt), cy: yy, r: 4, class: 'm-fixed' }, g);
          svg('circle', { cx: X(r.t), cy: yy, r: 4.5, class: r.kind === 'false' ? 'm-false' : 'm-find' }, g);
          if (later != null) svg('path', { d: `M${X(later)} ${yy - 8} V${yy + 8}`, class: 'm-later' }, g);
          const x0 = X(r.t);
          svg('text', { x: x0 + 8, y: yy - 8, class: 'tk lab' }, g, 'found ' + fmtT(r.t) + (r.fixedAt > r.t ? ' \u2192 fixed ' + fmtT(r.fixedAt) : ''));
          if (handoff) {  // past the run's end: where the defect would otherwise have surfaced
            svg('path', { d: `M${xEnd + 6} ${yy} h44 m-5 -4 l5 4 l-5 4`, class: 'm-after' }, g);
            svg('text', { x: xEnd + 62, y: yy + 4, class: 'tk lab' }, g, 'after handoff (you)');
          }
        }, { h: 52, r: handoff ? 176 : 8 });
        const where = r.kind === 'false' ? 'a false alarm would cost one repair cycle'
          : r.counterfactual === 'readiness' ? 'otherwise found by the completion review' + (readyT != null ? ' at ' + fmtT(readyT) : '') : 'otherwise found after handoff, by you';
        const lines = r.counterfactual === 'handoff'
          ? `end-of-run catch: avoided = cold rebuild ${fmtTok(r.rebuild)} + 0 / 0.5 / 1 \u00d7 one more review (high \u2212 low = ${fmtTok(Math.max(0, r.high - r.low))})  \u2192  ${fmtTok(r.low)} / ${fmtTok(r.mid)} / ${fmtTok(r.high)}`
          : `mid-run catch: avoided = k·ΔS·${P.w.read} + ρ·W = ${r.k} × ${fmtTok(r.dS)} × ${P.w.read} + ρ × ${fmtTok(r.depW)}   (ρ = ${P.rework.low} / ${P.rework.mid} / ${P.rework.high})  →  ${fmtTok(r.low)} / ${fmtTok(r.mid)} / ${fmtTok(r.high)}`;
        box.appendChild(div('bx-card wide bx-find', div('bx-fh', span('bx-fid', r.id || ''), span('bx-ft', r.title), span('bx-fo ' + r.outcome, r.outcome || '')),
          div('bx-fsub', (r.byLabel || cap(r.by)) + ' · ' + where + (r.note ? ' · ' + r.note : '')), tl,
          div('bx-nums' + (handoff ? ' ho' : ''),
            div('na', span('bx-kl', 'Fix turns k'), mark('m', span('bx-kn', String(r.k)))),
            div('na', span('bx-kl', 'ΔS context added'), mark('m', span('bx-kn', fmtTok(r.dS)))),
            div('na', span('bx-kl', 'Reload k·ΔS·' + P.w.read), mark('d', span('bx-kn', fmtTok(r.reload)))),
            div('na', span('bx-kl', 'Dependent work W'), mark('m', span('bx-kn', fmtTok(r.depW) + (r.depN ? ' · ' + plural(r.depN, 'turn') : '')))),
            div('', span('bx-kl', 'Cold rebuild'), mark('d', span('bx-kn', r.rebuild ? fmtTok(r.rebuild) : 'none'))),
            div('', span('bx-kl', 'Avoided low / mid / high'), mark('e', span('bx-kn', '≈ ' + fmtTok(r.low) + ' / ' + fmtTok(r.mid) + ' / ' + fmtTok(r.high)))),
            handoff ? div('bx-nanote', 'k, \u0394S, reload and W are not used for an end-of-run catch: nothing was built on the defect after it was found.') : null),
          el('span', { class: 'bx-formula' }, lines)));
      }
      box.appendChild(div('bx-card wide', el('p', { class: 'bx-note' }, 'ΔS is the context that piled up between the catch and the moment the defect would otherwise surface. W is the price-weighted spend of later requests that touched the files the fix changed. '
        + 'ρ is the share of that work that would be redone; it is the one free parameter, so the range is shown everywhere. False alarm: 0.5 / 1 / 1.5 × the average measured fix cost (' + fmtTok(d.early.meanFix) + ').')));
      this.afterDraw = () => this.flushDraws();
      return box;
    }

    bxLedger() {
      const d = this.data, rows = d.ledger || [], T = Math.max(d.now, 60);
      const usd = rows.some((r) => r.usd != null);
      const max = Math.max(1, ...rows.map((r) => r.weighted));
      const byLabel = new Map(d.byRole.map((r) => [r.label, r]));
      const head = ['Time', 'When in the run', 'Role', 'Model', ['Input'], ['Cache read'], ['Cache write'], ['Output'], evHead('Weighted', 'm')].concat(usd ? [['≈ $']] : [], ['Tag']);
      const perTurn = rows.some((r) => r.out == null || r.outOf === 'turn');
      const out = (r) => r.out == null ? span('quiet', '—') : r.outOf === 'turn' ? [span('quiet', 'turn '), fmtTok(r.out)] : fmtTok(r.out);
      const pos = (t) => div('bx-pos', styled(el('i'), { left: ((Math.min(t, T) / T) * 100).toFixed(1) + '%' }));
      const wbar = (r) => {
        const w = Math.sqrt(Math.max(0, r.weighted) / max) * 56;
        return [w >= 3 ? styled(el('i', { class: 'bx-wb' }), { width: w.toFixed(1) + 'px', background: roleColor(byLabel.get(r.role)) }) : el('i', { class: 'bx-wb none' }), fmtTok(r.weighted)];
      };
      const note = rows.length && rows.length < d.spent.requests ? ` · the ledger keeps the last ${rows.length} of ${d.spent.requests} requests` : '';
      return div('bx-adv', div('bx-card wide', el('h3', null, `Request ledger · ${plural(rows.length, 'request')}${note} `, mark('m', span('', ''))),
        el('p', { class: 'bx-why' }, 'Every model request: the base of every other number. Newest first; the bar is the request\'s price-weighted tokens on a square-root scale.'),
        div('bx-scroll', this.table(head, rows.map((r) => [mono(fmtT(r.t)), pos(r.t), [styled(el('i', { class: 'rk' }), { background: roleColor(byLabel.get(r.role)) }), r.role], r.model, fmtTok(r.input), fmtTok(r.read), fmtTok(r.write), out(r), wbar(r)]
          .concat(usd ? [r.usd != null ? r.usd.toFixed(3) : ''] : [], [r.tag ? span('pill', r.tag) : ''])), d.ledger ? 'No request yet.' : 'Loading…')),
        perTurn ? el('p', { class: 'bx-note' }, 'Claude Code reports output once per turn, not per request. ', b('turn'), ' marks a turn\'s whole output, shown at its last request; ',
          'the other requests of that turn show a dash. The weighted column counts that output once, in the marked row.') : null));
    }

    bxMethod() {
      const base = this.advMethod();
      return div('bx-adv', div('bx-card wide', el('h3', null, 'How to read the numbers'), this.legendEv(),
        el('p', { class: 'bx-note' }, 'All amounts are price-weighted tokens: a cache read counts ' + this.data.P.w.read + ', a cache write ' + this.data.P.w.write + ', output ' + this.data.P.w.out + '. Times are run time (mm:ss from the start).')), base);
    }
  }

  DESIGNS.b = StatsB;
}
// ==== concept B: end ====


// ==== concept C: begin ====
// Concept C, "Plain answers": the badge, the card and the page answer, in order, the questions a person asks about a
// run's savings, each with one sentence that states the answer with its numbers and one precise figure that proves it.
// Every number carries its kind: a full dot = measured, a half dot = derived, an empty dot = an estimate (data-ev m/d/e).
{
  const GREEN = '#63DB98', RED = '#FF8E9C';
  const GROUPS = [['coder', 'Coder', '#5EC8FF'], ['subagents', 'Subagents', '#A8E0FF'], ['supervision', 'Bello’s supervision', '#FFC266'], ['reviews', 'Reviews', '#AEB6C1']];
  const SAVER = { triage: ['Cheap triage', '#63DB98'], se: ['Smart Execution', '#B4F0CD'], distiller: ['Log distiller', '#3FB879'], nnc: ['No Need For Context', '#D6F7E3'], rework: ['Rework avoided', '#63DB98'] };
  const EVT = { m: 'measured: read from the run', d: 'derived: computed from measured usage with a stated assumption', e: 'estimate: a counterfactual, shown with its range' };
  const share = (a, b) => (b > 0 && a > 0 ? a / b : 0);
  // one precision rule for every share: one decimal (0.8%, 11.3%, 50.5%); a whole is 100%
  const pct1 = (x) => (x >= 0.9995 ? '100%' : fmtPct(Math.max(0, x || 0), 1));
  const pc = (a, b) => pct1(share(a, b));
  const kindOf = (r) => r.group === 'coder' ? 'coder' : r.group === 'subagents' ? 'subagents' : (r.id === 'supervisor' || r.id === 'triage') ? 'supervision' : 'reviews';
  const colorOf = (r) => GROUPS.find((g) => g[0] === kindOf(r))[2];
  const reduced = () => !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  const list = (items) => items.length <= 1 ? items.join('') : items.slice(0, -1).join(', ') + ' and ' + items[items.length - 1];
  const cap = (s) => s ? s[0].toUpperCase() + s.slice(1) : s;
  const mins = (sec) => sec < 90 ? Math.round(sec) + ' seconds' : Math.floor(sec / 60) + ' minutes';

  // the evidence mark: full, half or empty dot (9 px, a 1.5 px ring, sat on the x-height)
  function mark(kind) {
    const s = svg('svg', { class: 'cx-ev', width: 9, height: 9, viewBox: '0 0 10 10', 'aria-hidden': 'true' });
    if (kind === 'm') svg('circle', { cx: 5, cy: 5, r: 4.6, fill: 'currentColor' }, s);
    else {
      svg('circle', { cx: 5, cy: 5, r: 4.1, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.7 }, s);
      if (kind === 'd') svg('path', { d: 'M5 0.9 A4.1 4.1 0 0 1 5 9.1 Z', fill: 'currentColor' }, s);
    }
    return s;
  }
  // a number with its kind of evidence
  const n = (text, kind, cls) => el('span', { class: 'cx-n' + (cls ? ' ' + cls : ''), 'data-ev': kind, title: EVT[kind] }, text, mark(kind));
  const key = (color, cls) => styled(el('i', { class: 'cx-key' + (cls ? ' ' + cls : '') }), { '--c': color });
  const legendEv = () => div('cx-evleg', span('', mark('m'), 'measured'), span('', mark('d'), 'derived'), span('', mark('e'), 'estimate'));
  const P = (...kids) => el('p', { class: 'cx-p' }, ...kids);
  // a list of nodes joined as prose: a, b and c
  const listN = (items) => items.flatMap((x, i) => i === 0 ? [x] : [i === items.length - 1 ? ' and ' : ', ', x]);
  const nw = (...kids) => el('span', { class: 'cx-nw' }, ...kids);

  // whole cells (each 1% of a total) by the largest remainder, so they always add up to 100
  function cells(parts, total, count = 100) {
    const raw = parts.map((p) => share(p.v, total) * count);
    const out = raw.map(Math.floor);
    let left = Math.min(count, Math.round(raw.reduce((a, x) => a + x, 0))) - out.reduce((a, x) => a + x, 0);
    raw.map((x, i) => [x - Math.floor(x), i]).sort((a, b) => b[0] - a[0]).forEach(([, i]) => { if (left > 0) { out[i]++; left--; } });
    return out;
  }

  class StatsC extends Stats {
    constructor(button, opts) {
      super(button, opts);
      this.wrap.classList.add('sx', 'sx-c');
      document.documentElement.classList.add('sx-c-on');
      this.sigs = new Map();
      this.shown = '';
      this.renderBadge();
    }

    // ---- shared readings of the answer ----
    groups() {
      const d = this.data, sum = {};
      for (const r of d.byRole) sum[kindOf(r)] = (sum[kindOf(r)] || 0) + r.weighted;
      return GROUPS.map(([id, label, color]) => ({ id, label, color, v: sum[id] || 0 }));
    }
    savers() {
      const d = this.data;
      return d.saved.sources.filter((s) => s.v > 0).map((s) => ({ id: s.id, label: (SAVER[s.id] || [s.label])[0], color: (SAVER[s.id] || [0, GREEN])[1], v: s.v, est: s.kind === 'estimate', lo: s.lo, hi: s.hi }))
        .sort((a, b) => (a.est - b.est) || (b.v - a.v));
    }
    onNames() {
      const d = this.data, on = [];
      if (d.se.on) on.push('Smart Execution');
      if (d.triage.on) on.push('triage');
      if (d.distiller.on) on.push('Log distiller');
      if (d.nnc.on) on.push('No Need For Context');
      return on;
    }
    // what each saver that is on waits for, said plainly (an early or quiet run)
    waiting() {
      const d = this.data, out = [];
      if (d.se.on && d.se.weighted <= 0) out.push('Smart Execution saves on waits over ' + fmtDur(d.P.backgroundAfter));
      if (d.triage.on && d.triage.weighted <= 0) out.push('triage when the supervisor wakes');
      return out;
    }
    swap(slot, node, sig) {
      if (this.sigs.get(slot) === sig && slot.firstChild) return false;
      this.sigs.set(slot, sig);
      slot.replaceChildren(node);
      return true;
    }

    // ---- the badge: Saved 5.56M [strip] 50% / 1 bug caught before handoff ----
    renderBadge() {
      if (!this.sigs) return false;  // (the base constructor calls this before this class's fields exist)
      const d = this.data, ok = this.recorded();
      let word = 'Savings', value = '', pct = '', filled = 0, line2 = d ? 'not recorded by this Bello' : 'waiting for the first numbers', aria;
      if (ok) {
        const saved = d.saved.weighted, bugs = this.bugs().length;
        if (saved > 0) {
          word = 'Saved'; value = fmtTok(saved); pct = pct1(d.saved.pct); filled = Math.min(10, Math.round(d.saved.pct * 10));
          line2 = bugs ? plural(bugs, 'bug') + ' caught before handoff' : d.markers.length ? 'checks found no bugs' : 'no bugs found yet';
          aria = `Saved ${value} price-weighted tokens, ${pct} of what the run would have used without the savers. ${line2}. Open the report.`;
        } else {
          word = 'No saving yet';
          const on = this.onNames();
          line2 = on.length ? 'savers on: ' + on.join(', ') : 'no saver is switched on';
          if (bugs) line2 = plural(bugs, 'bug') + ' caught before handoff';
        }
      }
      const sig = JSON.stringify([word, value, pct, filled, line2]);
      if (sig === this.shown) return false;
      this.shown = sig;
      const row1 = span('cx-b1', span('cx-bw', word));
      if (value) {
        // the strip only once something is saved: ten cells, each 10% of what the run would have used
        const strip = span('cx-strip');
        strip.setAttribute('aria-hidden', 'true');
        for (let i = 0; i < 10; i++) strip.appendChild(el('i', { class: i < filled ? 'on' : '' }));
        row1.append(span('cx-bval', value), span('cx-bs', strip, span('cx-bpct', pct)));
      }
      this.badge.replaceChildren(span('cx-badge', row1, span('cx-b2', line2)));
      this.badge.setAttribute('aria-label', aria || ('Savings and checks: ' + word.toLowerCase() + ', ' + line2 + '. Open the report.'));
      return true;
    }

    // ---- the card: three short answers ----
    renderCard() {
      const d = this.data;
      if (!this.cc || !this.cardBody.contains(this.cc.root)) {
        const asof = div('cx-asof');
        const s = [div('cx-a'), div('cx-a'), div('cx-a')];
        const root = div('cx-card', div('cx-head', div('', div('cx-title', 'Savings and checks'), asof), span('cx-open', 'Full report →')), ...s,
          div('cx-foot', legendEv()));
        this.cc = { root, asof, s };
        this.cardBody.replaceChildren(root);
        this.sigs.delete(s[0]); this.sigs.delete(s[1]); this.sigs.delete(s[2]);
      }
      const asof = d ? this.asof() : 'no numbers yet';
      if (this.cc.asof.textContent !== asof) this.cc.asof.textContent = asof;
      const parts = !d ? [this.cardNote('Waiting for the first numbers of the run.')] : !this.recorded()
        ? [this.cardNote('This run was recorded by an older Bello. It kept no per-request usage, so there is nothing to count here; newer runs show their savings.')]
        : [this.cardSaved(), this.cardCaught(), this.cardNext()];
      this.cc.s.forEach((slot, i) => {
        const node = parts[i] || null;
        slot.hidden = !node;
        if (node) this.swap(slot, node, node.dataset.key || node.textContent + '|' + (node.dataset.sig || ''));
      });
    }

    cardNote(text) { return div('cx-ai cx-calm', P(text)); }

    answer(label, sentence, figure, sig) {
      const box = div('cx-ai', div('cx-al', label), div('cx-ab', sentence, figure || null));
      if (sig) box.dataset.sig = sig;
      return box;
    }

    // a thin bar of the run: spent by role, saved by saver, the possible extra as a dashed outline
    runBar(withPossible) {
      const d = this.data, base = d.saved.baseline || 1;
      const bar = div('cx-rbar');
      const add = (v, color, cls, label) => {
        if (v <= 0) return;
        const seg = styled(el('i', { class: cls || '' }), { flexGrow: String(v / base), '--c': color });
        hover(seg, [[label, fmtTok(v) + ' · ' + pc(v, base) + ' of the run']]);
        bar.appendChild(seg);
      };
      for (const s of this.savers()) add(s.v, s.color, s.est ? 'h' : '', s.label);
      add(d.spent.weighted, '#3A424E', 'sp', 'Spent');
      if (withPossible) {
        const extra = (d.potential || []).filter((p) => p.shown && p.kind === 'switch').reduce((a, p) => a + p.weighted, 0);
        if (extra > 0) bar.appendChild(styled(el('b', { class: 'cx-poss' }), { left: (share(d.saved.weighted, base) * 100).toFixed(3) + '%', width: (share(Math.min(extra, d.spent.weighted), base) * 100).toFixed(3) + '%' }));
      }
      return bar;
    }

    cardSaved() {
      const d = this.data, s = d.saved;
      if (s.weighted <= 0) {
        const wait = this.waiting();
        const t = mins(d.now);
        const sentence = P(b('Nothing saved yet'), wait.length ? ': ' + list(wait) + '; ' + (wait.length > 1 ? 'neither has' : 'that has not') + ' happened in the first ' + t + '.'
          : ': no saver that is on has had its moment yet.');
        const fig = div('cx-fig cx-kv', span('', 'Spent so far ', n(fmtTok(d.spent.weighted), 'm', 'cx-strong'), ' · ' + plural(d.spent.requests, 'request') + ' · ',
          n(pct1(d.cacheHit), 'm'), ' from cache'));
        return this.answer('Saved', sentence, fig);
      }
      const src = this.savers();
      const sentence = P(n(fmtTok(s.weighted), s.estimated > 0 && s.derived <= 0 ? 'e' : 'd', 'cx-big'), ' saved: ', b(pct1(s.pct)), ' of the ', n(fmtTok(s.baseline), 'd'), ' this run would have used without the savers.');
      const leg = div('cx-mini');
      for (const x of src.slice(0, 3)) leg.appendChild(span('', key(x.color, x.est ? 'h' : ''), span('cx-ml', x.label), n((x.est ? '≈' : '') + fmtTok(x.v), x.est ? 'e' : 'd')));
      leg.appendChild(span('', key('#3A424E'), span('cx-ml', 'Spent'), n(fmtTok(d.spent.weighted), 'm')));
      return this.answer('Saved', sentence, div('cx-fig', this.runBar(false), leg), src.map((x) => Math.round(share(x.v, s.baseline) * 400)).join(','));
    }

    cardCaught() {
      const d = this.data, bugs = this.bugs(), fixed = bugs.filter((x) => x.outcome === 'fixed').length;
      const cost = span('', 'The checks cost ', n(fmtTok(d.checks.weighted), 'm'), ', ' + pc(d.checks.weighted, d.spent.weighted) + ' of the spend.');
      let sentence;
      if (!bugs.length) {
        sentence = d.markers.length ? P(b('No bugs found'), ': the completion review and the adversary checked the work at each “ready” and found nothing. ', cost)
          : P(b('No bugs found yet'), ': the review and the adversary check when the coder declares the work ready (not yet). ', cost);
      } else {
        const state = fixed === bugs.length ? (bugs.length === 1 ? 'fixed' : 'all fixed') : (bugs.length - fixed) + ' being fixed';
        sentence = P(b(plural(bugs.length, 'bug') + ' caught before handoff'), ', ' + state + '; rework avoided ', n('≈' + fmtTok(d.early.mid), 'e'), '. ', cost);
      }
      // the time line only once there is something on it; until then one line in the same reserved height
      const fig = d.markers.length || d.early.rows.length ? this.timeline(false)
        : div('cx-fig cx-tlbox cx-tlnone', span('cx-mute', 'The checks run at the coder’s first “ready”; none yet.'));
      const box = this.answer('Caught', sentence, fig);
      box.dataset.key = sentence.textContent + '|' + d.early.rows.map((x) => x.id + x.outcome).join(',') + '|' + d.markers.length + '|' + (fig.classList.contains('cx-tlnone') ? 0 : this.axisEnd() + '|' + Math.floor(d.now / 30));
      return box;
    }

    axisEnd() {
      const now = Math.max(this.data.now || 0, 60);
      return this.o.moving() ? Math.ceil(now / 600) * 600 : now;
    }

    // the run's time line: the coder's "ready" moments and each finding
    timeline(big) {
      // a moving run's axis ends at the next 10 minutes, so nothing on it shifts while the numbers refresh
      const d = this.data, W = big ? 520 : 362, H = big ? 40 : 30, T = this.axisEnd(), x = (t) => 4 + (Math.min(t, T) / T) * (W - 8);
      const s = svg('svg', { class: 'cx-tl', width: W, height: H, viewBox: `0 0 ${W} ${H}`, 'aria-hidden': 'true' });
      svg('line', { x1: 4, x2: W - 4, y1: 10, y2: 10, stroke: '#232932', 'stroke-width': 2 }, s);
      svg('line', { x1: 4, x2: x(d.now), y1: 10, y2: 10, stroke: '#3A424E', 'stroke-width': 2 }, s);
      for (const m of d.markers) {
        svg('line', { x1: x(m.t), x2: x(m.t), y1: 3, y2: 17, stroke: '#5EC8FF', 'stroke-width': 1.5 }, s);
      }
      for (const r of d.early.rows) {
        const c = svg('circle', { cx: x(r.t), cy: 10, r: 4.5, fill: r.kind === 'false' ? '#13171C' : RED, stroke: r.kind === 'false' ? '#8C95A2' : '#13171C', 'stroke-width': 2 }, s);
        svg('title', null, c, r.id + ' · ' + fmtT(r.t) + ' · ' + r.title);
      }
      svg('text', { x: 4, y: H - 2, class: 'cx-tlx' }, s, '00:00');
      svg('text', { x: W - 4, y: H - 2, class: 'cx-tlx', 'text-anchor': 'end' }, s, fmtT(T));
      const leg = div('cx-tlleg');
      if (d.early.rows.length) leg.appendChild(span('', key(RED, 'dot'), 'a bug found'));
      if (d.markers.length) leg.appendChild(span('', key('#5EC8FF', 'tick'), 'coder: “ready”'));
      const box = div('cx-fig cx-tlbox', s, leg.firstChild ? leg : null);
      return box;
    }

    cardNext() {
      const d = this.data, shown = (d.potential || []).filter((p) => p.shown);
      if (!shown.length) return this.answer('Next', P('Every saver that applies here is on, or would save under ' + fmtPct(d.P.show) + ' of this run.'));
      const t = shown[0], early = d.saved.weighted <= 0;
      const sentence = P(b(t.label), t.kind === 'proposal' ? ' (a proposed mode)' : '', ' would save ', n('≈' + fmtTok(t.weighted), 'e', 'cx-strong'), ' more, ' + pct1(t.pct) + ' of ' + (early ? 'the ' + fmtTok(d.saved.baseline) + ' so far' : 'the run') + ': an estimate. ' + t.quality);
      const more = shown.slice(1).map((p) => p.label + ' ≈' + fmtTok(p.weighted));
      return this.answer('Next', sentence, div('cx-fig cx-cmd', t.kind === 'proposal' ? span('cx-mute', 'Not in Bello yet') : el('code', null, t.how), more.length ? span('cx-mute', 'also ' + more.join(', ')) : null));
    }

    // ---- the page ----
    // a tab list: roving tabindex, Left/Right/Home/End move the choice
    tablist(cls, attr, items, panelId, pick) {
      const list = el('div', { class: cls, role: 'tablist' });
      for (const [k, label] of items) {
        list.appendChild(el('button', { type: 'button', role: 'tab', id: 'cx-tab-' + k, [attr]: k, 'aria-selected': 'false', 'aria-controls': panelId, tabindex: '-1', onclick: () => pick(k) }, label));
      }
      list.addEventListener('keydown', (e) => {
        const tabs = [...list.querySelectorAll('[role=tab]')], i = tabs.indexOf(document.activeElement);
        if (i < 0) return;
        const j = e.key === 'ArrowRight' ? (i + 1) % tabs.length : e.key === 'ArrowLeft' ? (i - 1 + tabs.length) % tabs.length : e.key === 'Home' ? 0 : e.key === 'End' ? tabs.length - 1 : -1;
        if (j < 0) return;
        e.preventDefault();
        tabs[j].focus();
        tabs[j].click();
      });
      return list;
    }
    markTabs(list, attr, current) {
      for (const tab of list.querySelectorAll('[role=tab]')) {
        const on = tab.getAttribute(attr) === current;
        tab.classList.toggle('on', on);
        tab.setAttribute('aria-selected', on ? 'true' : 'false');
        tab.tabIndex = on ? 0 : -1;
      }
    }

    buildPage() {
      const tabs = this.tablist('cx-tabs', 'data-tab', [['overview', 'Report'], ['advanced', 'Advanced']], 'cx-panel', (k) => { if (k !== this.tab) this.setTab(k); });
      this.tabsEl = tabs;
      this.pageAsof = div('cx-pasof');
      this.pageBody = el('div', { class: 'cx-body', id: 'cx-panel', role: 'tabpanel' });
      this.pageEl = el('div', { class: 'statsPage sx sx-c', id: 'statsPage', role: 'dialog', 'aria-label': 'Savings and checks', hidden: true },
        el('header', { class: 'cx-phead' },
          el('button', { type: 'button', class: 'back', onclick: () => this.closePage() }, '← Back to the run'),
          div('cx-ptitle', el('h2', null, 'Savings and checks'), this.pageAsof), tabs),
        this.pageBody);
      document.body.appendChild(this.pageEl);
      // the question being read is marked in the index
      let raf = 0;
      this.pageEl.addEventListener('scroll', () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; this.spy(); }); }, { passive: true });
    }

    spy() {
      if (this.tab !== 'overview' || !this.ov || !this.ov.slots.length) return;
      const at = this.pageEl.scrollTop + this.pageEl.clientHeight >= this.pageEl.scrollHeight - 4 ? this.ov.slots.length - 1
        : Math.max(0, this.ov.slots.reduce((acc, slot, i) => slot.getBoundingClientRect().top <= 140 ? i : acc, 0));
      this.ov.items.forEach((item, i) => item.classList.toggle('on', i === at));
    }

    renderPage(force) {
      if (!this.page) return;
      const d = this.data;
      const asof = [this.o.title(), d ? this.asof() : 'waiting for the first numbers'].filter(Boolean).join(' · ');
      if (this.pageAsof.textContent !== asof) this.pageAsof.textContent = asof;
      this.markTabs(this.tabsEl, 'data-tab', this.tab);
      this.pageBody.setAttribute('aria-labelledby', 'cx-tab-' + this.tab);
      if (!this.recorded()) {
        const text = d ? 'This run was recorded by an older Bello. It kept no per-request usage, so its savings and checks cannot be counted; runs of a newer Bello show them here.'
          : 'Waiting for the first numbers of the run.';
        if (this.pageKey !== text) { this.pageKey = text; this.pageBody.replaceChildren(div('cx-calmpage', el('p', null, text))); }
        return;
      }
      const top = this.pageEl.scrollTop;
      if (this.tab === 'overview') this.renderOverview(force); else this.renderAdvanced(force);
      this.pageEl.scrollTop = top;
    }

    setTab(tab) { this.tab = tab; this.pageKey = ''; this.renderPage(true); this.pageEl.scrollTop = 0; }

    renderOverview(force) {
      if (force || !this.ov || this.pageKey !== 'overview' || !this.pageBody.contains(this.ov.root)) {
        const idx = el('ol', { class: 'cx-idx' });
        const ans = div('cx-ans');
        const root = div('cx-ov', el('nav', { class: 'cx-nav', 'aria-label': 'Questions' }, div('cx-navh', 'Questions'), idx, legendEv()), ans);
        this.ov = { root, idx, ans, slots: [], items: [], bodies: [], ias: [], links: null };
        this.pageKey = 'overview';
        this.pageBody.replaceChildren(root);
      }
      const qs = [
        ['How much did this run save?', () => this.q1()],
        ['Where did the saving come from?', () => this.q2()],
        ['What did the checks catch, and what did they cost?', () => this.q3()],
        ['What would save more?', () => this.q4()],
        ['How sure are these numbers?', () => this.q5()],
        ['Where did the spending go?', () => this.q6()],
      ];
      qs.forEach(([q, build], i) => {
        if (!this.ov.slots[i]) {
          const body = div('cx-qin');
          const slot = el('section', { class: 'cx-q', id: 'cx-q' + (i + 1), 'aria-labelledby': 'cx-qt' + (i + 1) },
            div('cx-qh', span('cx-qn', String(i + 1)), el('h3', { id: 'cx-qt' + (i + 1) }, q)), body);
          const ia = span('cx-ia');
          const item = el('li', null, el('button', { type: 'button', onclick: () => slot.scrollIntoView({ block: 'start', behavior: reduced() ? 'auto' : 'smooth' }) },
            span('cx-in', String(i + 1)), span('cx-iq', q), ia));
          this.ov.slots.push(slot); this.ov.items.push(item); this.ov.bodies.push(body); this.ov.ias.push(ia);
          this.ov.ans.appendChild(slot); this.ov.idx.appendChild(item);
          if (i === 4) { this.ov.links = div('cx-links'); slot.appendChild(this.ov.links); }
        }
        const [answer, node, sig] = build();
        this.swap(this.ov.bodies[i], node, node.textContent + '|' + (sig || ''));
        const ans = Array.isArray(answer) ? answer : [answer];
        const text = ans.map((x) => typeof x === 'string' ? x : x.textContent).join('');
        if (this.sigs.get(this.ov.ias[i]) !== text) { this.sigs.set(this.ov.ias[i], text); this.ov.ias[i].replaceChildren(...ans); }
      });
      this.q5links();
      this.spy();
    }

    // Q1: the sentence, the token field and its legend table (both read in the same order)
    q1() {
      const d = this.data, s = d.saved, base = s.baseline, any = s.weighted > 0;
      const groups = this.groups().filter((g) => g.v > 0), sav = this.savers();
      const fg = groups.slice().reverse();  // the coder's cells sit next to the saving (and under the dashed ones)
      const parts = fg.map((g) => ({ v: g.v, color: g.color, cls: 'sp', label: g.label + ' · spent' })).concat(sav.map((x) => ({ v: x.v, color: x.color, cls: x.est ? 'h' : 'sv', label: x.label + ' · saved' })));
      const counts = cells(parts, base);
      const spentN = counts.slice(0, groups.length).reduce((a, x) => a + x, 0);
      const possible = (d.potential || []).filter((p) => p.kind === 'switch' && p.weighted > 0);
      const possCells = cells(possible.map((p) => ({ v: p.weighted })), base);
      const possN = Math.min(spentN, possCells.reduce((a, x) => a + x, 0));
      const field = div('cx-field');
      field.setAttribute('role', 'img');
      field.setAttribute('aria-label', 'One hundred cells, each 1% of what the run would have used: ' + parts.map((p, i) => p.label + ' ' + counts[i]).join(', ') + (possN ? ', of the spent cells ' + possN + ' could be saved too' : ''));
      let k = 0;
      parts.forEach((p, i) => {
        for (let j = 0; j < counts[i]; j++, k++) {
          const poss = k >= spentN - possN && k < spentN;
          const c = styled(el('i', { class: p.cls + (poss ? ' poss' : '') }), { '--c': p.color });
          hover(c, [[p.label, fmtTok(p.v) + ' · ' + pc(p.v, base) + ' of ' + fmtTok(base)]].concat(poss ? ['could be saved too: ' + possible.map((x) => x.label).join(', ')] : []));
          field.appendChild(c);
        }
      });
      for (; k < 100; k++) field.appendChild(el('i', { class: 'none' }));
      const rows = [];
      const row = (cls, mk, label, value, ev, pctText, cellsN) => rows.push(el('tr', { class: cls }, el('td', { class: 'k' }, mk), el('td', null, label),
        el('td', { class: 'v' }, value != null ? n(value, ev) : ''), el('td', { class: 'p' }, pctText), el('td', { class: 'c' }, cellsN == null ? '' : String(cellsN))));
      // the table lists the parts in the field's order: reviews and supervision first, the coder next to the saving
      row('grp', key('#3A424E'), b('Spent'), fmtTok(d.spent.weighted), 'm', any ? pc(d.spent.weighted, base) : '100%', spentN);
      fg.forEach((g, i) => row('sub', key(g.color), g.label, fmtTok(g.v), 'm', pc(g.v, base), counts[i]));
      if (any) {
        row('grp', key(GREEN), b('Saved'), fmtTok(s.weighted), s.derived > 0 ? 'd' : 'e', pc(s.weighted, base), counts.slice(groups.length).reduce((a, x) => a + x, 0));
        sav.forEach((x, i) => row('sub', key(x.color, x.est ? 'h' : ''), x.label + (x.est ? ' (' + fmtTok(x.lo) + '–' + fmtTok(x.hi) + ')' : ''), (x.est ? '≈' : '') + fmtTok(x.v), x.est ? 'e' : 'd', pc(x.v, base), counts[groups.length + i]));
        row('tot', '', b('Without the savers'), fmtTok(base), 'd', '100%', 100);
      }
      possible.forEach((p, i) => row('poss', key('#C9CED6', 'dash'), p.label + ' (off)', '≈' + fmtTok(p.weighted), 'e', pc(p.weighted, base), ((c) => c > 0 ? c + ' dashed' : '0')(possible.length === 1 ? possN : possCells[i])));
      const table = el('table', { class: 'cx-lt' }, el('tr', null, el('th', null, ''), el('th', null, ''), el('th', { class: 'v' }, 'tokens'), el('th', { class: 'p' }, any ? 'of the run' : 'of the spend'), el('th', { class: 'c' }, 'cells')), ...rows);
      const each = fmtTok(base / 100);
      const note = el('p', { class: 'cx-note' }, (any ? `Each cell is 1% of the run without the savers (${each}).` : `Each cell is 1% of what the run has spent so far (${each}).`)
        + ' Cells are whole percents, rounded so they add up to 100: a part under half a percent may show no cell.'
        + (possible.length ? ' A dashed ring marks a spent cell that the switched-off savers could also have saved; it is drawn on the coder’s cells, though the replay does not say whose spending it would cut.' : ''));
      let sentence, answer;
      if (any) {
        sentence = el('p', { class: 'cx-lead' }, 'This run saved ', n(fmtTok(s.weighted), 'd', 'cx-hero'), ' price-weighted tokens: ', b(pct1(s.pct)), ' of the ', n(fmtTok(base), 'd'),
          ' it would have used without the savers. It spent ', n(fmtTok(d.spent.weighted), 'm'), ' over ' + plural(d.spent.requests, 'request') + '.');
        answer = [nw(fmtTok(s.weighted), mark('d'), '\u00a0·'), ' ', nw(pct1(s.pct) + ' of the run')];
      } else {
        const wait = this.waiting();
        sentence = el('p', { class: 'cx-lead' }, 'Nothing yet. ', 'So far the run spent ', n(fmtTok(d.spent.weighted), 'm', 'cx-hero'), ' over ' + plural(d.spent.requests, 'request') + '. ',
          wait.length ? cap(list(wait)) + '; ' + (wait.length > 1 ? 'neither has' : 'that has not') + ' happened in the first ' + mins(d.now) + '.' : 'No saver that is on has had its moment yet.');
        answer = [nw('Nothing yet\u00a0·'), ' ', nw(fmtTok(d.spent.weighted), mark('m'), ' spent')];
      }
      return [answer, div('', sentence, div('cx-q1fig', div('cx-fieldbox', field, div('cx-fieldcap', '100 cells = ' + fmtTok(base))), div('cx-ltbox', table, note))), counts.join(',') + '|' + possN];
    }

    // Q2: ranked bars for what the savers that are on derived; the estimate under a hairline as text with its range
    q2() {
      const d = this.data, P = d.P, s = d.saved, sav = this.savers(), tr = d.triage, se = d.se;
      const why = {
        triage: tr.calls ? `${tr.noops} of ${plural(tr.calls, 'supervisor wake')} closed by a small model without a full review` : 'saves when the supervisor wakes; no wake yet',
        se: se.longWaits ? `${plural(se.longWaits, 'long wait')} held without polling; ${plural(se.polls, 'poll')} avoided` : `saves on waits over ${fmtDur(P.backgroundAfter)}; no such wait yet`,
        distiller: `cut ${fmtTok(d.distiller.cut)} tokens of tool output`,
        nnc: plural(d.nnc.rows.length, 'compression') + ' of older history',
      };
      const der = sav.filter((x) => !x.est), est = sav.filter((x) => x.est);
      // the savers that are on but have not had their moment: one plain line each, no empty bar
      const idle = [];
      if (se.on && !der.some((x) => x.id === 'se')) idle.push(['Smart Execution', `on · saves on waits over ${fmtDur(P.backgroundAfter)} · no such wait yet`]);
      if (tr.on && !der.some((x) => x.id === 'triage')) idle.push(['Cheap triage', tr.calls ? `on · ${plural(tr.calls, 'wake')} screened, none closed yet` : 'on · saves when the supervisor wakes · no wake yet']);
      if (d.distiller.on && !der.some((x) => x.id === 'distiller')) idle.push(['Log distiller', 'on · no long tool output yet']);
      const max = Math.max(1, ...der.map((x) => x.v));
      const bars = div('cx-bars');
      if (der.length) bars.appendChild(div('cx-bar cx-barh', span('', ''), span('', ''), span('', 'tokens'), span('', 'of the saving')));
      for (const x of der) {
        const track = div('cx-track');
        track.appendChild(styled(el('i'), { width: Math.max(0.6, share(x.v, max) * 100).toFixed(2) + '%', '--c': x.color }));
        bars.appendChild(div('cx-bar', div('cx-bl', b(x.label), span('', why[x.id] || '')), track, div('cx-bv', n(fmtTok(x.v), 'd')), div('cx-bp', pc(x.v, s.weighted))));
      }
      for (const x of est) {
        // an estimate is not drawn on the derived bars' scale: its range gets its own small strip, 0 to its high end
        const strip = div('cx-rng cx-rng2');
        strip.append(styled(el('b'), { left: (share(x.lo, x.hi) * 100).toFixed(1) + '%', width: (100 - share(x.lo, x.hi) * 100).toFixed(1) + '%' }), styled(el('i'), { left: (share(x.v, x.hi) * 100).toFixed(1) + '%' }));
        bars.appendChild(div('cx-bar cx-bare', div('cx-bl', b(x.label + ' (an estimate)'), span('', plural(d.early.caught, 'bug') + ' caught before handoff; only the rework on top of the fix counts')),
          div('cx-rngbox', strip, div('cx-rngx', share(x.lo, x.hi) >= 0.15 ? span('', '0') : null, styled(span('cx-rlo', fmtTok(x.lo)), { left: (share(x.lo, x.hi) * 100).toFixed(1) + '%' }), span('cx-rhi', fmtTok(x.hi)))),
          div('cx-bv', n('≈' + fmtTok(x.v), 'e')), div('cx-bp', pc(x.v, s.weighted))));
      }
      const idleBox = idle.length ? div('cx-idle', ...idle.map(([name, text]) => div('', b(name), span('cx-mute', ' ' + text)))) : null;
      const t = d.time;
      const time = t.saved < 1 && t.checksAdded < 1 ? el('p', { class: 'cx-p cx-time' }, 'Time: no wall time saved yet, and the checks have not made the coder wait.') : el('p', { class: 'cx-p cx-time' }, 'Time: Smart Execution saved ', n(fmtDur(t.saved), 'd'), ' of wall time (no poll lag ' + fmtDur(t.lagSec) + ', parallel tools ' + fmtDur(t.parallelSec) + '); the checks added ', n(fmtDur(t.checksAdded), 'm'), ' while the coder waited for them.');
      let sentence, answer;
      if (s.weighted > 0) {
        const top = der[0] || sav[0];
        const rest = der.slice(1).map((x) => nw(x.label + ' ', n(fmtTok(x.v), 'd'))).concat(est.map((x) => nw('an estimated ', n('≈' + fmtTok(x.v), 'e'), ' of rework avoided')));
        sentence = el('p', { class: 'cx-lead' }, top.est ? 'Only from the estimate: ' : (share(top.v, s.weighted) >= 0.995 ? 'All from ' : 'Mostly from ') + top.label.toLowerCase().replace('smart execution', 'Smart Execution') + ': ', n(fmtTok(top.v), top.est ? 'e' : 'd'), ', ' + pc(top.v, s.weighted) + ' of the saving.', ...(rest.length ? [' Then ', ...listN(rest), '.'] : []));
        answer = der.length ? [(share(der[0].v, s.weighted) >= 0.995 ? 'All from ' : 'Mostly ') + (der[0].id === 'se' ? der[0].label : der[0].label.toLowerCase()) + ', ', nw(pc(der[0].v, s.weighted))] : 'Rework estimate only';
      } else {
        sentence = el('p', { class: 'cx-lead' }, idle.length ? 'Nothing yet: the savers that are on are waiting for their moment.' : 'Nothing: no saver is switched on for this run.');
        answer = 'Nothing yet';
      }
      return [answer, div('', sentence, der.length || est.length ? bars : null, idleBox, time), sav.map((x) => Math.round(share(x.v, max) * 300)).join(',')];
    }

    // Q3: the findings and what the checks cost
    q3() {
      const d = this.data, e = d.early, bugs = this.bugs(), fixed = bugs.filter((x) => x.outcome === 'fixed').length;
      const checks = d.byRole.filter((r) => r.group === 'checks').sort((a, b2) => b2.weighted - a.weighted);
      const cost = d.checks.weighted;
      const lst = div('cx-finds');
      const max = Math.max(1, ...e.rows.map((r) => r.high || 0));
      for (const r of e.rows) {
        const range = div('cx-rng');
        range.append(styled(el('b'), { left: (share(r.low, max) * 100).toFixed(1) + '%', width: Math.max(1, share(r.high - r.low, max) * 100).toFixed(1) + '%' }), styled(el('i'), { left: (share(r.mid, max) * 100).toFixed(1) + '%' }));
        const by = d.byRole.find((x) => x.id === r.by);
        lst.appendChild(div('cx-find', n(fmtT(r.t), 'm', 'cx-ft'), div('cx-fby', key(by ? colorOf(by) : '#AEB6C1'), r.byLabel), div('cx-fti', b(r.id + ' '), r.title, r.note ? el('small', null, r.note) : null),
          span('cx-fst st-' + r.outcome, r.outcome), div('cx-fav', range, n(r.kind === 'false' ? '≈' + fmtTok(r.mid) : '≈' + fmtTok(r.mid), 'e'))));
      }
      if (!e.rows.length) lst.appendChild(div('cx-empty', d.markers.length ? 'The completion review and the adversary checked the work each time the coder declared it ready and found nothing.'
        : 'The runtime supervisor watches while the coder works; the completion review and the adversary check when the coder declares the work ready, which it has not done yet.'));
      const cbar = div('cx-cbar'), cleg = div('cx-cleg');
      for (const [gid, gname] of [['supervision', 'Bello’s supervision'], ['reviews', 'Reviews']]) {
        const part = checks.filter((r) => kindOf(r) === gid && r.weighted > 0);
        if (!part.length) continue;
        const sub = part.reduce((a, r) => a + r.weighted, 0);
        const grp = styled(div('cx-cgrp'), { flexGrow: String(sub) });
        for (const r of part) {
          const seg = styled(el('i'), { flexGrow: String(r.weighted), '--c': colorOf(r) });
          hover(seg, [[r.label, fmtTok(r.weighted) + ' · ' + pc(r.weighted, cost) + ' of the checks']]);
          grp.appendChild(seg);
        }
        cbar.appendChild(grp);
        cleg.appendChild(div('cx-cg', div('cx-cgh', key(colorOf(part[0])), b(gname + ' '), n(fmtTok(sub), 'm'), span('cx-mute', ' ' + pc(sub, cost) + ' of the checks')),
          div('cx-cgi', ...part.map((r) => span('', r.label + ' ', n(fmtTok(r.weighted), 'm'))))));
      }
      const extra = el('p', { class: 'cx-note' }, plural(e.falseFiltered, 'false alarm') + ' filtered out by the findings checker · ' + (d.blocked.length ? plural(d.blocked.length, 'risky command') + ' blocked: ' + d.blocked.map((x) => x.title).join('; ') : 'no risky command blocked') + '.');
      let sentence, answer;
      if (bugs.length) {
        sentence = el('p', { class: 'cx-lead' }, 'They caught ', b(plural(bugs.length, 'bug') + ' before handoff'), fixed === bugs.length ? (bugs.length === 1 ? '; it is fixed' : '; all are fixed') : '; ' + (bugs.length - fixed) + ' still being fixed',
          '. They cost ', n(fmtTok(cost), 'm'), ', ' + pc(cost, d.spent.weighted) + ' of the spend, and avoided ', n('≈' + fmtTok(e.mid), 'e'), ' of rework (' + fmtTok(e.low) + '–' + fmtTok(e.high) + ').');
        answer = [nw(plural(bugs.length, 'bug') + (fixed === bugs.length ? ', fixed' : '') + '\u00a0·'), ' ', nw('checks ' + fmtTok(cost), mark('m'))];
      } else {
        sentence = el('p', { class: 'cx-lead' }, d.markers.length ? 'No bugs found. The checks cost ' : 'No bugs so far. The checks have cost ', n(fmtTok(cost), 'm'), ', ' + pc(cost, d.spent.weighted) + ' of the spend.');
        answer = [nw((d.markers.length ? 'No bugs found' : 'No bugs yet') + '\u00a0·'), ' ', nw('checks ' + fmtTok(cost), mark('m'))];
      }
      const head = div('cx-findh', span('', 'found'), span('', 'by'), span('', 'finding'), span('', 'status'), span('', 'rework avoided, low–high'));
      return [answer, div('', sentence, e.rows.length ? head : null, lst, div('cx-sub', 'What the checks cost, by role'), cbar, cleg, extra), checks.map((r) => Math.round(r.weighted / 1000)).join(',')];
    }

    // Q4: the savers that are off
    q4() {
      const d = this.data, pot = d.potential || [], shown = pot.filter((p) => p.shown);
      const rows = div('cx-offs');
      const waits = { nnc: `fires at ${fmtTok(d.P.nnc.threshold)}; the coder is at ${fmtTok(d.nnc.coderCtx)}`, keepwarm: d.rebuilds ? 'nothing to save yet' : 'no pause yet', distiller: 'no long output yet' };
      for (const p of pot) {
        rows.appendChild(div('cx-off' + (p.shown ? ' shown' : ''), key('#C9CED6', 'dash'), div('cx-offn', b(p.label), span('', p.quality + (p.kind === 'proposal' ? ' A proposed mode: Bello does not have it yet.' : ''))),
          div('cx-offv', p.weighted > 0 ? n('≈' + fmtTok(p.weighted), 'e') : span('cx-wait', cap(waits[p.id] || 'nothing to save on yet')), p.weighted > 0 ? span('cx-mute', pct1(p.pct) + ' of the run') : null),
          div('cx-offc', p.kind === 'proposal' ? span('cx-mute', 'proposed') : el('code', null, p.how))));
      }
      let sentence, answer;
      if (shown.length) {
        const t = shown[0];
        sentence = el('p', { class: 'cx-lead' }, 'Switching on ', b(t.label), ' would have saved ', n('≈' + fmtTok(t.weighted), 'e'), ' more, ' + pct1(t.pct) + ' of ' + (d.saved.weighted > 0 ? 'the run' : 'the ' + fmtTok(d.saved.baseline) + ' so far') + '; an estimate. ' + t.quality);
        answer = [nw(t.label), ' ', nw('≈' + fmtTok(t.weighted), mark('e'))];
      } else {
        sentence = el('p', { class: 'cx-lead' }, 'Nothing worth switching on: every saver that applies is on, or would save under ' + fmtPct(d.P.show) + ' of this run.');
        answer = 'Nothing above ' + fmtPct(d.P.show);
      }
      return [answer, div('', sentence, rows, el('p', { class: 'cx-note' }, 'A switched-off saver is suggested on the badge and the card only above ' + fmtPct(d.P.show) + ' of the run.')), ''];
    }

    // Q5: derived against estimated, the legend and the ways into the details
    q5() {
      const d = this.data, s = d.saved;
      const fig = div('cx-sure');
      if (s.weighted > 0) {
        const bar = div('cx-surebar');
        if (s.derived > 0) bar.appendChild(styled(el('i', { class: 'sv' }), { flexGrow: String(s.derived), '--c': GREEN }));
        if (s.estimated > 0) bar.appendChild(styled(el('i', { class: 'h' }), { flexGrow: String(Math.max(s.estimated, s.weighted * 0.006)), '--c': GREEN }));
        fig.append(bar, div('cx-sureleg', span('', key(GREEN), 'derived ', n(fmtTok(s.derived), 'd'), ' ' + pc(s.derived, s.weighted)),
          s.estimated > 0 ? span('', key(GREEN, 'h'), 'estimate ', n('≈' + fmtTok(s.estimated), 'e'), ' ' + pc(s.estimated, s.weighted)) : span('cx-mute', 'no estimate in the saving')));
      }
      const kinds = el('dl', { class: 'cx-kinds' },
        el('dt', null, mark('m'), 'Measured'), el('dd', null, 'Read from the run’s records: spending, spending by role, cache, requests, times.'),
        el('dt', null, mark('d'), 'Derived'), el('dd', null, 'Computed from measured usage with one stated assumption: what the savers that are on saved.'),
        el('dt', null, mark('e'), 'Estimate'), el('dd', null, 'A counterfactual with a range: rework avoided, and what the switched-off savers would save.'));
      const offs = (d.potential || []).filter((p) => p.kind === 'switch' && p.weighted > 0);
      const offText = offs.length ? listN(offs.map((p) => nw('the switched-off ' + p.label + ' would save (', n('≈' + fmtTok(p.weighted), 'e'), ')'))) : [];
      let sentence, answer;
      if (s.weighted > 0) {
        sentence = s.estimated > 0
          ? el('p', { class: 'cx-lead' }, b(pc(s.derived, s.weighted)), ' of the saving (', n(fmtTok(s.derived), 'd'), ') is derived from measured usage; ', b(pc(s.estimated, s.weighted)), ' (', n('≈' + fmtTok(s.estimated), 'e'), ') is an estimate with a range. What the run spent (', n(fmtTok(d.spent.weighted), 'm'), ') is measured.')
          : el('p', { class: 'cx-lead' }, 'All of the saving (', n(fmtTok(s.derived), 'd'), ') is derived from measured usage; no part of it is an estimate. What the run spent (', n(fmtTok(d.spent.weighted), 'm'), ') is measured.'
            + (offs.length ? ' The only estimates are what the switched-off savers would save.' : ''));
        answer = s.estimated > 0 ? [nw(pc(s.derived, s.weighted) + ' derived\u00a0·'), ' ', nw(pc(s.estimated, s.weighted) + ' estimate')] : 'All derived; no estimate in it';
      } else {
        sentence = el('p', { class: 'cx-lead' }, 'What the run spent (', n(fmtTok(d.spent.weighted), 'm'), ') is measured. ',
          ...(offs.length ? ['The only estimate shown so far is what ', ...offText, '.'] : ['Nothing else is shown yet: savings will be derived; rework and the switched-off savers are estimates.']));
        answer = offs.length ? 'Spent is measured; one estimate' + (offs.length > 1 ? ' per switched-off saver' : '') : 'All measured so far';
      }
      return [answer, div('', sentence, fig, kinds), String(Math.round(share(s.derived, s.weighted) * 200))];
    }

    // Q5's ways into Advanced: built once, their words updated in place (a focused link survives a refresh)
    q5links() {
      const d = this.data, box = this.ov.links;
      if (!box) return;
      const items = [['mech', 'How did each saver earn its number?'], ['rework', d.early.rows.length ? 'Why is rework avoided ≈' + fmtTok(d.early.mid) + '?' : 'How is rework avoided counted?'],
        ['ledger', 'Every request (' + d.spent.requests + ')'], ['method', 'How is each number counted?']];
      if (!box.firstChild) {
        for (const [k] of items) {
          box.appendChild(el('button', { type: 'button', class: 'cx-link', 'data-go': k, onclick: () => {
            this.tab = 'advanced'; this.adv = k; this.pageKey = ''; this.renderPage(true); this.pageEl.scrollTop = 0;
            const tab = this.av && this.av.nav.querySelector('[data-adv="' + k + '"]');
            if (tab) tab.focus({ preventScroll: true });
          } }));
        }
      }
      items.forEach(([k, text], i) => { const btn = box.children[i]; if (btn.textContent !== text + ' →') btn.textContent = text + ' →'; });
    }

    // Q6: spending by role
    q6() {
      const d = this.data, total = d.spent.weighted, rows = d.byRole.slice().sort((a, b2) => b2.weighted - a.weighted);
      const max = Math.max(1, ...rows.map((r) => r.weighted));
      const bars = div('cx-roles');
      for (const r of rows) {
        const track = div('cx-track');
        track.appendChild(styled(el('i'), { width: Math.max(0.6, share(r.weighted, max) * 100).toFixed(2) + '%', '--c': colorOf(r) }));
        bars.appendChild(div('cx-role', div('cx-rl', key(colorOf(r)), b(r.label), span('cx-mute', r.model ? r.model.replace(/^claude-/, '') : '')), track,
          n(fmtTok(r.weighted), 'm', 'cx-rv'), span('cx-rp', pc(r.weighted, total)), span('cx-rn', plural(r.n, 'req.').replace('req.s', 'req.'))));
      }
      const g = this.groups();
      const others = [[g[1], 'its subagents'], [g[2], 'Bello’s supervision'], [g[3], 'the reviews']].filter(([x]) => x.v > 0).map(([x, name]) => nw(name + ' ', n(fmtTok(x.v), 'm'), ' (' + pc(x.v, total) + ')'));
      const sentence = el('p', { class: 'cx-lead' }, 'The coder spent ', n(fmtTok(g[0].v), 'm'), ' (' + pc(g[0].v, total) + ')', ...(others.length ? ['; ', ...listN(others)] : []), '. ',
        n(pct1(d.cacheHit), 'm'), ' of the input was read from the cache, at a tenth of the price' + (d.rebuilds ? '; ' + plural(d.rebuilds, 'full rebuild') + ' after a pause.' : '; no full rebuild after a pause.'));
      const leg = div('cx-glg');
      for (const x of g) leg.appendChild(span('', key(x.color), x.label));
      return [[nw('Coder ' + pc(g[0].v, total)), ' of ', nw(fmtTok(total), mark('m'))], div('', sentence, leg, bars), rows.map((r) => Math.round(r.weighted / 1000)).join(',')];
    }

    // ---- Advanced: the same voice, a question per tab ----
    renderAdvanced(force) {
      const d = this.data;
      if (!this.av || this.pageKey !== 'advanced' || !this.pageBody.contains(this.av.root)) {
        const nav = this.tablist('cx-adv', 'data-adv', [['mech', 'Savers'], ['rework', 'Rework math'], ['ledger', 'Request ledger'], ['method', 'Method and data']], 'cx-advpanel',
          (k) => { if (k !== this.adv) { this.adv = k; this.renderAdvanced(true); } });
        const panel = el('div', { class: 'cx-advbody', id: 'cx-advpanel', role: 'tabpanel' });
        const root = div('cx-advp', nav, panel);
        this.av = { root, nav, panel, sig: '', tab: '' };
        this.pageKey = 'advanced';
        this.pageBody.replaceChildren(root);
        force = true;
      }
      this.markTabs(this.av.nav, 'data-adv', this.adv);
      this.av.panel.setAttribute('aria-labelledby', 'cx-tab-' + this.adv);
      const sig = JSON.stringify([this.adv, d.spent.requests, fmtTok(d.spent.weighted), fmtTok(d.saved.weighted), d.early.rows.map((r) => r.id + r.outcome), d.se.waits.length, d.nnc.rows.length, (d.ledger || []).length, !!d.ledger, d.triage.calls, d.markers.length]);
      if (!force && this.av.sig === sig) return;
      const sameTab = this.av.tab === this.adv, old = this.av.panel.querySelector('.cx-scroll'), keep = sameTab && old ? old.scrollTop : 0;
      this.av.sig = sig; this.av.tab = this.adv;
      const [q, lead, ...body] = this.adv === 'mech' ? this.advMechC() : this.adv === 'rework' ? this.advReworkC() : this.adv === 'ledger' ? this.advLedgerC() : this.advMethodC();
      this.av.panel.replaceChildren(div('cx-advq', el('h3', null, q), el('p', { class: 'cx-lead' }, ...lead)), ...body);
      const fresh = this.av.panel.querySelector('.cx-scroll');
      if (fresh && keep) fresh.scrollTop = keep;
    }

    tbl(head, rows, empty) {
      const t = el('table', { class: 'cx-t' });
      t.appendChild(el('tr', null, ...head.map((c) => el('th', { class: typeof c === 'string' ? '' : 'num' }, typeof c === 'string' ? c : c[0]))));
      for (const row of rows) {
        t.appendChild(el('tr', null, ...row.map((cell, i) => {
          const td = el('td', { class: typeof head[i] === 'string' ? '' : 'num' });
          td.append(...(Array.isArray(cell) ? cell : [cell]).filter((x) => x != null));
          return td;
        })));
      }
      if (!rows.length) t.appendChild(el('tr', { class: 'empty' }, el('th', { colspan: head.length }, empty || 'Nothing yet.')));
      return t;
    }
    block(title, ev, ...kids) { return div('cx-blk', el('h4', null, title, ev ? mark(ev) : null), ...kids); }
    formula(text) { return el('pre', { class: 'cx-f' }, text); }

    advMechC() {
      const d = this.data, P = d.P, tr = d.triage, se = d.se, w = P.w;
      const lead = [];
      if (tr.on && tr.weighted > 0) lead.push('Cheap triage earned ', n(fmtTok(tr.weighted), 'd'), `: ${tr.noops} wakes closed without a full review × `, n(fmtTok(tr.avgFull), 'd'), ' per full review, less ', n(fmtTok(tr.cost), 'm'), ' for the triage calls. ');
      if (se.on && se.weighted > 0) lead.push('Smart Execution earned ', n(fmtTok(se.weighted), 'd'), ` by holding ${plural(se.longWaits, 'long wait')} without the ${plural(se.polls, 'poll')} a plain agent would have sent.`);
      if (!lead.length) lead.push(`Nothing yet. Smart Execution earns on waits over ${fmtDur(P.backgroundAfter)}, triage when the supervisor wakes; ` + (this.waiting().length ? 'neither has happened so far.' : 'see each below.'));
      // a saver with nothing yet gets one plain answer instead of a table of zeros
      const waits = this.block('Smart Execution: long waits held' + (se.on ? '' : ' (off)'), 'd',
        el('p', { class: 'cx-p' }, `A command over ${fmtDur(P.backgroundAfter)}, or a wait for subagents. A plain agent polls every ${fmtDur(P.pollInterval)}, and each poll re-sends the whole context.`),
        se.waits.length ? this.tbl(['When', 'Thread', 'Waited for', ['Wait'], ['Polls'], ['Tokens']], se.waits.map((x) => [mono(fmtT(x.t)), x.label, x.kind === 'subagents' ? 'subagents' : 'a command', fmtDur(x.dur), String(x.polls), fmtTok(x.weighted)]))
          : el('p', { class: 'cx-plain' }, se.on ? `No command over ${fmtDur(P.backgroundAfter)} and no wait for subagents yet, so nothing to count.` : 'Smart Execution is off for this run.'),
        se.waits.length ? this.formula(se.waits.map((x) => `${fmtT(x.t)}  ⌊${Math.round(x.dur)} s / ${P.pollInterval} s⌋ = ${x.polls} × (context × ${w.read} + ${P.pollMsg} × ${w.write} + ${P.pollOut} × ${w.out})\n       = ${fmtTok(x.weighted)}`).join('\n') + `\ntotal  ${fmtTok(se.weighted)}`) : null,
        se.batches ? el('p', { class: 'cx-note' }, `Parallel batches: ${se.batches}, wall time saved ${fmtDur(se.parallelSec)} (per batch, the sum of the durations minus the longest).`) : null);
      const triage = this.block('Cheap triage' + (tr.on ? '' : ' (off)'), 'd',
        el('p', { class: 'cx-p' }, 'Every supervisor wake goes to a small model first. A wake it closes saves one full review; every triage call is a cost.'),
        ...(tr.calls ? [this.tbl(['', ['']], [['Wakes screened', String(tr.calls)], ['Closed without a full review', String(tr.noops)], ['Escalated', String(tr.escalations)], ['Full reviews run', String(tr.fullReviews)],
          [tr.avgSource === 'measured' ? 'Average full review (measured)' : 'Average full review (from the skipped packets)', fmtTok(tr.avgFull)]]),
        this.formula(`${tr.noops} × ${fmtTok(tr.avgFull)} = ${fmtTok(tr.gross)}  gross\n${fmtTok(tr.gross)} − ${fmtTok(tr.cost)} triage = ${fmtTok(tr.weighted)}  net`.replace(/− 0 triage/, 'minus no triage cost'))]
          : [el('p', { class: 'cx-plain' }, tr.on ? 'No supervisor wake yet, so nothing to count: the first wake goes to the small model first.' : 'Cheap triage is off for this run.')]));
      const kinds = d.distiller.kinds || [];
      const distiller = d.distiller.on
        ? this.block('Log distiller (on)', 'd', this.tbl(['', ['']], [['Tokens cut', fmtTok(d.distiller.cut)], ['Saved', fmtTok(d.distiller.weighted)]]))
        : this.block('Log distiller (off): what it would cut', 'e', el('p', { class: 'cx-p' }, 'A cut is counted once at the cache-write price and then at the cache-read price for each later request that would re-send it.'),
          this.tbl(['Tool', ['Outputs'], ['Original'], ['Keeps'], ['Re-sends'], ['Would save']], kinds.map((k) => [k.kind, String(k.n), fmtTok(k.orig), fmtPct(k.keep), (k.resends / Math.max(1, k.n)).toFixed(1), fmtTok(k.weighted)]), 'No tool output it would shorten yet.'),
          el('p', { class: 'cx-note' }, 'Total ', n('≈' + fmtTok(d.distiller.weighted), 'e'), '. The kept shares are assumptions per kind of tool until a run with the distiller on measures them.'));
      const nnc = this.block('No Need For Context' + (d.nnc.on ? ' (on)' : ' (off): a replay'), d.nnc.on ? 'd' : 'e',
        el('p', { class: 'cx-p' }, d.nnc.on ? 'Each compression: the context before and after, and what it cost.' : `Each role’s recorded context replayed with the threshold ${fmtTok(P.nnc.threshold)} and a tail of ${fmtTok(P.nnc.retain)}; the summary call and the cache rebuild are subtracted.`),
        d.nnc.rows.length ? this.tbl(['Thread', d.nnc.on ? 'Fired at' : 'Would fire at', ['Before'], ['After'], ['Its cost']], d.nnc.rows.map((r) => [r.label, mono(fmtT(r.t)), fmtTok(r.before), fmtTok(r.after), fmtTok(r.cost)]))
          : el('p', { class: 'cx-plain' }, `It fires at ${fmtTok(P.nnc.threshold)} of context; the coder is at ${fmtTok(d.nnc.coderCtx)}, so nothing to count yet.`),
        d.nnc.weighted > 0 ? el('p', { class: 'cx-note' }, 'Net so far: ', n((d.nnc.on ? '' : '≈') + fmtTok(d.nnc.weighted), d.nnc.on ? 'd' : 'e'), '.') : null);
      return ['How did each saver earn its number?', lead, div('cx-g2', waits, triage), div('cx-g2', distiller, nnc)];
    }

    advReworkC() {
      const d = this.data, P = d.P, e = d.early, ready = d.markers.length ? fmtT(d.markers[0].t) : '';
      const where = (r) => r.kind === 'false' ? 'one repair cycle' : r.counterfactual === 'readiness' ? 'the completion review' + (ready ? ' (' + ready + ')' : '') : 'after handoff, by you';
      const lead = e.rows.length
        ? ['Rework avoided is ', n('≈' + fmtTok(e.mid), 'e'), ` (${fmtTok(e.low)} to ${fmtTok(e.high)}): what ${e.rows.length === 1 ? 'this finding' : 'these ' + e.rows.length + ' findings'} would have cost on top of the fix had ${e.rows.length === 1 ? 'it' : 'they'} surfaced later. The fix itself is paid in both worlds, so it is not counted.`]
        : ['Nothing to count yet: no finding so far. When the checks catch something, its row and its arithmetic appear here.'];
      const tbl = this.tbl(['Finding', 'Otherwise found', ['k'], ['ΔS'], ['Reload'], ['Dependent W'], ['Cold rebuild'], ['Low / mid / high']],
        e.rows.map((r) => {
          const hand = r.counterfactual === 'handoff' || !!r.rebuild, na = () => span('cx-mute', '–');
          return [[b(r.id), ' ' + r.title], where(r), hand ? na() : String(r.k), hand ? na() : fmtTok(r.dS), hand ? na() : fmtTok(r.reload), hand ? na() : fmtTok(r.depW) + (r.depN ? ' (' + plural(r.depN, 'turn') + ')' : ''), r.rebuild ? fmtTok(r.rebuild) : na(),
            [fmtTok(r.low) + ' / ', b(fmtTok(r.mid)), ' / ' + fmtTok(r.high)]];
        }), 'The checks have found nothing so far.');
      const handNote = e.rows.some((r) => r.counterfactual === 'handoff' || r.rebuild) ? el('p', { class: 'cx-note' }, '– : not used by that row’s rule. A finding caught at the end is counted by the handoff rule (a cold rebuild plus up to one more review), which needs no k, ΔS, reload or W.') : null;
      const worked = e.rows.map((r) => r.counterfactual === 'handoff' || r.rebuild
        ? `${r.id}  cold rebuild ${fmtTok(r.rebuild)} + 0 / 0.5 / 1 × one more review (${fmtTok(Math.max(0, r.high - r.rebuild))})\n    =  ${fmtTok(r.low)} / ${fmtTok(r.mid)} / ${fmtTok(r.high)}`
        : `${r.id}  ${r.k} × ${fmtTok(r.dS)} × ${P.w.read} + ${P.rework.low} / ${P.rework.mid} / ${P.rework.high} × ${fmtTok(r.depW)}\n    =  ${fmtTok(r.low)} / ${fmtTok(r.mid)} / ${fmtTok(r.high)}`).join('\n');
      return [e.rows.length ? 'Why is rework avoided ≈' + fmtTok(e.mid) + '?' : 'How is rework avoided counted?', lead,
        this.block('Finding by finding', 'e', tbl, handNote, worked ? this.formula(worked) : null),
        this.block('The rule', null, this.formula(`caught mid-run:    avoided = k · ΔS · ${P.w.read} + ρ · W        ρ = ${P.rework.low} / ${P.rework.mid} / ${P.rework.high}\ncaught at the end: avoided = cold rebuild (task + files at the cache-write price) + 0…1 × one more review\nfalse alarm:       avoided = 0.5 / 1 / 1.5 × the average measured fix (${fmtTok(e.meanFix)})`),
          el('p', { class: 'cx-note' }, 'ΔS is the context that piles up between the catch and the moment the defect would otherwise surface; W is the spend of later requests that touched the files the fix changed; ρ is the share of that work redone, the one free parameter, so the range is shown everywhere.'))];
    }

    advLedgerC() {
      const d = this.data, rows = d.ledger || [];
      const usd = rows.some((r) => r.usd != null);
      const head = ['Time', 'Role', 'Model', ['Input'], ['Cache read'], ['Cache write'], ['Output'], ['Weighted']].concat(usd ? [['≈ $']] : [], ['Tag']);
      const perTurn = rows.some((r) => r.out == null || r.outOf === 'turn');
      const out = (r) => r.out == null ? span('cx-mute', '—') : r.outOf === 'turn' ? [span('cx-mute', 'turn '), fmtTok(r.out)] : fmtTok(r.out);
      const lead = [plural(d.spent.requests, 'model request') + ', ', n(fmtTok(d.spent.weighted), 'm'), ` price-weighted (${fmtTok(d.spent.raw)} raw tokens). The newest first; every other number is built from these rows.`];
      return ['Every request', lead, div('cx-blk cx-ledger', div('cx-scroll', this.tbl(head, rows.map((r) => [mono(fmtT(r.t)), r.role, span('cx-mute', r.model || ''), fmtTok(r.input), fmtTok(r.read), fmtTok(r.write), out(r), b(fmtTok(r.weighted))]
        .concat(usd ? [r.usd != null ? r.usd.toFixed(3) : ''] : [], [r.tag ? span('cx-tag', r.tag) : ''])), d.ledger ? 'No request yet.' : 'Loading the ledger…')),
        perTurn ? el('p', { class: 'cx-note' }, 'Claude Code reports output once per turn, not per request: ', b('turn'), ' marks a turn’s whole output, shown at its last request; the other requests of that turn show a dash. The weighted column counts that output once, in the marked row.') : null)];
    }

    advMethodC() {
      const d = this.data, P = d.P, w = P.w, s = d.saved, tr = d.triage;
      const term = (name, ev, ...text) => [el('dt', null, name, ev ? mark(ev) : null), el('dd', null, ...text)];
      const src = [
        ['Spent by role and model', 'measured', 'A context record per request (fresh input, cache read, cache write) and the turn’s usage (output).'],
        ['Cheap triage', 'derived', 'Review records of the triage and of the full runtime reviews; the triage threads’ own usage.'],
        ['Smart Execution', 'derived', 'Batch records, command durations, waits for subagents.'],
        ['Log distiller', 'measured when on', 'Distill records; off: the sizes of the tool outputs, with assumed kept shares.'],
        ['No Need For Context', 'measured when on', 'Compaction records; off: a replay of the recorded context.'],
        ['Findings', 'measured counts', 'Runtime reviews, completion reviews, the findings checker’s kept and rejected claims. Severity is not recorded.'],
        ['Risky commands blocked', 'measured', 'Approval records that were denied.'],
      ];
      const lead = ['All headline numbers are price-weighted tokens: fresh input ×' + w.fresh + ', cache write ×' + w.write + ', cache read ×' + w.read + ', output ×' + w.out + '. A raw count would be dominated by cheap cache reads.'];
      return ['How is each number counted?', lead, div('cx-g2',
        this.block('The formulas, with this run’s numbers', null, el('dl', { class: 'cx-dl' },
          ...term('Saved %', 'd', this.formula(`saved / (spent + saved) = ${fmtTok(s.weighted)} / (${fmtTok(d.spent.weighted)} + ${fmtTok(s.weighted)}) = ${pct1(s.pct)}`), 'The checks are not subtracted: they buy quality, and their cost stands next to what they caught.'),
          ...term('Smart Execution', 'd', this.formula(`Σ long waits ⌊wait / ${P.pollInterval} s⌋ × (context × ${w.read} + ${P.pollMsg} × ${w.write} + ${P.pollOut} × ${w.out}) = ${fmtTok(d.se.weighted)}`), `Assumption: a plain agent backgrounds commands over ${P.backgroundAfter} s and polls every ${P.pollInterval} s.`),
          ...term('Cheap triage', 'd', this.formula(`closed wakes × average full review − triage calls\n= ${tr.noops} × ${fmtTok(tr.avgFull)} − ${fmtTok(tr.cost)} = ${fmtTok(tr.weighted)}`.replace(/− 0 =/, 'minus no triage cost =').replace(/− 0 triage/, 'minus no triage cost'))),
          ...term('Log distiller' + (d.distiller.on ? ' (on)' : ' (off)'), d.distiller.on ? 'd' : 'e', this.formula(`Σ outputs (original − kept) × (${w.write} + ${w.read} × (later requests − 1)) ≈ ${fmtTok(d.distiller.weighted)}`)),
          ...term('No Need For Context' + (d.nnc.on ? ' (on)' : ' (off)'), d.nnc.on ? 'd' : 'e', (d.nnc.on ? 'Each compression: the context before minus after, re-sent by later requests, minus the summary call and the cache rebuild: ' : 'A replay of each role’s recorded context with the threshold, minus the summary call and the cache rebuild: ≈') + fmtTok(d.nnc.weighted) + '.'),
          ...term('Keep cache warm (a proposal)', 'e', this.formula(`rebuilt context × (${w.write} − ${w.read}) − pings × context × ${w.read}`)),
          ...term('Rework avoided', 'e', 'See Rework math; always shown with its range.'),
          ...term('Suggested only when it matters', null, `A switched-off saver appears on the badge and the card only above ${fmtPct(P.show)} of the run.`))),
        this.block('Where the data comes from', null, this.tbl(['Number', 'Kind', 'Source'], src.map((r) => [b(r[0]), r[1], span('cx-mute', r[2])])),
          el('h4', { class: 'cx-h4b' }, 'Left out on purpose'),
          el('p', { class: 'cx-note' }, 'Raw token totals as a headline (cache reads inflate them). Counts of tool calls and lines (no cost or quality meaning). “Hours of your time saved” (no evidence in the run). A quality change on one run (it needs an A/B run).')))];
    }
  }
  DESIGNS.c = StatsC;
}
// ==== concept C: end ====
