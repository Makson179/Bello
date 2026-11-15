// Bello run map: page bootstrap. Talks only to its own server.

import { COLORS, PILL, clock, doingText, el, hexA, isBusy, isSettled, isStopped, kTok, num, savingsRecorded } from './fmt.js';
import { icon } from './icons.js';
import { MapModel } from './model.js';
import { TreeView, agentColor } from './tree.js';
import { Panel } from './panel.js';

const $ = (id) => document.getElementById(id);
const model = new MapModel();
let tree, panel;
let source = null;
let selection = { mode: 'now', target: '' };
let showAllSubs = false;
let searchHits = [];
let searchIndex = -1;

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

// ---- header ------------------------------------------------------------------
function statusView(run) {
  const s = run.status;
  if (s === 'complete') return ['complete', '#63DB98', false];
  if (s === 'escalated') return ['escalated', '#FFB547', false];
  if (s === 'stuck') return ['stuck', '#FF8E9C', false];
  if (s === 'provider_failure') return ['provider failure', '#FF8E9C', false];
  if (s === 'exited') return ['exited', '#9AA3B2', false];
  if (s === 'paused') return ['paused', '#FFB547', false];
  const prefix = run.replay ? 'replay · ' : 'live · ';
  if (run.alive === false) return ['controller not running', '#9AA3B2', false];
  if (run.replay && run.replay.finished) return ['replay · end of the recording', '#9AA3B2', false];
  if (s === 'restarting') return [prefix + 'restarting', '#FFB547', true];
  const phase = run.livePhase || 'coding';
  const color = phase === 'completion review' ? '#63DB98' : phase === 'adversary' ? '#FF7A8C' : phase === 'starting' ? '#9AA3B2' : '#5EC8FF';
  return [prefix + phase, color, true];
}

function nowSeconds() {
  const run = model.run;
  if (run.replay && run.replay.t) return run.replay.t;
  if (run.ended) return run.ended;
  if ((!run.live || run.alive === false) && run.lastTs) return run.lastTs;
  return Date.now() / 1000;
}

function renderHeader() {
  const run = model.run;
  $('project').textContent = run.project || '';
  $('taskTitle').textContent = run.task || (run.started ? 'Task' : 'Waiting for the run to start…');
  document.title = (run.task ? run.task + ' · ' : '') + 'Bello run map';
  const [text, color, live] = statusView(run);
  $('statusText').textContent = text;
  const chip = $('statusChip');
  chip.style.color = color;
  chip.style.background = hexA(color, 0.12);
  const dot = $('statusDot');
  dot.style.background = color;
  dot.classList.toggle('blink', live);
  $('runClock').textContent = run.started ? clock(nowSeconds() - run.started) : '00:00';
  const badges = $('badges');
  const items = [];
  if ((run.generation || 0) > 0 || (run.restarts || 0) > 0) items.push(['gen ' + (run.generation || 0) + ' · ' + (run.restarts || 0) + ' restart' + (run.restarts === 1 ? '' : 's'), 'Generation and restart count']);
  if (run.goal) items.push(['Goal', 'Goal mode is on']);
  if (run.nnfc) items.push([run.nnfcThreshold ? 'NNFC at ' + kTok(run.nnfcThreshold) : 'NNFC on', 'No Need For Context compresses context at this many tokens']);
  if (run.rateLimit != null) items.push(['rate limit ' + Math.round(run.rateLimit) + '% used', 'Subscription rate limit used in the primary window, as last reported by the engine']);
  if (run.activity === false) items.push(['older Bello: partial data', 'This run has no activity log; some details were not recorded']);
  const key = JSON.stringify(items);
  if (badges.dataset.key !== key) {
    badges.dataset.key = key;
    badges.replaceChildren(...items.map(([label, title]) => el('span', { class: 'badge', title }, label)));
  }
  const savings = model.savings || {};
  const parts = savings.parts || [];
  $('savedValue').textContent = savingsRecorded(run, savings) ? num(savings.total || 0) : '—';
  $('savedBreak').textContent = parts.map((p) => {
    const name = p.key === 'nnfc' ? 'NNFC' : p.key;
    if (p.off) return name + ' off';
    if (!p.recorded) return name + ' not recorded';
    return name + ' ' + (p.estimate ? '≈' : '') + kTok(p.tokens || 0);
  }).join(' · ');
}

