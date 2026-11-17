// Bello run map: page bootstrap. Talks only to its own server.
//
// Layout: a narrow column on the left (the map, "?" and Settings), a one-line header,
// the map of key steps, the terminal with every action under it, and a details panel
// on the right that opens only when something is selected.

import { COLORS, clock, doingText, el, hexA, humanDur, isBusy, isPausedReplay, isStopped, kTok, num, savingsRecorded } from './fmt.js';
import { icon } from './icons.js';
import { MapModel } from './model.js';
import { Panel } from './panel.js';
import { Settings, renderSettings } from './settings.js';
import { TerminalView } from './term.js';
import { TreeView, laneGroups } from './tree.js';

const $ = (id) => document.getElementById(id);
const model = new MapModel();
const settings = new Settings();
const TERMINAL = new Set(['complete', 'escalated', 'stuck', 'provider_failure', 'exited']);
const state = { connected: false, sel: null, screen: 'map', pop: null, legend: false };
let tree, term, panel, source = null, refreshSettings = null;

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
  return Date.now() / 1000;
}

// New steps can still come: a live run with its controller, or a replay before its end.
function runCanMove() {
  const run = model.run;
  return state.connected && !run.ended && !TERMINAL.has(run.status) && run.alive !== false && !(run.replay && run.replay.finished);
}

function statusView() {
  const run = model.run;
  const gray = '#9AA3B2';
  if (!state.connected) return { text: state.failed ? 'not connected' : 'connecting', color: gray };
  const started = run.started;
  if (TERMINAL.has(run.status)) {
    const took = started != null && run.ended != null ? humanDur(run.ended - started) : '';
    const words = { complete: ['finished', '#63DB98'], escalated: ['escalated', '#FFB547'], stuck: ['stuck', '#FF8E9C'],
      provider_failure: ['provider failure', '#FF8E9C'], exited: ['exited', gray] }[run.status];
    if (run.status === 'complete') return { text: took ? 'finished in ' + took : 'finished', color: words[1] };
    return { text: words[0] + (took ? ' after ' + took : ''), color: words[1] };
  }
  if (started == null) return { text: 'waiting for the run to start', color: gray };
  const at = clock(nowSeconds() - started);
  if (run.alive === false) {
    return { text: 'stopped', clock: at, color: gray,
      title: 'The controller of this run is not running, so nothing moves: this is the last recorded state. Resume the run with bello to continue it.' };
  }
  if (run.replay && run.replay.finished) return { text: 'recording ends', clock: at, color: gray, title: 'The recording ends here, before the run finished.' };
  if (isPausedReplay(run)) return { text: 'paused', clock: at, color: gray, title: 'The replay is paused: press Play to go on.' };
  if (run.status === 'paused') return { text: 'paused', clock: at, color: '#FFB547' };
  if (run.status === 'restarting') return { text: 'restarting', clock: at, color: '#FFB547', live: true };
  return { text: 'running', clock: at, color: '#5EC8FF', live: true };
}

const PRESENT = {
  Writing: 'writes', Reading: 'reads', Running: 'runs', Rerunning: 'reruns', Searching: 'searches', Spawning: 'spawns',
  Fetching: 'fetches', Updating: 'updates', Using: 'uses', Compressing: 'compresses', Declaring: 'declares',
  Getting: 'gets', Sending: 'sends', Starting: 'starts', Listing: 'lists', Opening: 'opens', Deleting: 'deletes',
  Viewing: 'views', Editing: 'edits', Asking: 'asks', Taking: 'takes', Checking: 'checks', Reviewing: 'reviews',
  Attacking: 'attacks', Watching: 'watches',
};

