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
// ==== concept A: end ====


// ==== concept B: begin ====
// ==== concept B: end ====


// ==== concept C: begin ====
// ==== concept C: end ====