// ---- agent chips -----------------------------------------------------------------
function renderChips() {
  const nav = $('chips');
  const agents = [...model.agents.values()].filter((a) => !a.hidden).sort((a, b) => (a.order || 0) - (b.order || 0));
  const subs = agents.filter((a) => a.role === 'subagent');
  const others = agents.filter((a) => a.role !== 'subagent');
  let shownSubs = subs;
  let hiddenSubs = 0;
  if (!showAllSubs && subs.length > 8) {
    const ranked = subs.slice().sort((a, b) => (isBusy(model.run, b) ? 1 : 0) - (isBusy(model.run, a) ? 1 : 0));
    shownSubs = ranked.slice(0, 8).sort((a, b) => (a.order || 0) - (b.order || 0));
    hiddenSubs = subs.length - 8;
  }
  const list = [...others.filter((a) => a.role === 'coder' || a.role === 'revision'), ...shownSubs, ...others.filter((a) => a.role !== 'coder' && a.role !== 'revision')];
  const key = JSON.stringify(list.map((a) => [a.id, a.name, a.state, a.doing])) + isStopped(model.run) + !!model.run.ended + selection.mode + selection.target + hiddenSubs + showAllSubs;
  if (nav.dataset.key === key) return;
  nav.dataset.key = key;
  const chips = list.map((a) => {
    const color = COLORS[a.role] || COLORS.system;
    const busy = isBusy(model.run, a);
    const off = a.state === 'sleeping' || isSettled(a) || isStopped(model.run);
    const picked = selection.mode === 'agent' && selection.target === a.id;
    const button = el('button', { type: 'button', class: 'chip btBtn', 'aria-pressed': picked ? 'true' : 'false', onclick: () => select('agent', a.id) });
    if (busy) button.style.borderColor = hexA(color, 0.55);
    if (off) button.style.opacity = '0.6';
    if (picked) { button.style.backgroundColor = '#1A1F26'; button.style.borderColor = color; }
    const dot = el('span', { class: 'chipDot' });
    if (busy) { dot.style.background = color; dot.style.boxShadow = '0 0 0 3px ' + hexA(color, 0.2); }
    else if (off) dot.style.border = '1.5px solid ' + color;
    else dot.style.background = hexA(color, 0.7);
    button.append(dot, el('span', { class: 'chipText' }, el('span', { class: 'chipName', text: a.name }), el('span', { class: 'chipStatus', text: doingText(model.run, a) })));
    return button;
  });
  if (hiddenSubs > 0 || showAllSubs && subs.length > 8) {
    chips.push(el('button', { type: 'button', class: 'chip btBtn', onclick: () => { showAllSubs = !showAllSubs; renderChips(); } },
      el('span', { class: 'chipText' }, el('span', { class: 'chipName', text: showAllSubs ? 'Fewer subagents' : '+' + hiddenSubs + ' subagents' }),
        el('span', { class: 'chipStatus', text: showAllSubs ? 'Show the busy ones only' : 'Show all of them' }))));
  }
  nav.replaceChildren(...chips);
}