// What the coder is doing, from its latest step and its state, in a few words:
// "Coder runs tests", "Coder waits for 3 subagents", "Coder waits for completion review".
function coderPhrase(agent, subsWorking) {
  const lastId = model.lastNodeOf(agent.id);
  const last = lastId ? model.byId.get(lastId) : null;
  const name = agent.name;
  if (last && last.st === 'run') {
    if (last.k === 'exec') return name + ' runs ' + (last.key ? 'tests' : (last.t || '').replace(/^(Re)?run /i, ''));
    if (last.k === 'nnfc') return name + ' compresses its context';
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

function nowSummary() {
  if (!runCanMove() || model.run.started == null) return '';
  const busy = busyAgents();
  const parts = [];
  const subs = busy.filter((a) => a.role === 'subagent').length;
  let waitsForSubs = false;
  for (const agent of busy) {
    if (agent.role !== 'coder' && agent.role !== 'revision') continue;
    const phrase = coderPhrase(agent, subs);
    waitsForSubs = waitsForSubs || /waits for \d+ subagent/.test(phrase);
    parts.push(phrase);
  }
  if (subs && !waitsForSubs) parts.push(subs === 1 ? '1 subagent working' : subs + ' subagents working');
  const words = { completion: 'completion review checking', adversary: 'adversary attacking', checker: 'checking the adversary\'s report',
    runtime: 'runtime checking', triage: 'triage checking' };
  for (const role of ['completion', 'adversary', 'checker', 'runtime', 'triage']) if (busy.some((a) => a.role === role)) parts.push(words[role]);
  return 'Now: ' + (parts.length ? parts.join(', ') : 'waiting for the next step');
}

// ---- header --------------------------------------------------------------------------------------
function renderHeader() {
  const run = model.run;
  // The describer's short task title when there is one; the task itself is one click away.
  const short = model.taskTitle();
  const title = short || (run.started ? 'Task' : (state.connected ? 'Waiting for the run to start…' : $('taskTitle').textContent));
  if ($('taskTitle').textContent !== title) $('taskTitle').textContent = title;
  $('taskTitle').disabled = !model.rootId();
  const tip = 'The task and this run\'s settings' + (run.task && short !== run.task ? ': ' + run.task : '');
  if ($('taskTitle').title !== tip) $('taskTitle').title = tip;
  document.title = (short ? short + ' · ' : '') + 'Bello run map';
  const view = statusView();
  $('statusText').textContent = view.text;
  $('statusClock').textContent = view.clock || '';
  const status = $('status');
  status.style.color = view.color;
  status.style.background = hexA(view.color, 0.12);
  status.title = view.title || '';
  $('statusDot').style.background = view.color;
  $('statusDot').classList.toggle('blink', !!view.live && !isStopped(run) && !isPausedReplay(run));
  if ($('statusLive').textContent !== view.text) $('statusLive').textContent = view.text;
  const summary = nowSummary();
  const nowBtn = $('nowBtn');
  nowBtn.hidden = !summary;
  if (nowBtn.textContent !== summary) nowBtn.textContent = summary;
  nowBtn.title = summary ? summary + '. Show each active agent' : '';
  const savings = model.savings || {};
  const saved = $('savedBtn');
  const show = savingsRecorded(run, savings) && (savings.total || 0) > 0;
  saved.hidden = !show;
  if (show) {
    saved.textContent = kTok(savings.total) + ' tokens saved';
    saved.title = num(savings.total) + ' tokens saved. Show the breakdown';
  }
  $('top').classList.toggle('hasNow', !!summary);
  if (state.pop && state.pop.kind === 'now') {
    if (!summary) closePop(false); else fillNowPop();
  }
}

// ---- popovers: "Now", lane menus, the legend -----------------------------------------------------
function placePop(pop, anchor, where) {
  const rect = anchor.getBoundingClientRect();
  pop.style.left = ''; pop.style.top = ''; pop.style.right = ''; pop.style.bottom = '';
  const phone = window.innerWidth <= 640;
  if (where === 'rail' && !phone) {
    pop.style.left = (rect.right + 8) + 'px';
    pop.style.bottom = Math.max(8, window.innerHeight - rect.bottom) + 'px';
    return;
  }
  if (where === 'rail') {
    pop.style.left = '8px'; pop.style.right = '8px';
    pop.style.bottom = (window.innerHeight - rect.top + 8) + 'px';
    return;
  }
  pop.style.top = (rect.bottom + 6) + 'px';
  const width = pop.offsetWidth || 320;
  pop.style.left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8)) + 'px';
}

