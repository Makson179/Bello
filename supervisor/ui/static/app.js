// Bello run graph: page bootstrap. Talks only to its own server.
//
// Layout: a narrow rail on the left (Bello, the graph, "?" and the gear), a one-line header
// (the task, the stages, what happens now, the status, the clock, tokens saved), the graph in
// the middle (graph.js), the terminal under it and a details panel on the right that opens only
// when something is selected.

import { COLORS, clock, doingText, el, hexA, humanDur, isBusy, isPausedReplay, isStopped, kTok, num, savingsRecorded } from './fmt.js';
import { GraphView } from './graph.js';
import { icon } from './icons.js';
import { compress, layout } from './layout.js';
import { MapModel } from './model.js';
import { Panel } from './panel.js';
import { C, EDGE, laneColor } from './scene.js';
import { Settings, renderSettings } from './settings.js';
import { TerminalView } from './term.js';

const $ = (id) => document.getElementById(id);
const model = new MapModel();
const settings = new Settings();
const TERMINAL = new Set(['complete', 'escalated', 'stuck', 'provider_failure', 'exited']);
const STAGES = ['Coding', 'Review', 'Adversary', 'Follow-up', 'Done'];
const state = { connected: false, sel: null, pop: null, legend: false, settings: false };
let graph, term, panel, source = null, refreshSettings = null;

async function api(path, options) {
  const response = await fetch(path, Object.assign({ credentials: 'same-origin', cache: 'no-store' }, options || {}));
  if (response.status === 401) throw new Error('unauthorized');
  if (!response.ok) throw new Error('HTTP ' + response.status);
  return response.json();
}