// ---- toolbar ----------------------------------------------------------------------
function renderToolbar() {
  const replay = model.run.replay;
  const box = $('replayControls');
  box.hidden = !replay;
  if (!replay) return;
  const key = JSON.stringify([replay.playing, replay.speed, replay.finished]);
  if (box.dataset.key !== key) {
    box.dataset.key = key;
    const playing = replay.playing && !replay.finished;
    const play = el('button', { type: 'button', class: 'tbtn btBtn', onclick: () => replayControl(playing ? 'pause' : 'play') },
      icon(playing ? 'pause' : 'play', 14), el('span', { text: playing ? 'Pause' : 'Play' }));
    const restart = el('button', { type: 'button', class: 'tbtn btBtn', onclick: () => replayControl('restart') }, 'Restart');
    const speeds = el('span', { class: 'seg', role: 'group', 'aria-label': 'Replay speed' }, ...[1, 10, 30, 100].map((s) => el('button', {
      type: 'button', class: 'tbtn speed btBtn', 'aria-pressed': Math.abs(replay.speed - s) < 0.01 ? 'true' : 'false',
      onclick: () => replayControl('speed', s), title: s + ' times the recorded pace',
    }, s + '×')));
    const position = el('span', { class: 'replayPos', id: 'replayPos' });
    box.replaceChildren(play, restart, speeds, position, el('span', { class: 'tsep', 'aria-hidden': 'true' }));
    box.style.display = 'inline-flex';
    box.style.gap = '6px';
    box.style.alignItems = 'center';
    box.style.flexWrap = 'wrap';
  }
  const pos = $('replayPos');
  if (pos && replay.start) pos.textContent = clock((replay.t || replay.start) - replay.start) + ' / ' + clock(replay.end - replay.start);
}

async function replayControl(action, value) {
  try { await api('/api/replay', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Bello-CSRF': '1' }, body: JSON.stringify({ action, value }) }); }
  catch (err) { /* the next update shows the real state */ }
}

function setFollowButton(on) { $('followBtn').setAttribute('aria-pressed', on ? 'true' : 'false'); }

function wireToolbar() {
  $('followBtn').addEventListener('click', () => tree.setFollow(!tree.follow));
  $('nowBtn').addEventListener('click', () => {
    tree.setFollow(true);
    const coder = model.now.coder || model.now.revision || model.now.bello;
    if (coder && coder.node) tree.scrollToNode(coder.node);
  });
  const filters = [['fltSubagents', 'subagents'], ['fltWatch', 'watch'], ['fltTriage', 'triage']];
  for (const [id, name] of filters) {
    $(id).addEventListener('click', () => {
      const on = !model.filters[name];
      model.setFilter(name, on);
      $(id).setAttribute('aria-pressed', on ? 'true' : 'false');
      runSearch(search.value);  // hits hidden by a filter do not count
    });
  }
  const search = $('search');
  search.addEventListener('input', () => runSearch(search.value));
  search.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') { event.preventDefault(); stepSearch(event.shiftKey ? -1 : 1); }
    if (event.key === 'Escape') { search.value = ''; runSearch(''); search.blur(); }
  });
  document.addEventListener('keydown', (event) => {
    if (event.target && (event.target.tagName === 'INPUT' || event.target.tagName === 'TEXTAREA')) return;
    if (event.key === '/') { event.preventDefault(); search.focus(); }
    if (event.key === 'Escape' && selection.mode !== 'now') select('now', '');
    // With focus on the page itself (a clicked row left the DOM), the tree still takes its keys.
    if (event.target === document.body || event.target === document.documentElement) tree.onKey(event, true);
  });
  $('savedBtn').addEventListener('click', () => select(selection.mode === 'savings' ? 'now' : 'savings', 'savings'));
}

function runSearch(query) {
  const q = query.trim().toLowerCase();
  searchHits = [];
  searchIndex = -1;
  tree.matches = new Set();
  if (q) {
    for (const node of model.rows) {
      if (!model.visible(node)) continue;
      const text = ((node.t || '') + ' ' + (node.p || []).map((p) => p[0]).join(' ')).toLowerCase();
      if (text.includes(q)) { searchHits.push(node.id); tree.matches.add(node.id); }
      if (node.g && node.g.m) for (const m of node.g.m) if ((m.t || '').toLowerCase().includes(q) && !tree.matches.has(node.id)) { searchHits.push(node.id); tree.matches.add(node.id); }
    }
  }
  $('searchCount').textContent = q ? (searchHits.length ? searchHits.length + ' found' : 'none') : '';
  tree.schedule();
}

function stepSearch(step) {
  if (!searchHits.length) return;
  searchIndex = (searchIndex + step + searchHits.length) % searchHits.length;
  const id = searchHits[searchIndex];
  $('searchCount').textContent = (searchIndex + 1) + ' of ' + searchHits.length;
  tree.setFollow(false);
  if (!tree.scrollToNode(id)) return;
  select('node', id, { keep: true });
}