function openPop(kind, anchor, content, label) {
  closePop(false);
  const pop = $('pop');
  delete pop.dataset.key;
  pop.replaceChildren(content);
  pop.setAttribute('aria-label', label);
  pop.hidden = false;
  placePop(pop, anchor, 'below');
  state.pop = { kind, anchor };
  anchor.setAttribute('aria-expanded', 'true');
  const first = pop.querySelector('button');
  if (first) first.focus({ preventScroll: true });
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

function agentList(agents, onPick) {
  const list = el('div', { class: 'popList' });
  for (const agent of agents) {
    const color = COLORS[agent.role] || COLORS.system;
    const busy = isBusy(model.run, agent);
    const dot = el('span', { class: 'chipDot' });
    if (busy) dot.style.background = color; else dot.style.border = '1.5px solid ' + color;
    // A named subagent keeps its start-order tag: "Slug function (Sub 1)".
    const name = model.agentLabel(agent) + (model.agentNamed(agent) ? ' (' + (agent.short || agent.name) + ')' : '');
    list.appendChild(el('button', { type: 'button', class: 'popItem', 'data-agent': agent.id, onclick: () => onPick(agent) }, dot,
      el('span', { class: 'popText' }, el('span', { class: 'popName', style: { color }, text: name + (agent.subtitle ? ' · ' : '') },
        agent.subtitle ? el('span', { class: 'popSub', text: agent.subtitle }) : null),
        el('span', { class: 'popDoing', text: doingText(model.run, agent) }))));
  }
  return list;
}

// Rebuilt only when who is busy changes; otherwise the texts change in place, so a click
// or the keyboard focus on an item survives the run moving.
function fillNowPop() {
  const busy = busyAgents();
  const pop = $('pop');
  const key = busy.map((a) => a.id + ':' + model.agentLabel(a)).join('|');
  if (pop.dataset.key === key && pop.querySelector('.popList')) {
    pop.querySelectorAll('.popItem').forEach((item, i) => {
      const doing = item.querySelector('.popDoing');
      const text = doingText(model.run, busy[i]);
      if (doing && doing.textContent !== text) doing.textContent = text;
    });
    return;
  }
  const focused = document.activeElement && pop.contains(document.activeElement) ? document.activeElement.dataset.agent : '';
  pop.dataset.key = key;
  pop.replaceChildren(el('div', { class: 'popBox' }, el('div', { class: 'popTitle', text: 'Now' }),
    agentList(busy, (agent) => { closePop(); select('agent', agent.id, { from: 'now' }); })));
  const again = focused ? pop.querySelector('.popItem[data-agent="' + CSS.escape(focused) + '"]') : null;
  if (again) again.focus({ preventScroll: true });
}

function toggleNowPop() {
  if (state.pop && state.pop.kind === 'now') { closePop(); return; }
  openPop('now', $('nowBtn'), el('div'), 'Active agents');
  delete $('pop').dataset.key;
  fillNowPop();
  placePop($('pop'), $('nowBtn'), 'below');
  const first = $('pop').querySelector('button');
  if (first) first.focus({ preventScroll: true });
}

function onLaneHead(group, button) {
  const agents = laneGroups(model)[group] || [];
  if (agents.length === 1) { select('agent', agents[0].id, { from: 'lane' }); return; }
  if (state.pop && state.pop.kind === 'lane:' + group) { closePop(); return; }
  const titles = { watch: 'Supervision', coder: 'Coder', subagents: 'Subagents' };
  openPop('lane:' + group, button, el('div', { class: 'popBox' }, el('div', { class: 'popTitle', text: titles[group] }),
    agentList(agents, (agent) => { closePop(); select('agent', agent.id, { from: 'lane' }); })), titles[group]);
}

function legendSample(style) { const span = el('span'); Object.assign(span.style, style); return span; }

function buildLegend() {
  const row = (sample, text) => el('div', { class: 'legendRow' }, el('span', { class: 'legendIcon' }, sample), el('span', { text }));
  const s = legendSample;
  return el('div', { class: 'legendCard' },
    el('div', { class: 'legendHead' }, el('h2', { class: 'legendTitle', text: 'How to read the map' }),
      el('button', { type: 'button', class: 'closeBtn small', 'aria-label': 'Close', onclick: () => toggleLegend(false) }, icon('close', 14))),
    el('p', { class: 'legendText', text: 'Each row is a key step. The run grows down from the task. Lanes, left to right: Watch (supervision), Coder, Subagents.' }),
    el('div', { class: 'legendKey' }, ...[['Coder', COLORS.coder], ['Subagents', COLORS.subagent], ['Runtime', COLORS.runtime],
      ['Completion review', COLORS.completion], ['Adversary and findings checker', COLORS.adversary]].map(([name, color]) => el('span', { style: { color }, text: name }))),
    row(s({ width: '14px', height: '14px', borderRadius: '50%', border: '2px solid #E8EBEF', boxSizing: 'border-box' }), 'The task'),
    row(s({ width: '10px', height: '10px', borderRadius: '50%', background: '#5EC8FF' }), 'A step of the coder or a subagent'),
    row(s({ width: '11px', height: '11px', borderRadius: '50%', border: '2px solid #A99BFF', boxSizing: 'border-box' }), 'A subagent starting, or a result or message arriving'),
    row(s({ width: '9px', height: '9px', borderRadius: '2px', background: '#FFB547', transform: 'rotate(45deg)' }), 'A supervision check and its verdict'),
    row(s({ width: '7px', height: '7px', borderRadius: '2px', background: '#FF7A8C', transform: 'rotate(45deg)' }),
      'Under the adversary: the findings checker, which decides what of its report reaches the coder'),
    row(s({ width: '18px', height: '0', borderTop: '2px solid #FF7A8C' }), 'Solid: one check in two steps'),
    row(s({ width: '14px', height: '14px', borderRadius: '50%', background: '#63DB98' }), 'The end of the run: how and why it ended'),
    row(el('span', { class: 'legendEye' }, icon('watch', 15)), 'The eye: the runtime watching the coder'),
    row(s({ width: '18px', height: '18px', borderRadius: '50%', border: '2px solid #5EC8FF', boxSizing: 'border-box' }), 'Where an agent is now (dashed: waiting)'),
    row(s({ width: '5px', height: '18px', borderRadius: '3px', background: '#5EC8FF', opacity: '.6' }), 'A thicker line: more context; it thins after NNFC'),
    row(s({ width: '18px', height: '0', borderTop: '2px dashed #A99BFF' }), 'Dashed: a result or a verdict going back'),
    row(s({ width: '18px', height: '0', borderTop: '2px dotted #5EC8FF' }), 'Dotted: the agent was waiting'),
    el('p', { class: 'legendText', text: 'Reads, edits, searches and other small steps are in the terminal below. Click a step or a line for its details.' }));
}

function toggleLegend(open = !state.legend, { focus = false } = {}) {
  const legend = $('legend');
  if (open === state.legend) return false;
  state.legend = open;
  $('railHelp').setAttribute('aria-expanded', open ? 'true' : 'false');
  $('railHelp').classList.toggle('on', open);
  if (open) {
    closePop(false);
    state.legendFrom = document.activeElement;
    legend.replaceChildren(buildLegend());
    legend.hidden = false;
    placePop(legend, $('railHelp'), 'rail');
    if (focus) legend.querySelector('.closeBtn').focus({ preventScroll: true });
  } else {
    const back = legend.contains(document.activeElement) ? (state.legendFrom && state.legendFrom.isConnected ? state.legendFrom : $('railHelp')) : null;
    legend.hidden = true;
    if (back) back.focus({ preventScroll: true });
  }
  return true;
}

// ---- replay bar and "Jump to now" ------------------------------------------------------------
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
    const play = el('button', { type: 'button', class: 'rbtn', id: 'replayPlay', 'data-action': 'play', 'aria-label': playing ? 'Pause the replay' : 'Play the replay',
      onclick: () => replayControl(playing ? 'pause' : 'play') }, icon(playing ? 'pause' : 'play', 13), el('span', { text: playing ? 'Pause' : 'Play' }));
    const speeds = el('span', { class: 'rseg', role: 'group', 'aria-label': 'Replay speed' }, ...[1, 10, 30, 100].map((s) => el('button', {
      type: 'button', class: 'rbtn speed', 'data-action': 'speed' + s, 'aria-pressed': Math.abs(replay.speed - s) < 0.01 ? 'true' : 'false',
      onclick: () => replayControl('speed', s), title: s + ' times the recorded pace',
    }, s + '×')));
    const restart = el('button', { type: 'button', class: 'rbtn', 'data-action': 'restart', 'aria-label': 'Restart the replay', title: 'Restart',
      onclick: () => replayControl('restart') }, icon('restart', 13));
    bar.replaceChildren(el('span', { class: 'rtag', text: 'Replay' }), play, speeds, restart, el('span', { class: 'rpos', id: 'replayPos' }));
    const again = had ? bar.querySelector('[data-action="' + had + '"]') : null;
    if (again) again.focus({ preventScroll: true });
  }
  const pos = $('replayPos');
  if (pos && replay.start) pos.textContent = clock((replay.t || replay.start) - replay.start) + ' / ' + clock(replay.end - replay.start);
}