async function openSession() {
  const match = /(?:^|[#&])t=([A-Za-z0-9_-]+)/.exec(location.hash || '');
  if (!match) return;
  await api('/api/session', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Bello-CSRF': '1' },
    body: JSON.stringify({ token: match[1] }),
  });
  history.replaceState(null, '', location.pathname);
}

function connectStream() {
  if (source) source.close();
  const since = encodeURIComponent(model.epoch + ':' + model.cursor);
  source = new EventSource('/api/stream?since=' + since);
  source.addEventListener('map', (event) => {
    let ops;
    try { ops = JSON.parse(event.data); } catch (err) { return; }
    const id = event.lastEventId || '';
    const cut = id.lastIndexOf(':');
    model.apply(ops);
    if (cut > 0) { model.epoch = id.slice(0, cut); model.cursor = parseInt(id.slice(cut + 1), 10); }
  });
  source.onerror = () => { /* EventSource reconnects with Last-Event-ID by itself */ };
}

// ---- run state -----------------------------------------------------------------------------
function nowSeconds() {
  const run = model.run;
  if (run.replay && run.replay.t) return run.replay.t;
  if (run.ended) return run.ended;
  if ((!run.live || run.alive === false) && run.lastTs) return run.lastTs;
  // Never before the run's last record (the browser's clock and Bello's can differ a little).
  return Math.max(Date.now() / 1000, run.lastTs || 0);
}

// New steps can still come: a live run with its controller, or a replay before its end.
function runCanMove() {
  const run = model.run;
  return state.connected && !run.ended && !TERMINAL.has(run.status) && run.alive !== false && !(run.replay && run.replay.finished)
    && !isPausedReplay(run);
}

function statusView() {
  const run = model.run;
  const gray = '#9AA3B2';
  if (!state.connected) return { text: state.failed ? 'Not connected' : 'Connecting', color: gray };
  if (TERMINAL.has(run.status)) {
    const words = { complete: ['Finished', '#7BE3AA'], escalated: ['Escalated', '#FFB547'], stuck: ['Stuck', '#FF8E9C'],
      provider_failure: ['Provider failure', '#FF8E9C'], exited: ['Exited', gray] }[run.status];
    const took = run.started != null && run.ended != null ? humanDur(run.ended - run.started) : '';
    return { text: words[0], color: words[1], title: took ? 'The run took ' + took : '' };
  }
  if (run.started == null) return { text: 'Waiting', color: gray, title: 'Waiting for the run to start' };
  if (run.alive === false) {
    return { text: 'Stopped', color: gray,
      title: 'The controller of this run is not running, so nothing moves: this is the last recorded state. Resume the run with bello to continue it.' };
  }
  if (run.replay && run.replay.finished) return { text: 'Recording ends', color: gray, title: 'The recording ends here, before the run finished.' };
  if (isPausedReplay(run)) return { text: 'Paused', color: gray, title: 'The replay is paused: press Play to go on.' };
  if (run.status === 'paused') return { text: 'Paused', color: '#FFB547' };
  if (run.status === 'restarting') return { text: 'Restarting', color: '#FFB547', live: true };
  return { text: 'Running', color: '#FFD08A', live: true };
}

// What the coder is doing, from its latest step and its state, in a few words.
function coderPhrase(agent, subsWorking) {
  const lastId = model.lastNodeOf(agent.id);
  const last = lastId ? model.byId.get(lastId) : null;
  const name = agent.name;
  if (last && last.st === 'run') {
    if (last.k === 'exec') return name + ' runs ' + (last.key ? 'tests' : (last.t || '').replace(/^(Re)?run /i, ''));
    if (last.k === 'nnfc') return name + ' compresses its context';
    if (last.k === 'batch') return name + ' runs ' + (last.bm || []).length + ' commands at once';
    const m = /^(\w+)\s+(.*)$/.exec(last.t || '');
    const verb = m && { Write: 'writes', Read: 'reads', Search: 'searches', List: 'lists', Fetch: 'fetches', Use: 'uses', Update: 'updates' }[m[1]];
    if (verb) return name + ' ' + verb + ' ' + m[2];
  }
  const doing = agent.doing || '';
  if (/^Waiting: the adversary/.test(doing)) return name + ' waits for the adversary';
  if (/^Waiting for (completion review|the runtime check)/.test(doing)) return name + ' waits for ' + doing.slice(12);
  if (subsWorking) return name + ' waits for ' + (subsWorking === 1 ? '1 subagent' : subsWorking + ' subagents');
  if (last && last.k === 'nnfc') return name + ' compressed its context';
  if (agent.state === 'idle') return name + ' is between turns';
  if (!last || last.k === 'task' || doing === 'Starting') return name + ' is starting';
  return name + ' is working';
}

function busyAgents() {
  return [...model.agents.values()].filter((a) => !a.hidden && isBusy(model.run, a)).sort((a, b) => (a.order || 0) - (b.order || 0));
}

function nowSentence() {
  const run = model.run;
  if (TERMINAL.has(run.status)) { const end = model.endRow(); return end ? model.title(end) : 'Finished'; }
  if (!runCanMove() || run.started == null) return '';
  const busy = busyAgents();
  const subs = busy.filter((a) => a.role === 'subagent').length;
  const words = { completion: 'Completion review checks the work', adversary: 'The adversary tries to break the code',
    checker: 'The checker reads the adversary\'s report', runtime: 'The runtime checks the coder', triage: 'Triage checks a trigger' };
  for (const role of ['checker', 'adversary', 'completion', 'runtime']) if (busy.some((a) => a.role === role)) return words[role];
  for (const agent of busy) if (agent.role === 'coder' || agent.role === 'revision') return coderPhrase(agent, subs);
  if (subs) return subs === 1 ? '1 subagent works' : subs + ' subagents work in parallel';
  return 'Waiting for the next step';
}

// ---- header --------------------------------------------------------------------------------------
function projectLine() {
  const run = model.run;
  const coder = model.agents.get('coder');
  const parts = [run.project || '', coder && coder.engine ? coder.engine : '', run.version ? 'Bello ' + run.version : '',
    run.replay ? 'replay' : (run.live === false || TERMINAL.has(run.status) ? 'recorded run' : 'live')];
  return parts.filter(Boolean).join(' · ');
}

function renderStepper() {
  const run = model.run;
  const roles = run.roles || {};
  const visits = run.visits || [];
  const stages = STAGES.filter((s) => (s !== 'Review' || roles.completion !== false || visits.some((v) => v[0] === s))
    && ((s !== 'Adversary' && s !== 'Follow-up') || roles.adversary !== false || visits.some((v) => v[0] === s)));
  const now = nowSeconds();
  const ended = TERMINAL.has(run.status);
  let current = '', reached = -1;
  for (const v of visits) {
    if (v[1] <= now + 1e-6) { reached = Math.max(reached, stages.indexOf(v[0])); if (v[2] == null || now < v[2]) current = v[0]; }
  }
  if (!visits.length && run.started != null) { current = 'Coding'; reached = 0; }
  const returns = visits.filter((v) => v[0] === 'Review' && v[3] === 'returned' && v[2] != null && v[2] <= now).length;
  const key = stages.join(',') + '|' + current + '|' + reached + '|' + returns + '|' + ended;
  const box = $('stepper');
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  box.replaceChildren(...stages.map((stage, i) => {
    const isCur = stage === current && !ended && stage !== 'Done';
    const done = !isCur && (i <= reached || (ended && stage === 'Done'));
    const item = el('li', { class: 'step' + (isCur ? ' cur' : '') + (done ? ' done' : ''), 'aria-current': isCur ? 'step' : null });
    if (i > 0) item.appendChild(el('span', { class: 'stepLine' + (i <= reached ? ' on' : ''), 'aria-hidden': 'true' }));
    const dot = el('span', { class: 'stepDot', 'aria-hidden': 'true' });
    if (done) dot.appendChild(icon('ok', 10));
    if (isCur) dot.append(el('span', { class: 'stepCore' }), el('span', { class: 'stepPulse' }));
    item.append(dot, el('span', { class: 'stepLabel', text: stage }));
    if (stage === 'Review' && returns) item.appendChild(el('span', { class: 'stepNote', text: 'returned ' + returns + '×' }));
    return item;
  }));
}

function renderHeader() {
  const run = model.run;
  const short = model.taskTitle();
  const title = short || (run.started ? 'Task' : (state.connected ? 'Waiting for the run to start…' : $('taskTitle').textContent));
  if ($('taskTitle').textContent !== title) $('taskTitle').textContent = title;
  $('taskTitle').disabled = !model.rootId();
  const tip = 'The task and this run\'s settings' + (run.task && short !== run.task ? ': ' + run.task : '');
  if ($('taskTitle').title !== tip) $('taskTitle').title = tip;
  const line = projectLine();
  if ($('projectLine').textContent !== line) $('projectLine').textContent = line;
  document.title = (short ? short + ' · ' : '') + 'Bello run graph';
  renderStepper();
  const sentence = nowSentence();
  if ($('nowText').textContent !== sentence) { $('nowText').textContent = sentence; $('nowText').title = sentence; }
  const view = statusView();
  $('statusText').textContent = view.text;
  const status = $('status');
  status.style.color = view.color;
  status.style.background = hexA(view.color, 0.12);
  status.title = view.title || '';
  $('statusDot').style.background = view.color;
  $('statusDot').classList.toggle('blink', !!view.live && !isStopped(run) && !isPausedReplay(run));
  if ($('statusLive').textContent !== view.text) $('statusLive').textContent = view.text;
  const started = run.started;
  const clockText = started != null ? clock((TERMINAL.has(run.status) && run.ended ? run.ended : nowSeconds()) - started) : '';
  if ($('runClock').textContent !== clockText) $('runClock').textContent = clockText;
  const savings = model.savings || {};
  const recorded = savingsRecorded(run, savings);
  const total = savings.total || 0;
  $('savedValue').textContent = !recorded ? '–' : (total > 0 ? '≈ ' + kTok(total) : 'none');
  $('savedValue').classList.toggle('some', recorded && total > 0);
  const parts = (savings.parts || []).map((part) => part.label + ': ' + (part.off ? 'off' : (part.tokens ? kTok(part.tokens) : 'none'))).join(' · ');
  $('savedBtn').title = (total ? num(total) + ' tokens saved' : 'No tokens saved yet') + (parts ? '. ' + parts : '') + '. Show the breakdown';
}

// ---- popovers: settings, the legend ---------------------------------------------------------
function placeRail(pop, anchor) {
  const rect = anchor.getBoundingClientRect();
  pop.style.left = ''; pop.style.top = ''; pop.style.right = ''; pop.style.bottom = '';
  if (window.innerWidth <= 640) {
    pop.style.left = '8px'; pop.style.right = '8px'; pop.style.bottom = (window.innerHeight - rect.top + 8) + 'px';
    return;
  }
  pop.style.left = (rect.right + 8) + 'px';
  pop.style.bottom = Math.max(8, window.innerHeight - rect.bottom) + 'px';
}

function closePop(restore = true) {
  if (!state.pop) return false;
  const { anchor } = state.pop;
  state.pop = null;
  $('pop').hidden = true;
  anchor.setAttribute('aria-expanded', 'false');
  if (restore && anchor.isConnected) anchor.focus({ preventScroll: true });
  return true;
}

function legendRow(sample, text) { return el('div', { class: 'legendRow' }, el('span', { class: 'legendIcon' }, sample), el('span', { text })); }

function sampleLine(cls, color) {
  const s = el('span', { class: 'lgLine ' + cls });
  s.style.setProperty('--c', color);
  return s;
}

function sampleEdge(color, dash, down = true) {
  const NS = 'http://www.w3.org/2000/svg';
  const svgEl = document.createElementNS(NS, 'svg');
  svgEl.setAttribute('width', '56'); svgEl.setAttribute('height', '18'); svgEl.setAttribute('viewBox', '0 0 56 18');
  const path = document.createElementNS(NS, 'path');
  path.setAttribute('d', down ? 'M2 3C20 3 34 15 54 15' : 'M2 15C20 15 34 3 54 3');
  path.setAttribute('fill', 'none'); path.setAttribute('stroke', color); path.setAttribute('stroke-width', '1.8');
  if (dash) path.setAttribute('stroke-dasharray', dash);
  svgEl.appendChild(path);
  return svgEl;
}

function buildLegend() {
  const s = (cls) => el('span', { class: 'lg ' + cls });
  return el('div', { class: 'legendCard' },
    el('div', { class: 'legendHead' }, el('h2', { class: 'legendTitle', text: 'How to read the graph' }),
      el('button', { type: 'button', class: 'closeBtn small', 'aria-label': 'Close', onclick: () => toggleLegend(false) }, icon('close', 14))),
    el('p', { class: 'legendText', text: 'Each row is one agent. Time runs to the right; the white line is now. Long quiet stretches are drawn shorter.' }),
    el('div', { class: 'legendGrid' },
      legendRow(sampleLine('work', C.coder), 'Working'),
      legendRow(sampleLine('wait', C.coder), 'Waiting for someone else: its subagents, its commands, a review'),
      legendRow(sampleLine('sleep', C.completion), 'Sleeping until its turn, or watching'),
      legendRow(s('band'), 'Band around the line: how full the agent\'s context is'),
      legendRow(s('key'), 'Key step. Click it to read what happened'),
      legendRow(s('small'), 'Small action: a read, a file change, a message'),
      legendRow(s('verdict'), 'Verdict of the review, the adversary or the findings checker; dashed: a review that did not happen'),
      legendRow(s('wake'), 'A check wakes up'),
      legendRow(sampleEdge(EDGE.spawn.c), 'Subagent starts and results'),
      legendRow(sampleEdge(EDGE.ready.c, null, false), 'Ready signal and accepts; red when the work is returned'),
      legendRow(sampleEdge(EDGE.deliver.c), 'What the findings checker passes on to the coder'),
      legendRow(sampleEdge(EDGE.intervene.c, '6 5'), 'The runtime steps in; amber from triage when it wakes the runtime'),
      legendRow(s('nnfc'), 'Context compression (NNFC): the step glows, an arc spins in its corner and the seconds it has run count next to it'),
      legendRow(s('taper'), 'Log distiller: the band narrows from the raw log to what the coder reads'),
      legendRow(s('strands'), 'Smart Execution: commands branch off and run side by side; a dotted start waited for a slot'),
      legendRow(s('ticks'), 'Cheap triage: one tick per check, amber when it wakes the runtime; faint ticks: Bello\'s wake checks'),
      legendRow(s('ghost'), 'Coming next'),
      legendRow(s('end'), 'The end of the run: how and why it ended')),
    el('p', { class: 'legendText', text: 'Every action of every agent is in the terminal below. Hover a step to light up what it is connected to; drag or scroll to move in time.' }));
}

function toggleLegend(open = !state.legend, { focus = false } = {}) {
  const legend = $('legend');
  if (open === state.legend) return false;
  state.legend = open;
  $('railHelp').setAttribute('aria-expanded', open ? 'true' : 'false');
  $('railHelp').classList.toggle('on', open);
  if (open) {
    toggleSettings(false);
    state.legendFrom = document.activeElement;
    legend.replaceChildren(buildLegend());
    legend.hidden = false;
    placeRail(legend, $('railHelp'));
    if (focus) legend.querySelector('.closeBtn').focus({ preventScroll: true });
  } else {
    const back = legend.contains(document.activeElement) ? (state.legendFrom && state.legendFrom.isConnected ? state.legendFrom : $('railHelp')) : null;
    legend.hidden = true;
    if (back) back.focus({ preventScroll: true });
  }
  return true;
}

function toggleSettings(open = !state.settings) {
  const pop = $('settingsPop');
  if (open === state.settings) return false;
  state.settings = open;
  $('railSettings').setAttribute('aria-expanded', open ? 'true' : 'false');
  $('railSettings').classList.toggle('on', open);
  if (open) {
    toggleLegend(false);
    if (!refreshSettings) refreshSettings = renderSettings(pop, settings, { onClose: () => toggleSettings(false), describer: describerLine });
    else refreshSettings();
    pop.hidden = false;
    placeRail(pop, $('railSettings'));
    const title = pop.querySelector('.setTitle');
    if (title) title.focus({ preventScroll: true });
  } else {
    const inside = pop.contains(document.activeElement);
    pop.hidden = true;
    if (inside) $('railSettings').focus({ preventScroll: true });
  }
  return true;
}

// The Settings line about this run's descriptions.
function describerLine() {
  const narr = model.narr;
  const info = narr.info || {};
  const by = model.describedBy({ b: info.by != null && narr.by[info.by] ? info.by : narr.by.length - 1 });
  const steps = [...narr.rows.keys()].filter((id) => (model.byId.get(id) || {}).key).length, names = narr.agents.size;
  const counts = [steps ? steps + (steps === 1 ? ' step' : ' steps') : '', names ? names + (names === 1 ? ' subagent name' : ' subagent names') : '']
    .filter(Boolean).join(' and ');
  if (info.state === 'failed' && !steps && !names && !narr.task) {
    return 'The describer stopped without descriptions: ' + (info.reason || 'an error') + '. The graph shows Bello\'s own titles.';
  }
  if (steps || names || narr.task) {
    let text = 'This run has descriptions from ' + (by || 'a model') + (counts ? ' (' + counts + ')' : '') + '.';
    if (info.state === 'on' && runCanMove()) text = 'The describer is writing descriptions with ' + (by || 'a model') + (counts ? ': ' + counts + ' so far' : '') + '.';
    if (info.state === 'failed') text += ' It stopped early: ' + (info.reason || 'an error') + '.';
    return text;
  }
  if (info.state === 'on') return 'The describer is on for this run (' + (by || 'a model') + '); its first descriptions come after the first key steps.';
  return 'This run has no descriptions. To add them to a finished run: bello describe <project folder>. '
    + 'A run started with --ui describes itself as it goes.';
}

function graphSettings() {
  const s = settings.values;
  return { labels: s.labels, small: s.small, ticks: s.ticks, ghosts: s.ghosts };
}

function applySettings() {
  const s = settings.values;
  const narrated = model.setShowNarr(s.narration);
  const timed = model.timeMode !== s.time;
  model.timeMode = s.time;
  if (!s.terminal && term.query) { $('termSearch').value = ''; term.setQuery(''); }
  $('term').hidden = !s.terminal;
  document.body.dataset.time = s.time;
  term.invalidate();
  graph.schedule(true);
  if (state.sel && (narrated || timed)) panel.render(true);
  if (term.query) term.setQuery(term.query);
  if (narrated) renderHeader();
  if (refreshSettings) refreshSettings();
}

// ---- replay ----------------------------------------------------------------------------------------
async function replayControl(action, value) {
  try { await api('/api/replay', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Bello-CSRF': '1' }, body: JSON.stringify({ action, value }) }); }
  catch (err) { /* the next update shows the real state */ }
}

function renderReplay() {
  const replay = model.run.replay;
  const bar = $('replayBar');
  bar.hidden = !replay;
  if (!replay) return;
  const key = JSON.stringify([replay.playing, replay.speed, replay.finished]);
  if (bar.dataset.key !== key) {
    bar.dataset.key = key;
    const had = bar.contains(document.activeElement) ? document.activeElement.dataset.action : '';
    const playing = replay.playing && !replay.finished;
    const restart = el('button', { type: 'button', class: 'gBtn icon', 'data-action': 'restart', 'aria-label': 'Replay from the start', title: 'Replay from the start',
      onclick: () => replayControl('restart') }, icon('restart', 14));
    const play = el('button', { type: 'button', class: 'gBtn icon play', id: 'replayPlay', 'data-action': 'play', 'aria-label': playing ? 'Pause the replay' : 'Play the replay',
      onclick: () => replayControl(playing ? 'pause' : 'play') }, icon(playing ? 'pause' : 'play', 13));
    const speeds = el('span', { class: 'rseg', role: 'group', 'aria-label': 'Replay speed' }, ...[1, 10, 30, 100].map((s) => el('button', {
      type: 'button', class: 'gBtn speed', 'data-action': 'speed' + s, 'aria-pressed': Math.abs(replay.speed - s) < 0.01 ? 'true' : 'false',
      onclick: () => replayControl('speed', s), title: s + ' times the recorded pace',
    }, s + '×')));
    bar.replaceChildren(restart, play, speeds, el('span', { class: 'rpos', id: 'replayPos' }), el('span', { class: 'rsep', 'aria-hidden': 'true' }));
    const again = had ? bar.querySelector('[data-action="' + had + '"]') : null;
    if (again) again.focus({ preventScroll: true });
  }
  const pos = $('replayPos');
  if (pos && replay.start) pos.textContent = clock((replay.t || replay.start) - replay.start) + ' / ' + clock(replay.end - replay.start);
}

// ---- selection -------------------------------------------------------------------------------------
const phone = () => window.matchMedia('(max-width: 640px)').matches;
const behindPanel = () => [$('rail'), $('top'), document.querySelector('#work > .mapCol')];

function syncSelection() {
  const sel = state.sel;
  const id = sel && sel.kind === 'node' ? sel.id : '';
  graph.select(id);
  term.selected = id;
  term.owned = id ? graph.nodeForRow(id) || '' : '';
  term.schedule();
}

function openPanel() {
  const panelEl = $('panel');
  if (panelEl.hidden) {
    panelEl.hidden = false;
    $('app').classList.add('panelOpen');
    graph.schedule(false);
  }
  if (phone()) {
    for (const node of behindPanel()) node.inert = true;
    // The panel's content comes from the server: take the focus once its close button is there.
    let tries = 0;
    const take = () => {
      if ($('panel').hidden || $('panel').contains(document.activeElement)) return;
      const close = $('panel').querySelector('.closeBtn');
      if (close) close.focus({ preventScroll: true });
      else if (tries++ < 60) requestAnimationFrame(take);
    };
    requestAnimationFrame(take);
  }
}

function select(kind, id, opts = {}) {
  const sel = state.sel;
  if (sel && sel.kind === kind && sel.id === id && !opts.keep) { closePanel(); return; }
  const opener = sel ? sel.opener : document.activeElement;
  state.sel = { kind, id, from: opts.from || 'graph', opener: opener && opener !== document.body ? opener : null };
  openPanel();
  panel.show(kind, id);
  syncSelection();
  if (kind !== 'node') return;
  if (opts.from && opts.from !== 'graph') {
    // A terminal line or a link: bring its node into view.
    const node = graph.nodeForRow(id);
    if (node) requestAnimationFrame(() => graph.reveal(node));
  }
  if (opts.from !== 'term') term.reveal(id);
}

function closePanel({ restore = true } = {}) {
  const sel = state.sel;
  if (!sel) return false;
  state.sel = null;
  $('panel').hidden = true;
  $('app').classList.remove('panelOpen');
  for (const node of behindPanel()) node.inert = false;
  panel.mode = '';
  syncSelection();
  graph.schedule(false);
  if (!restore) return true;
  let where = sel.opener && sel.opener.isConnected && !sel.opener.closest('#panel') ? sel.opener : null;
  if (!where && sel.kind === 'node') {
    where = sel.from === 'term' ? $('termInner').querySelector('.tl[data-id="' + CSS.escape(sel.id) + '"]')
      : document.querySelector('#gLayer .gNode[data-nid="' + CSS.escape(graph.nodeForRow(sel.id) || '') + '"]');
  }
  if (where) where.focus({ preventScroll: true });
  return true;
}

function jumpTo(id) { select('node', id, { from: 'panel', keep: true }); }

// ---- the terminal's notes ----------------------------------------------------------------------
function notes() {
  const run = model.run;
  const start = [], end = [];
  if (run.activity === false) start.push('Older Bello: partial data. Agent messages, reasoning and most tool details were not recorded, so steps without content are counted on the next one.');
  if (run.alive === false && !run.ended) end.push('Stopped: the controller of this run is not running. This is the last recorded state.');
  else if (run.replay && run.replay.finished && !run.ended) end.push('The recording ends here, before the run finished.');
  return { start, end };
}

// ---- keyboard ------------------------------------------------------------------------------------
function closeTopmost() {
  if (closePop()) return true;
  if (toggleSettings(false)) return true;
  if (toggleLegend(false)) return true;
  if (closePanel()) return true;
  return false;
}

function wireKeys() {
  document.addEventListener('keydown', (event) => {
    const target = event.target;
    const typing = target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable);
    if (event.key === 'Escape') {
      if (closeTopmost()) event.preventDefault();
      return;
    }
    if (typing || event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === '?') { event.preventDefault(); toggleLegend(!state.legend, { focus: true }); return; }
    if (event.key === '/' && !$('term').hidden) {
      event.preventDefault();
      $('termSearch').focus();
      return;
    }
    if (target === document.body || target === document.documentElement) graph.onKey(event);
  });
  document.addEventListener('pointerdown', (event) => {
    const t = event.target;
    if (state.pop && !$('pop').contains(t) && !state.pop.anchor.contains(t)) closePop(false);
    if (state.legend && !$('legend').contains(t) && !$('railHelp').contains(t)) toggleLegend(false);
    if (state.settings && !$('settingsPop').contains(t) && !$('railSettings').contains(t)) toggleSettings(false);
  }, true);
  window.addEventListener('resize', () => {
    if (state.legend) placeRail($('legend'), $('railHelp'));
    if (state.settings) placeRail($('settingsPop'), $('railSettings'));
  });
}

// ---- boot --------------------------------------------------------------------------------------------
function showFatal(message) {
  state.failed = true;
  $('taskTitle').textContent = message;
  renderHeader();
  $('gEmpty').hidden = false;
  $('gEmpty').textContent = message;
}

function onModel(change) {
  if (change && change.reset) {
    // A new run or a replay restart: ids start again from n1, so nothing selected or cached still holds.
    closePanel({ restore: false });
    panel.cache.clear();
    term.invalidate();
    graph.setFollow(true);
    state.viewChosen = false;
  }
  if (!state.viewChosen && state.connected && model.run.started != null && model.rows.length) {
    // The first real data (the server may still be reading when the page opens): choose the first view now.
    state.viewChosen = true;
    initialView();
  }
  const sel = state.sel;
  if ((sel && sel.kind === 'node' && !model.hasNode(sel.id)) || (sel && sel.kind === 'agent' && !model.agents.has(sel.id))) closePanel({ restore: false });
  renderHeader();
  renderReplay();
  graph.schedule(!change || change.structural || change.narr || change.reset);
  syncSelection();
  term.schedule();
  panel.render(false);
  if (change && change.narr && refreshSettings && state.settings) refreshSettings();
  // The panel over the graph on a narrower screen stops at the terminal, which keeps its controls.
  const termH = $('term').hidden ? 0 : $('term').offsetHeight;
  if (state.termH !== termH) { state.termH = termH; $('work').style.setProperty('--term-h', termH + 'px'); }
  $('gEmpty').hidden = !!model.run.started || !state.connected;
  if (!$('gEmpty').hidden) $('gEmpty').textContent = 'Waiting for the first step of the run…';
}

// A run that ended (or stopped) opens on the whole graph when that is still readable, else at its end.
// A run opens at the largest zoom (up to 100 %) at which the whole of it fits in about two screen widths.
// A run that ended (or stopped) then shows all of it when that fits the view, else its end; a run that
// still moves follows now.
function initialView() {
  const run = model.run;
  const over = run.ended || TERMINAL.has(run.status) || run.alive === false || (run.replay && run.replay.finished);
  graph.update(true);
  const box = $('gScroll');
  const zoom = graph.zoomFitting(2 * box.clientWidth);
  graph.setZoom(zoom);
  if (!over) { graph.setFollow(true); return; }
  const available = box.clientWidth - graph.headWidth() - 30;
  if (graph.layoutAt(zoom).xRight + 40 <= available) { graph.setFollow(false); graph.setScroll(0); return; }
  graph.setFollow(true, { scroll: true });
}

async function boot() {
  $('railMap').appendChild(icon('graph', 20));
  $('railHelp').appendChild(icon('help', 20));
  $('railSettings').appendChild(icon('gear', 20));
  $('gFollowIcon').appendChild(icon('follow', 14));
  $('gZoomOut').appendChild(icon('minus', 15));
  $('gZoomIn').appendChild(icon('plus', 15));
  $('termIcon').appendChild(icon('terminal', 14));
  $('latestBtn').prepend(icon('arrowDown', 13));
  graph = new GraphView(model, {
    scroll: $('gScroll'), heads: $('gHeads'), canvas: $('gCanvas'), layer: $('gLayer'), svg: $('gSvg'), bandsEl: $('gBands'),
    rulerEl: $('gRuler'), nowEl: $('gNow'), nowChip: $('gNowChip'), future: $('gFuture'), tip: $('gTip'),
    ctl: { zoomOut: $('gZoomOut'), zoomIn: $('gZoomIn'), zoomFit: $('gZoomFit'), follow: $('gFollow') },
  }, {
    onSelect: (id, opts) => select('node', id, Object.assign({ from: 'graph' }, opts || {})),
    onAgent: (id) => select('agent', id, { from: 'lane' }),
    nowSeconds, moving: runCanMove, settings: graphSettings,
  });
  term = new TerminalView(model, {
    root: $('term'), body: $('termBody'), inner: $('termInner'), search: $('termSearch'),
    count: $('termCount'), latest: $('latestBtn'), size: $('termSize'), empty: $('termEmpty'),
  }, {
    onSelect: (id, opts) => select('node', id, opts),
    onAgent: (id) => select('agent', id, { from: 'term' }),
    onQuery: (q) => { graph.matches = q; graph.schedule(false); },
    onResize: () => { graph.schedule(false); requestAnimationFrame(() => onModel()); },
    standsFor: (id) => graph.nodeForRow(id),
    total: $('termTotal'),
    notes,
  });
  term.setState('normal');
  panel = new Panel(model, $('panel'), {
    onClose: () => closePanel(),
    onAgent: (id) => select('agent', id, { from: 'panel' }),
    onJump: (id) => jumpTo(id),
    fetchNode: (id) => api('/api/node/' + encodeURIComponent(id)),
    fetchAgent: (id) => api('/api/agent/' + encodeURIComponent(id)),
    fetchWake: (offset) => api('/api/wake/' + encodeURIComponent(offset)),
  });
  $('railMap').addEventListener('click', () => { toggleSettings(false); toggleLegend(false); $('gScroll').focus({ preventScroll: true }); });
  $('railSettings').addEventListener('click', () => toggleSettings());
  $('railHelp').addEventListener('click', () => toggleLegend());
  $('savedBtn').addEventListener('click', () => select('savings', 'savings', { from: 'header' }));
  $('taskTitle').addEventListener('click', () => { const root = model.rootId(); if (root) select('node', root, { from: 'header' }); });
  settings.on(() => applySettings());
  wireKeys();
  applySettings();
  model.on(onModel);
  try {
    await openSession();
    const snapshot = await api('/api/map');
    model.reset(snapshot);
    state.connected = true;
  } catch (err) {
    showFatal(err.message === 'unauthorized'
      ? 'Open the map with the link that `bello ui` printed (it carries a one-time key).'
      : 'Could not reach the map server: ' + err.message);
    return;
  }
  // Automation hook (screenshots, tests). Read-only access to the page state.
  window.__belloMap = {
    model, graph, term, panel, settings, select, closePanel, jumpTo, state,
    findNode: (text) => (model.rows.find((n) => (n.t || '').includes(text) || model.title(n).includes(text)) || {}).id,
    geometry: (zoom, opts) => graph.geometry(zoom, opts),
    layout: { compress, layout },  // for the layout's tests: the same code on made-up scenes
  };
  onModel();
  graph.update(true);
  graph.render(true);
  term.render();
  connectStream();
  setInterval(() => { renderHeader(); renderReplay(); }, 1000);
}

boot();