// ---- selection ----------------------------------------------------------------------
function select(mode, target, opts) {
  if (mode === 'node' && selection.mode === 'node' && selection.target === target && !(opts && opts.keep)) { mode = 'now'; target = ''; }
  if (mode === 'agent' && selection.mode === 'agent' && selection.target === target) { mode = 'now'; target = ''; }
  selection = { mode, target };
  tree.selected = mode === 'node' ? target : '';
  tree.schedule();
  panel.show(mode, target);
  renderChips();
  // Stacked layout (narrow screens): bring the details into view, or a click seems to do nothing.
  // A little later, so the second click of a double click still lands on the row.
  clearTimeout(revealTimer);
  if (mode !== 'now' && !(opts && (opts.keyboard || opts.jump))) {
    revealTimer = setTimeout(() => {
      if (selection.mode !== mode || selection.target !== target) return;
      if ($('panel').getBoundingClientRect().top > window.innerHeight - 120) $('panel').scrollIntoView({ block: 'start' });
    }, 350);
  }
}
let revealTimer = 0;

function jumpTo(id) {
  tree.setFollow(false);
  if (!tree.scrollToNode(id)) {
    // The node may be filtered out or inside a collapsed group.
    const hash = id.indexOf('#');
    if (hash > 0) { model.expanded.add(id.slice(0, hash)); model._dirtyView = true; model.version++; tree.render(); tree.scrollToNode(id); }
  }
  select('node', id, { keep: true, jump: true });
  // Stacked layout: a jump from the panel shows the tree, where the node now is.
  if ($('treeBox').getBoundingClientRect().top < 0) $('treeBox').scrollIntoView({ block: 'start' });
}

// ---- boot -------------------------------------------------------------------------------
function showFatal(message) {
  $('taskTitle').textContent = message;
  $('statusText').textContent = 'not connected';
  $('panel').replaceChildren(el('div', { class: 'stack' }, el('h2', { class: 'h2', text: 'Not connected' }), el('p', { class: 'hint', text: message })));
}

async function boot() {
  tree = new TreeView(model, { box: $('treeBox'), inner: $('treeInner'), heads: $('laneHeads'), overview: $('overview') }, {
    onSelect: (id, opts) => select('node', id, opts),
    onFollowChange: (on) => setFollowButton(on),
    emptyText: () => model.run.started ? 'No steps yet.' : 'Waiting for the first step of the run…',
  });
  panel = new Panel(model, $('panel'), {
    onClose: () => select('now', ''),
    onAgent: (id) => select('agent', id),
    onJump: (id) => jumpTo(id),
    fetchNode: (id) => api('/api/node/' + encodeURIComponent(id)),
    fetchAgent: (id) => api('/api/agent/' + encodeURIComponent(id)),
    fetchWake: (offset) => api('/api/wake/' + encodeURIComponent(offset)),
  });
  wireToolbar();
  model.on(() => {
    // A replay restart (or a new run) can take the selected node or agent away.
    if ((selection.mode === 'node' && !model.hasNode(selection.target)) ||
        (selection.mode === 'agent' && !model.agents.has(selection.target))) select('now', '');
    renderHeader();
    renderChips();
    renderToolbar();
    tree.schedule();
    panel.render(false);
  });
  try {
    await openSession();
    const snapshot = await api('/api/map');
    model.reset(snapshot);
  } catch (err) {
    showFatal(err.message === 'unauthorized'
      ? 'Open the map with the link that `bello ui` printed (it carries a one-time key).'
      : 'Could not reach the map server: ' + err.message);
    return;
  }
  // Automation hook (screenshots, tests). Read-only access to the page state.
  window.__belloMap = { model, tree, select, jumpTo, findNode: (text) => (model.rows.find((n) => (n.t || '').includes(text)) || {}).id };
  renderHeader(); renderChips(); renderToolbar(); panel.show('now', ''); tree.render();
  tree.scrollToNewest(true);
  connectStream();
  setInterval(() => { renderHeader(); renderToolbar(); }, 1000);
}

boot();