function renderJump() {
  const box = $('treeBox');
  $('jumpBtn').hidden = tree.follow || !runCanMove() || state.screen !== 'map' || box.scrollHeight <= box.clientHeight + 2;
}

// ---- selection -------------------------------------------------------------------------------------
function syncSelection() {
  const sel = state.sel;
  const nodeId = sel && sel.kind === 'node' ? sel.id : '';
  const row = nodeId ? model.mapRowOf(nodeId) : '';
  tree.selected = row;
  term.selected = nodeId;
  term.owned = row;
  tree.schedule();
  term.schedule();
}

const phone = () => window.matchMedia('(max-width: 640px)').matches;
const behindPanel = () => [$('rail'), $('top'), document.querySelector('#work > .mapCol')];

function openPanel() {
  const panelEl = $('panel');
  if (panelEl.hidden) {
    panelEl.hidden = false;
    $('app').classList.add('panelOpen');
    tree.schedule();
    term.schedule();
  }
  // On a phone the panel covers the screen: what is behind it cannot be reached until it closes.
  if (phone()) {
    for (const node of behindPanel()) node.inert = true;
    requestAnimationFrame(() => { const close = $('panel').querySelector('.closeBtn'); if (close && !$('panel').contains(document.activeElement)) close.focus({ preventScroll: true }); });
  }
}

function select(kind, id, opts = {}) {
  const sel = state.sel;
  if (sel && sel.kind === kind && sel.id === id && !opts.keep) { closePanel(); return; }
  const opener = sel ? sel.opener : document.activeElement;
  state.sel = { kind, id, from: opts.from || 'map', opener: opener && opener !== document.body ? opener : null };
  openPanel();
  panel.show(kind, id);
  syncSelection();
  if (kind !== 'node') return;
  const row = tree.selected;
  if (opts.from && opts.from !== 'map' && row) {
    // A line or a link elsewhere: bring its key step into view and light it up.
    const view = model.view();
    const item = view.items[view.indexOf.get(row)];
    const box = $('treeBox');
    if (item && (item.y < box.scrollTop + 34 || item.y + item.h > box.scrollTop + box.clientHeight - tree.bottomPad)) {
      tree.setFollow(false);
      tree.scrollToNode(row);
    }
    tree.flash(row);
  }
  if (opts.from !== 'term') term.reveal(id);
}

function closePanel({ restore = true } = {}) {
  const sel = state.sel;
  if (!sel) return false;
  const row = tree.selected;
  state.sel = null;
  $('panel').hidden = true;
  $('app').classList.remove('panelOpen');
  for (const node of behindPanel()) node.inert = false;
  panel.mode = '';
  syncSelection();
  tree.schedule();
  if (!restore) return true;
  // Back where the panel was opened from, so the keyboard continues there.
  let where = sel.opener && sel.opener.isConnected && !sel.opener.closest('#panel') ? sel.opener : null;
  if (!where && sel.kind === 'node') {
    where = sel.from === 'term' ? $('termInner').querySelector('.tl[data-id="' + CSS.escape(sel.id) + '"]')
      : $('treeInner').querySelector('.row[data-id="' + CSS.escape(row) + '"]');
  }
  if (where) where.focus({ preventScroll: true });
  return true;
}

function jumpTo(id) { select('node', id, { from: 'panel', keep: true }); }

// ---- screens and settings --------------------------------------------------------------------
function showScreen(name) {
  if (state.screen === name) return;
  state.screen = name;
  $('mapScreen').hidden = name !== 'map';
  $('settingsScreen').hidden = name !== 'settings';
  for (const [id, screen] of [['railMap', 'map'], ['railSettings', 'settings']]) {
    if (screen === name) $(id).setAttribute('aria-current', 'page'); else $(id).removeAttribute('aria-current');
  }
  closePop(false);
  toggleLegend(false);
  if (name === 'settings') {
    if (!refreshSettings) refreshSettings = renderSettings($('settingsScreen'), settings, { onBack: () => showScreen('map'), describer: describerLine });
    else refreshSettings();
    const title = $('settingsScreen').querySelector('.setTitle');
    if (title) { title.tabIndex = -1; title.focus({ preventScroll: true }); }
  } else {
    tree.reset();
    term.schedule();
    requestAnimationFrame(() => {
      if (tree.follow && runCanMove()) tree.scrollToNewest(true);
      if (document.activeElement === document.body || !document.activeElement || $('settingsScreen').contains(document.activeElement)) $('railMap').focus({ preventScroll: true });
    });
  }
  renderJump();
}

// The Settings screen's line about this run's descriptions.
function describerLine() {
  const narr = model.narr;
  const info = narr.info || {};
  const by = model.describedBy({ b: info.by != null && narr.by[info.by] ? info.by : narr.by.length - 1 });
  // Only key steps show descriptions; count those.
  const steps = [...narr.rows.keys()].filter((id) => (model.byId.get(id) || {}).key).length, names = narr.agents.size;
  const counts = [steps ? steps + (steps === 1 ? ' step' : ' steps') : '', names ? names + (names === 1 ? ' subagent name' : ' subagent names') : '']
    .filter(Boolean).join(' and ');
  if (info.state === 'failed' && !steps && !names && !narr.task) {
    return 'The describer stopped without descriptions: ' + (info.reason || 'an error') + '. The map shows Bello\'s own titles.';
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

function applySettings() {
  const s = settings.values;
  const shown = model.setShow({ supervision: s.supervision, subagents: s.subagents, triage: s.triage });
  const dense = model.setDensity(s.density);
  const timed = model.timeMode !== s.time;
  const narrated = model.setShowNarr(s.narration);
  model.timeMode = s.time;
  if (!s.terminal && term.query) { $('termSearch').value = ''; term.setQuery(''); }
  $('term').hidden = !s.terminal;
  document.body.dataset.density = s.density;
  document.body.dataset.time = s.time;
  if (shown || dense || timed) {
    tree.reset();
    term.invalidate();
    syncSelection();
    if (state.sel) panel.render(true);
    if (term.query) term.setQuery(term.query);
  } else if (narrated) {
    tree.schedule();
    term.schedule();
    if (state.sel) panel.render(true);  // the person changed it: the open panel shows the other titles
    if (term.query) term.setQuery(term.query);
  }
  if (narrated) renderHeader();
  if (refreshSettings) refreshSettings();
}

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
  if (toggleLegend(false)) return true;
  if (state.screen === 'map' && closePanel()) return true;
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
    if (state.screen !== 'map') return;
    if (event.key === '/' && !$('term').hidden) {
      event.preventDefault();
      if (term.state === 'collapsed') term.setState('normal');
      $('termSearch').focus();
      return;
    }
    // With focus on the page itself (a clicked row left the DOM), the map still takes its keys.
    if (target === document.body || target === document.documentElement) tree.onKey(event, true);
  });
  // A click outside a popover or the legend closes it.
  document.addEventListener('pointerdown', (event) => {
    const t = event.target;
    if (state.pop && !$('pop').contains(t) && !state.pop.anchor.contains(t)) closePop(false);
    if (state.legend && !$('legend').contains(t) && !$('railHelp').contains(t)) toggleLegend(false);
  }, true);
  window.addEventListener('resize', () => {
    if (state.legend) placePop($('legend'), $('railHelp'), 'rail');
    if (state.pop) placePop($('pop'), state.pop.anchor, 'below');
  });
}

// ---- boot --------------------------------------------------------------------------------------------
function showFatal(message) {
  state.failed = true;
  $('taskTitle').textContent = message;
  renderHeader();
  tree.emptyEl.hidden = false;
  tree.emptyEl.textContent = message;
}

function onModel(change) {
  if (change && change.reset) {
    // A new run or a replay restart: ids start again from n1, so nothing selected or cached still holds.
    closePanel({ restore: false });
    panel.cache.clear();
    term.invalidate();
    tree.setFollow(true, { scroll: false });
  }
  const sel = state.sel;
  if ((sel && sel.kind === 'node' && !model.hasNode(sel.id)) || (sel && sel.kind === 'agent' && !model.agents.has(sel.id))) closePanel({ restore: false });
  renderHeader();
  renderReplay();
  renderJump();
  syncSelection();
  tree.schedule();
  term.schedule();
  panel.render(false);
  if (change && change.narr && refreshSettings && state.screen === 'settings') refreshSettings();
  // The overlay panel (narrow screens) stops at the terminal, which keeps its controls.
  const height = $('term').hidden ? 0 : $('term').offsetHeight;
  if (state.termH !== height) { state.termH = height; $('work').style.setProperty('--term-h', height + 'px'); }
}

async function boot() {
  $('railMap').appendChild(icon('map', 20));
  $('railHelp').appendChild(icon('help', 20));
  $('railSettings').appendChild(icon('gear', 20));
  $('jumpBtn').append(icon('arrowDown', 14), el('span', { text: 'Jump to now' }));
  $('latestBtn').prepend(icon('arrowDown', 13));
  $('termToggle').appendChild(icon('down', 14));
  tree = new TreeView(model, { box: $('treeBox'), inner: $('treeInner'), heads: $('laneHeads') }, {
    onSelect: (id, opts) => select('node', id, Object.assign({ from: 'map' }, opts || {})),
    onFollowChange: () => renderJump(),
    onLaneHead,
    emptyText: () => model.run.started ? 'No key steps yet. The terminal below lists every action.' : 'Waiting for the first step of the run…',
  });
  term = new TerminalView(model, {
    root: $('term'), body: $('termBody'), inner: $('termInner'), newest: $('termNewest'), search: $('termSearch'),
    count: $('termCount'), latest: $('latestBtn'), toggle: $('termToggle'), size: $('termSize'), empty: $('termEmpty'),
  }, {
    onSelect: (id, opts) => select('node', id, opts),
    onAgent: (id) => select('agent', id, { from: 'term' }),
    onQuery: (q) => {
      tree.matches = new Set(q ? model.view().items.filter((item) => item.n.key && model.searchText(item.n).includes(q)).map((item) => item.n.id) : []);
      tree.schedule();
    },
    onResize: () => { tree.schedule(); requestAnimationFrame(() => onModel()); },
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
  $('railMap').addEventListener('click', () => showScreen('map'));
  $('railSettings').addEventListener('click', () => showScreen(state.screen === 'settings' ? 'map' : 'settings'));
  $('railHelp').addEventListener('click', () => toggleLegend());
  $('nowBtn').addEventListener('click', () => toggleNowPop());
  $('savedBtn').addEventListener('click', () => select('savings', 'savings', { from: 'header' }));
  $('taskTitle').addEventListener('click', () => { const root = model.rootId(); if (root) select('node', root, { from: 'header' }); });
  $('jumpBtn').addEventListener('click', () => {
    tree.setFollow(true);
    renderJump();
    $('treeBox').focus({ preventScroll: true });  // the button goes away; the keyboard stays on the map
  });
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
    model, tree, term, panel, settings, select, closePanel, jumpTo, state,
    findNode: (text) => (model.rows.find((n) => (n.t || '').includes(text) || model.title(n).includes(text)) || {}).id,
  };
  onModel();
  tree.render();
  if (runCanMove()) tree.scrollToNewest(true);
  else { $('treeBox').scrollTop = 0; tree.lastTop = 0; }
  term.render();
  connectStream();
  setInterval(() => { renderHeader(); renderReplay(); }, 1000);
}

boot();
