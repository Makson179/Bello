// Bello run graph: page bootstrap. Talks only to its own server.
//
// Layout: a narrow rail on the left (Bello, the graph, "?" and the gear), a one-line header
// (the task, the stages, what happens now, the status, the clock, what the run saved), the graph in
// the middle (graph.js: a row per agent, named on the left), the terminal under it and a details
// panel on the right that opens only when something is selected.

import { clock, el, hexA, humanDur, isBusy, isPausedReplay, isStopped, timeText } from './fmt.js';
import { GraphView } from './graph.js';
import { attachMascot, spriteSvg } from './mascot.js';
import { Jumper } from './treejumper.js';
import { icon } from './icons.js';
import { MapModel } from './model.js';
import { Off, motion, run as everyFrame, still } from './motion.js';
import { D } from './palette.js';
import { Panel } from './panel.js';
import { Settings, renderSettings } from './settings.js';
import { Stats } from './stats.js';
import { TerminalView } from './term.js';
import { TreeView } from './tree.js';
import { treeHelp } from './treehelp.js';
import { inRows } from './view.js';

const $ = (id) => document.getElementById(id);
const model = new MapModel();
const settings = new Settings();
document.body.classList.toggle('tree', !inRows);
const TERMINAL = new Set(['complete', 'escalated', 'stuck', 'provider_failure', 'exited']);
const STAGES = ['Coding', 'Review', 'Adversary', 'Follow-up', 'Done'];
const STAGES_MS = 300;        // for the stages to glide to a new place in the header (a fast replay shortens it)
const STAGES_HOLD = 500;      // for a shorter sentence to stand before the stages close up to it
const state = { connected: false, sel: null, pop: null, legend: false, settings: false };
const stepperSeat = seat();   // where the stages stand in the header, all together, and how far from it they still are
let seats = new Map();        // the same for each part of a stage, by its element
let stagesAt = 0;             // the time the stages were last moved for
let stagesBack = 0;           // how far left of their place the stages wait until a shorter sentence has stood
let stagesTimer = 0;          // the timer of that wait
let stagesPlaced = false;     // whether the stages' places are known since they last came to rest
let graph, term, panel, source = null, refreshSettings = null, mascot = null, stats = null;
let wrote = false;            // the header's words changed while it was written

async function api(path, options, seen) {
  const response = await fetch(path, Object.assign({ credentials: 'same-origin', cache: 'no-store' }, options || {}));
  if (response.status === 401) throw new Error('unauthorized');
  if (!response.ok) throw new Error('HTTP ' + response.status);
  if (seen) seen.headers = response.headers;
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
  history.replaceState(null, '', location.pathname + (inRows ? '?view=rows' : ''));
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
  source.onopen = () => { window.clearTimeout(lostTimer); lostTimer = 0; if (state.lost === 'lost') connLost(''); };
  // EventSource tries again by itself (with Last-Event-ID) while the server is away; a server that refuses this page (it
  // was restarted: the page's session is gone) closes the stream for good, so the page asks once what happened
  source.onerror = () => {
    if (source.readyState === EventSource.CLOSED) { checkLink(); return; }
    if (!lostTimer) lostTimer = window.setTimeout(() => { lostTimer = 0; if (source.readyState !== EventSource.OPEN) connLost('lost'); }, LOST_AFTER);
  };
}

// ---- the connection: a server gone, or restarted under an open page, is said plainly ------------------------------
const LOST_AFTER = 4000;  // ms without the stream before the page says the connection is lost
let lostTimer = 0;

function checkLink() {
  fetch('/api/node/-', { credentials: 'same-origin', cache: 'no-store' }).then((response) => {
    if (response.status === 401) { connLost('invalid'); return; }
    connLost('lost');
    window.setTimeout(connectStream, 3000);  // the session holds: the stream is opened again
  }).catch(() => { connLost('lost'); window.setTimeout(checkLink, 3000); });
}

function connLost(kind) {
  if ((state.lost || '') === kind) return;
  state.lost = kind;
  let bar = document.getElementById('connBar');
  if (kind && !bar) {
    bar = document.createElement('div');
    bar.id = 'connBar'; bar.className = 'connBar'; bar.setAttribute('role', 'alert');
    $('graphArea').appendChild(bar);
  }
  if (bar && !kind) bar.remove();
  else if (bar) {
    bar.textContent = kind === 'invalid'
      ? 'This page’s link is no longer valid: its map server was restarted. Open the new link the server printed.'
      : 'The connection to the map server is lost: the map stopped at its last update. Trying again…';
  }
  if (mascot) mascot.ask.label();  // the mascot's button says so too
  renderHeader();
  onModel();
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
  return state.connected && !state.lost && !run.ended && !TERMINAL.has(run.status) && run.alive !== false && !(run.replay && run.replay.finished)
    && !isPausedReplay(run);
}

function statusView() {
  const run = model.run;
  const gray = '#9AA3B2';
  if (state.lost) return { text: state.lost === 'invalid' ? 'Link no longer valid' : 'Connection lost', color: '#F28B82' };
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
// The header writes a text or a hint only when it changed: one that says the same asks the browser for nothing.
function put(node, text) {
  if (node.textContent === text) return;
  node.textContent = text;
  wrote = true;
}
function hint(node, text) { if (node.title !== text) node.title = text; }

// The stages stand between the task and the sentence about now, so a longer or a shorter sentence moves them
// all, and a stage that gets wider or narrower (its name in bold, "returned 1×") moves the ones on its left.
// They glide to their new places instead of jumping: all together by how far their right end went, over
// whatever is in their way meanwhile (`.stepper.moving` in style.css), and each part by how far it went from
// that end. A change that comes mid-way goes on from where they are. To the left they go at once, for a longer
// sentence needs the room. To the right they go only when the room has stood free for a moment: a sentence
// that is there for one moment only (what a run says between two steps) moves nothing.
function seat() { return { off: new Off(), at: null, shown: '', x: 0 }; }

// Places are where the layout alone puts a thing, to a part of a pixel: where it is drawn, less the shift it
// wears meanwhile. So what waits stands exactly where it stood.
function placeStages() {
  stagesPlaced = true;
  const box = $('stepper');
  const shown = !!box.offsetParent;
  const end = shown ? box.getBoundingClientRect().right : 0;
  const now = performance.now();
  const dur = still() ? 0 : STAGES_MS * graph.pace();
  glideStages(shown ? end - stepperSeat.x : null, now, dur);
  const next = new Map();
  for (const part of box.querySelectorAll('.stepLine, .stepDot, .stepLabel, .stepNote')) {
    const its = seats.get(part) || seat();
    glide(its, shown && part.offsetParent ? part.getBoundingClientRect().left - its.x - end : null, now, dur);
    next.set(part, its);
  }
  seats = next;
  if (moveStages(now)) everyFrame(moveStages);
}

// To another place, from the one before when that is known and far enough away to be seen going.
function glide(its, at, now, dur) {
  if (dur && at != null && its.at != null && Math.abs(its.at - at) >= 2) its.off.push(now, its.at - at, dur);
  its.at = at;
}

// All the stages to another place. While the run can still say something else, a way to the right waits (unless
// they are on their way there already), and a way to the left is first taken from the way that waits.
function glideStages(at, now, dur) {
  const its = stepperSeat;
  const known = !!dur && at != null && its.at != null;
  let left = known && Math.abs(its.at - at) >= 2 ? its.at - at : 0;
  its.at = at;
  const waits = known && runCanMove();
  if (left < 0 && waits && !(its.off.on && its.off.at(now) < 0)) { stagesBack -= left; left = 0; }
  else if (left > 0 && stagesBack) {
    const some = Math.min(stagesBack, left);
    stagesBack = stagesBack - some < 0.05 ? 0 : stagesBack - some;
    left -= some;
  }
  if (stagesBack && !waits) { if (known) left -= stagesBack; stagesBack = 0; }
  if (left) its.off.push(now, left, dur);
  // the wait is as long at every speed of a replay, whose clock comes in the same steps
  if (stagesBack && !stagesTimer) stagesTimer = setTimeout(closeStages, STAGES_HOLD * Math.max(1, graph.pace()));
  else if (!stagesBack && stagesTimer) { clearTimeout(stagesTimer); stagesTimer = 0; }
}

// The room has stood free for a moment: the stages close up.
function closeStages() {
  stagesTimer = 0;
  const now = performance.now();
  if (stagesBack && !still()) stepperSeat.off.push(now, -stagesBack, STAGES_MS * graph.pace());
  stagesBack = 0;
  if (moveStages(now)) everyFrame(moveStages);
}

// A frame's own time can lie a little before the time of a change made just before the frame: the stages never
// go back for it. While they only wait, no frame is asked for.
function moveStages(now) {
  if (now < stagesAt) now = stagesAt;
  stagesAt = now;
  const box = $('stepper');
  let on = shift(box, stepperSeat, now, stagesBack);
  box.classList.toggle('moving', on || stagesBack > 0);
  for (const [part, its] of seats) if (shift(part, its, now, 0)) on = true;
  return on;
}

// A place on the way is written to a tenth of a pixel, cut toward the place it goes to: so the first frame of a glide
// stands where the stages stood or a little on their way, never behind it (to the nearest tenth, an offset of
// 122.78 px is written as 122.8 and draws them 0.02 px back first). Held back, they stand exactly where they stood.
function shift(node, its, now, back) {
  const x = Math.trunc(its.off.at(now) * 10) / 10 - back;
  const text = x ? 'translateX(' + x + 'px)' : '';
  if (text !== its.shown) { its.shown = text; its.x = x; node.style.transform = text; }
  return its.off.on;
}

// The stages at their places at once, and what the header says next does not move them: another run, another
// moment of it.
function restStages() {
  if (stagesTimer) { clearTimeout(stagesTimer); stagesTimer = 0; }
  stagesBack = 0;
  stepperSeat.off.snap();
  for (const its of seats.values()) its.off.snap();
  moveStages(0);
  stepperSeat.at = null;
  seats = new Map();
  stagesPlaced = false;
}

// The stages at their places at once, where they then stand: the window has another size, the tab was hidden or
// is seen again. What the header says next moves them from there.
function standStages() {
  restStages();
  placeStages();
}

function stagesMove() { return stagesBack > 0 || stepperSeat.off.on || [...seats.values()].some((its) => its.off.on); }

function projectLine() {
  const run = model.run;
  const coder = model.agents.get('coder');
  const parts = [run.project || '', coder && coder.engine ? coder.engine : '', run.version ? 'Bello ' + run.version : '',
    run.replay ? 'replay' : (run.live === false || TERMINAL.has(run.status) ? 'recorded run' : 'live')];
  return parts.filter(Boolean).join(' · ');
}

// The stages. Each keeps its element, so a stage that begins or ends changes in place: its colours by the
// transitions in style.css, and what stands in its dot comes in with a fade. The first drawing, another run
// and a tab nobody sees show the state at once.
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
  // the stage that goes on pulses only while the run can move: a paused replay or a stopped run stands still
  const live = runCanMove();
  const names = stages.join(',');
  const key = names + '|' + current + '|' + reached + '|' + returns + '|' + ended + '|' + live;
  const box = $('stepper');
  // the stages as they are drawn are the state that the next change goes on from
  if (box.dataset.key === key) { state.stages = names; return; }
  box.dataset.key = key;
  wrote = true;
  const kept = state.stages === names && !still();
  const items = kept ? [...box.children] : stages.map((stage, i) => {
    const item = el('li', { class: 'step', 'data-stage': stage });
    if (i > 0) item.appendChild(el('span', { class: 'stepLine', 'aria-hidden': 'true' }));
    item.append(el('span', { class: 'stepDot', 'aria-hidden': 'true' }), el('span', { class: 'stepLabel', text: stage }));
    return item;
  });
  stages.forEach((stage, i) => {
    const item = items[i];
    const isCur = stage === current && !ended && stage !== 'Done';
    const done = !isCur && (i <= reached || (ended && stage === 'Done'));
    const cls = 'step' + (isCur ? ' cur' : '') + (done ? ' done' : '');
    const dot = item.querySelector('.stepDot');
    if (item.className !== cls) {
      item.className = cls;
      if (isCur) item.setAttribute('aria-current', 'step'); else item.removeAttribute('aria-current');
      const inside = done ? icon('ok', 10) : (isCur ? el('span', { class: 'stepCore' }) : null);
      if (inside && kept) inside.classList.add('in');
      dot.replaceChildren(...(inside ? [inside] : []));
    }
    const pulse = dot.querySelector('.stepPulse');
    if (isCur && live && !pulse) dot.appendChild(el('span', { class: 'stepPulse' }));
    else if (pulse && !(isCur && live)) pulse.remove();
    const line = item.querySelector('.stepLine');
    if (line) line.classList.toggle('on', i <= reached);
    const text = stage === 'Review' && returns ? 'returned ' + returns + '×' : '';
    let note = item.querySelector('.stepNote');
    if (text && !note) note = item.appendChild(el('span', { class: 'stepNote' + (kept ? ' in' : '') }));
    if (note && !text) note.remove();
    else if (note) put(note, text);
  });
  if (!kept) { box.replaceChildren(...items); state.stages = names; }
}

// The sentence about now is never cut: a short one stands on one line, any other on two, as wide as that takes.
function fitNow(text) {
  const node = $('nowText');
  if (node.dataset.fit === text || !node.offsetParent) return;
  node.dataset.fit = text;
  node.style.maxWidth = node.style.width = '';
  if (!text) return;
  for (let w = 160; node.scrollHeight > 36 && w < 460; w += 20) node.style.maxWidth = w + 'px';
  const words = document.createRange();
  words.selectNodeContents(node);
  node.style.width = Math.ceil(words.getBoundingClientRect().width) + 1 + 'px';
}

// The line under the title says what there is room for, part by part, and never half a word.
function fitLine() {
  const node = $('projectLine'), parts = projectLine().split(' · '), key = parts.join() + '|' + $('titleBox').offsetWidth;
  if (node.dataset.fit === key) return;
  node.dataset.fit = key;
  for (let n = parts.length; n > 0; n--) { node.textContent = parts.slice(0, n).join(' · '); if (node.scrollWidth <= node.clientWidth) break; }
  hint(node, parts.join(' · '));
}

function renderHeader() {
  const run = model.run;
  const short = model.taskTitle();
  wrote = false;
  const task = $('taskTitle');
  put(task, short || (run.started ? 'Task' : (state.connected ? 'Waiting for the run to start…' : task.textContent)));
  if (task.disabled !== !model.rootId()) task.disabled = !model.rootId();
  hint(task, 'The task and this run\'s settings' + (run.task && short !== run.task ? ': ' + run.task : ''));
  if (inRows) put($('projectLine'), projectLine());
  const pageTitle = (short ? short + ' · ' : '') + (inRows ? 'Bello run graph' : 'Bello run map');
  if (state.pageTitle !== pageTitle) { state.pageTitle = pageTitle; document.title = pageTitle; }
  renderStepper();
  const sentence = nowSentence();
  put($('nowText'), sentence);
  hint($('nowText'), sentence);
  if (!inRows) fitNow(sentence);
  const view = statusView();
  put($('statusText'), view.text);
  const status = $('status');
  if (state.statusColor !== view.color) {
    state.statusColor = view.color;
    status.style.color = view.color;
    status.style.background = hexA(view.color, 0.12);
    $('statusDot').style.background = view.color;
  }
  status.classList.toggle('live', !!view.live);  // (festive.css dresses a run that goes on)
  hint(status, view.title || '');
  $('statusDot').classList.toggle('blink', !!view.live && !isStopped(run) && !isPausedReplay(run));
  put($('statusLive'), view.text);
  const started = run.started;
  put($('runClock'), started != null ? clock((TERMINAL.has(run.status) && run.ended ? run.ended : nowSeconds()) - started) : '');
  if (!inRows) fitLine();
  if (wrote || !stagesPlaced) placeStages();
}

// The header's clock goes on by itself only while a live run does: a replay says its time with every update,
// and a run that cannot move has nothing new to say, so the page then asks for nothing at all.
function watchClock() {
  const on = runCanMove() && !model.run.replay;
  if (on && !state.ticker) state.ticker = setInterval(() => { renderHeader(); renderReplay(); if (stats) stats.tick(false); }, 1000);
  else if (!on && state.ticker) { clearInterval(state.ticker); state.ticker = 0; }
}

// ---- popovers: settings, the legend ---------------------------------------------------------
function placeRail(pop, anchor) {
  if (!inRows && pop.id === 'legend') return;      // (it stands in the middle of the map: tree.css)
  const rect = anchor.getBoundingClientRect(), edge = inRows ? 8 : 24;
  pop.style.left = ''; pop.style.top = ''; pop.style.right = ''; pop.style.bottom = '';
  const phone = window.innerWidth <= 640, bottom = phone ? window.innerHeight - rect.top + 8 : Math.max(edge, window.innerHeight - rect.bottom);
  pop.style.setProperty('--bottom', bottom + 'px');
  pop.style.bottom = bottom + 'px';
  if (phone) pop.style.left = pop.style.right = edge + 'px';
  else pop.style.left = (rect.right + 8) + 'px';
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

// A small drawing for the legend, built like the graph (SVG through DOM calls).
function sample(draw) {
  const NS = 'http://www.w3.org/2000/svg';
  const svgEl = document.createElementNS(NS, 'svg');
  svgEl.setAttribute('width', '56'); svgEl.setAttribute('height', '20'); svgEl.setAttribute('viewBox', '0 0 56 20');
  const add = (tag, attrs) => {
    const node = document.createElementNS(NS, tag);
    for (const key of Object.keys(attrs)) node.setAttribute(key, attrs[key]);
    svgEl.appendChild(node);
    return node;
  };
  draw(add);
  return svgEl;
}
const sampleLine = (color, dashed) => sample((add) => add('path', Object.assign({ d: 'M4 10H52', stroke: color, 'stroke-width': dashed ? '1.5' : '2', fill: 'none' },
  dashed ? { 'stroke-dasharray': '4 3.5', 'stroke-opacity': '.55' } : { 'stroke-linecap': 'round' })));
const sampleLink = () => sample((add) => add('path', { d: 'M8 3V11Q8 17 14 17H50', stroke: D.worker, 'stroke-width': '1.6', fill: 'none' }));
const sampleWords = (text, cls) => el('span', { class: cls, text });

// A key step: a ring in the row's or the outcome's colour with an icon inside (graph.js drawNode, isMilestone).
const sampleKey = (color, name, { dashed = false, hollow = false, end = false, line = null } = {}) => sample((add) => {
  if (line) add('path', { d: 'M2 10H54', stroke: line, 'stroke-width': '2', fill: 'none' });
  add('circle', Object.assign({ cx: '28', cy: '10', r: end ? '9' : '8', fill: D.bg, stroke: color, 'stroke-width': end ? '2.4' : '2' },
    dashed ? { 'stroke-dasharray': '3.2 2.4' } : {}));
  if (!hollow) {
    const glyph = icon(name, end ? 13 : 12);
    glyph.setAttribute('x', end ? '21.5' : '22'); glyph.setAttribute('y', end ? '3.5' : '4'); glyph.setAttribute('color', color); glyph.style.color = color;
    add('g', {}).appendChild(glyph);
  }
});
const sampleSmall = (color, { filled = false, line = D.worker } = {}) => sample((add) => {
  add('path', { d: 'M2 10H54', stroke: line, 'stroke-width': '2', fill: 'none' });
  add('circle', { cx: '28', cy: '10', r: filled ? '4' : '5', fill: filled ? color : D.bg, stroke: color, 'stroke-width': '2' });
});
const sampleCompress = () => sample((add) => {
  add('path', { d: 'M2 10H54', stroke: D.worker, 'stroke-width': '2', fill: 'none' });
  add('circle', { cx: '28', cy: '10', r: '7', fill: D.bg });
  const glyph = icon('nnfc', 12); glyph.setAttribute('x', '22'); glyph.setAttribute('y', '4'); glyph.style.color = D.muted;
  add('g', {}).appendChild(glyph);
});
const sampleActivity = (n) => sample((add) => {
  add('path', { d: 'M2 10H54', stroke: D.reviewer, 'stroke-width': '2', fill: 'none' });
  add('rect', { x: '12', y: '5', width: '16', height: '10', rx: '5', fill: D.bg, stroke: D.reviewer, 'stroke-opacity': '.6', 'stroke-width': '1' });
  for (const x of [16.5, 20, 23.5]) add('circle', { cx: String(x), cy: '10', r: '1.5', fill: D.reviewer });
  add('rect', { x: '30', y: '3', width: '14', height: '14', fill: D.bg });
  const t = add('text', { x: '31', y: '14', 'font-size': '10.5', fill: D.muted }); t.textContent = String(n);
});
const sampleLinkDown = () => sample((add) => add('path', { d: 'M8 17V9Q8 3 14 3H50', stroke: D.reviewer, 'stroke-width': '1.6', fill: 'none' }));
const sampleDashedLink = () => sample((add) => add('path', { d: 'M8 17V9Q8 3 14 3H50', stroke: D.link, 'stroke-width': '1.5', 'stroke-dasharray': '2.5 3', fill: 'none' }));
const sampleRuler = () => sample((add) => { const t = add('text', { x: '6', y: '14', 'font-size': '10.5', fill: D.dim, 'font-family': 'ui-monospace, monospace' }); t.textContent = '01:28'; });
const sampleSel = () => sample((add) => {
  add('circle', { cx: '28', cy: '10', r: '5', fill: D.bg, stroke: D.worker, 'stroke-width': '2' });
  add('circle', { cx: '28', cy: '10', r: '8.5', fill: 'none', stroke: '#FFFFFF', 'stroke-width': '1.6' });
});
const sampleNowNext = () => sample((add) => {
  add('path', { d: 'M12 1V19', stroke: D.worker, 'stroke-opacity': '.6', 'stroke-width': '1', fill: 'none' });
  const t = add('text', { x: '16', y: '13', 'font-size': '9.5', fill: D.muted }); t.textContent = 'next: …';
});
const sampleMascot = () => { const svg = spriteSvg('sit', 1.6, 1); svg.classList.add('legendMascot'); return svg; };
const legendGroup = (title, ...rows) => el('section', { class: 'legendGroup' }, el('h3', { class: 'legendGroupTitle', text: title }), ...rows);

// The legend: every mark the graph draws, grouped by kind, each drawn with the graph's own shapes and icons.
function buildLegend() {
  if (!inRows) {
    const close = el('button', { type: 'button', class: 'closeBtn small', 'aria-label': 'Close', onclick: () => toggleLegend(false) }, icon('close', 14));
    return treeHelp({ story: graph.story, close });
  }
  return el('div', { class: 'legendCard' },
    el('div', { class: 'legendHead' }, el('h2', { class: 'legendTitle', text: 'How to read the graph' }),
      el('button', { type: 'button', class: 'closeBtn small', 'aria-label': 'Close', onclick: () => toggleLegend(false) }, icon('close', 14))),
    el('p', { class: 'legendText', text: 'One row per agent, its steps left to right in the order they happened (evenly spaced, not to scale). '
      + 'Big rings are the steps that tell the story; small dots are everything else. Hover a step to read it, click it to open it.' }),
    el('div', { class: 'legendCols' },
      el('div', { class: 'legendCol' },
        legendGroup('Rows and lines',
          legendRow(sampleLine(D.worker), 'Blue line: the coder or one of its subagents is working'),
          legendRow(sampleLine(D.reviewer), 'Grey line: a reviewer is working (completion review, adversary, findings checker)'),
          legendRow(sampleLine(D.warn), 'Amber: Bello itself, supervising'),
          legendRow(sampleLine(D.worker, true), 'Dashed: waiting (for subagents, for commands, for the reviews)'),
          legendRow(sampleWords('Subagent 1', 'gHeadTag'), 'A helper the coder started; its row sits under the coder')),
        legendGroup('Key steps: a big ring with a sign inside',
          legendRow(sampleKey(D.worker, 'task'), 'The task: where the run starts'),
          legendRow(sampleKey(D.worker, 'spawn'), 'The coder splits the work between subagents'),
          legendRow(sampleKey(D.worker, 'ready'), 'Flag: the coder says the work is ready, and the reviews start'),
          legendRow(sampleKey(D.muted, 'batch'), 'Stack: several commands ran at the same time (Smart Execution)'),
          legendRow(sampleKey(D.ok, 'review'), 'Shield: the completion review. Green: accepted; red: sent back'),
          legendRow(sampleKey(D.ok, 'attack'), 'Crosshair: the adversary tried to break the work. Green: found nothing'),
          legendRow(sampleKey(D.ok, 'funnel'), 'Funnel: the findings checker kept only what it could confirm'),
          legendRow(sampleKey(D.reviewer, '', { hollow: true }), 'An empty ring: this check is still running'),
          legendRow(sampleKey(D.warn, 'bolt'), 'Lightning: Bello stepped in to steer the coder'),
          legendRow(sampleKey(D.warn, 'restart'), 'Arrow round: Bello restarted the coder with a fresh memory'),
          legendRow(sampleKey(D.warn, 'revision'), 'Branch: Bello started a revision of the work'),
          legendRow(sampleKey(D.warn, 'skip', { dashed: true }), 'Dashed amber: a review that did not happen (no budget left)'))),
      el('div', { class: 'legendCol' },
        legendGroup('Small steps',
          legendRow(sampleSmall(D.worker), 'An ordinary step: a command, a message, a result handed back'),
          legendRow(sampleSmall(D.fail), 'Red ring: a command that failed, or something went wrong'),
          legendRow(sampleSmall(D.warn, { line: D.warn }), 'Amber ring: Bello checked on the coder (a quick check, or it woke and changed nothing)'),
          legendRow(sampleSmall(D.ok, { line: D.warn }), 'Green ring on Bello\'s row: Bello finished, or copied the changes into the project'),
          legendRow(sampleSmall(D.ok, { filled: true }), 'Filled dot: a test run. Green: all pass'),
          legendRow(sampleSmall(D.fail, { filled: true }), 'Red dot: some tests fail'),
          legendRow(sampleActivity(12), 'Three dots and a number: many small actions of one agent as one mark'),
          legendRow(sampleCompress(), 'Arrows inward: Bello compressed this agent\'s memory so it could keep going')),
        legendGroup('Links between rows',
          legendRow(sampleLink(), 'Something passes to another agent: work to a subagent, a result back'),
          legendRow(sampleLinkDown(), 'Grey link up: the work goes to a reviewer, the verdict comes back'),
          legendRow(sampleDashedLink(), 'Dashed link: to or from a review that did not happen')),
        legendGroup('Now and the end',
          legendRow(sampleNowNext(), 'Now (while the run goes); "next:" says which stage comes next'),
          legendRow(sampleKey(D.ok, 'ok', { end: true }), 'The end. Green check: the run completed'),
          legendRow(sampleKey(D.warn, 'alert', { end: true }), 'Amber end: handed to a person'),
          legendRow(sampleKey(D.fail, 'error', { end: true }), 'Red end: stuck or failed'),
          legendRow(sampleKey(D.muted, 'stop', { end: true }), 'Grey square: stopped before an outcome')),
        legendGroup('The mascot',
          legendRow(sampleMascot(), 'Bello, the supervisor: it roams the graph while the run goes on, goes to each step Bello itself takes (a review, the adversary, the checker, a step-in, the end) and naps when the run ends or the replay pauses')),
        legendGroup('Words and marks',
          legendRow(sampleRuler(), 'Times on top and under captions: minutes since the start'),
          legendRow(sampleWords('Ready', 'legendCapStrong'), 'Bold words: a key step; plain words: another step worth reading'),
          legendRow(sampleSel(), 'White ring: the step you opened')))));
}

// The savings panel (stats.js) lies over the graph from `left` on to the right, or is gone (null). With Follow on, now
// stays left of it, and so does the end of a run that is over; a view the person moved themselves stays where it is.
// The docked answer of "ask the mascot" does the same for itself, so nothing is done while one is open.
function coverGraph(left) {
  const box = graph.scroll, geo = graph.geo;
  if (!box || !geo || (mascot && mascot.ask && mascot.ask.open && mascot.ask.open.docked)) return;
  const covered = left == null ? 0 : Math.max(0, box.getBoundingClientRect().left + box.clientLeft + box.clientWidth - left);
  const end = covered && graph.follow && !graph.fit && !geo.now ? graph.headWidth() + geo.contentRight - (box.clientWidth - covered) : 0;
  graph.setCover(covered, end);
  if (graph.follow && !graph.fit) graph.followNow(still());
  if (!covered) graph.trimRoom();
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
    legend.scrollTop = 0;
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
  const named = inRows ? ' subagent name' : ' helper name', counts = [steps ? steps + (steps === 1 ? ' step' : ' steps') : '', names ? names + named + (names === 1 ? '' : 's') : '']
    .filter(Boolean).join(' and ');
  if (info.state === 'failed' && !steps && !names && !narr.task) {
    return 'The describer stopped without descriptions: ' + (info.reason || 'an error') + (inRows ? '. The graph' : '. The tree') + ' shows Bello\'s own titles.';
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

// The New Year mood is made for the view in rows: the tree has none for now.
function holiday() { return inRows ? settings.get('holiday') : 'off'; }

function graphSettings() {
  return { captions: settings.get('captions'), winter: !inRows && settings.get('winter') };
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
  if (state.sel && (narrated || timed || state.sel.kind === 'mark')) panel.render(true);
  if (term.query) term.setQuery(term.query);
  if (narrated) renderHeader();
  if (mascot) mascot.setShow(settings.get('mascot'));
  if (mascot && mascot.holiday) mascot.holiday.set(holiday());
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
  if (pos && replay.start) put(pos, clock((replay.t || replay.start) - replay.start) + ' / ' + clock(replay.end - replay.start));
}

// ---- selection -------------------------------------------------------------------------------------
const phone = () => window.matchMedia('(max-width: 640px)').matches;
const behindPanel = () => [$('rail'), $('top'), document.querySelector('#work > .mapCol')];

function syncSelection() {
  const sel = state.sel;
  const id = sel && sel.kind === 'node' ? sel.id : '';
  // The graph rings the step that stands for the selection: the row's step, or the mark itself.
  graph.select(id ? graph.nodeForRow(id) || '' : (sel && sel.kind === 'mark' ? sel.id : ''));
  term.selected = id;
  term.owned = id ? graph.nodeForRow(id) || '' : (sel && sel.kind === 'mark' ? sel.id : '');
  term.schedule();
}

// A docked answer of "ask the mascot" keeps clear of what it is about also where the panel comes or goes over the graph
// (a narrow window: the graph keeps its size, so no new layout tells it), after the graph's next drawing.
const askKeeps = () => { if (mascot) requestAnimationFrame(() => mascot.ask.keepClear()); };

function openPanel() {
  const panelEl = $('panel');
  state.panelAt = performance.now();  // (Esc closes the one opened last: this or the mascot's answer, closeTopmost)
  if (panelEl.hidden) {
    panelEl.hidden = false;
    $('app').classList.add('panelOpen');
    graph.schedule(false);
    askKeeps();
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
    // A terminal line or a link: bring its step into view.
    const node = graph.nodeForRow(id);
    if (node) requestAnimationFrame(() => graph.reveal(node));
  }
  if (opts.from !== 'term') term.reveal(id);
}

// A click on the graph: a step opens its row's details; an activity mark (no row of its own) opens its list.
function selectStep(step, opts) {
  if (step.row) select('node', step.row, opts);
  else select('mark', step.id, opts);
}

// The details that a person closes fade away over what takes their place: the panel itself is closed at once,
// and a copy of its box with what it showed, which nobody can reach or hear, goes in its stead.
function fadePanelOut() {
  const panelEl = $('panel');
  if (panelEl.hidden || still()) return;
  const box = panelEl.getBoundingClientRect();
  const top = panelEl.scrollTop;
  const ghost = el('div', { class: 'panel ghost', 'aria-hidden': 'true' });
  ghost.inert = true;
  for (const side of ['left', 'top', 'width', 'height']) ghost.style[side] = box[side] + 'px';
  ghost.append(...panelEl.childNodes);
  document.body.appendChild(ghost);
  ghost.scrollTop = top;
  ghost.addEventListener('animationend', (event) => { if (event.target === ghost) ghost.remove(); });
  setTimeout(() => ghost.remove(), 400);
}

// `restore: false` is a close that nobody asked for (the run starts again, the subject is gone): at once, and
// the keyboard stays where it is.
function closePanel({ restore = true } = {}) {
  const sel = state.sel;
  if (!sel) return false;
  state.sel = null;
  if (restore) fadePanelOut();
  $('panel').hidden = true;
  $('app').classList.remove('panelOpen');
  for (const node of behindPanel()) node.inert = false;
  panel.close();
  syncSelection();
  graph.schedule(false);
  askKeeps();
  if (!restore) return true;
  let where = sel.opener && sel.opener.isConnected && !sel.opener.closest('.panel') ? sel.opener : null;
  if (!where && (sel.kind === 'node' || sel.kind === 'mark')) {
    const step = sel.kind === 'mark' ? sel.id : graph.nodeForRow(sel.id) || '';
    where = sel.from === 'term' && sel.kind === 'node' ? $('termInner').querySelector('.tl[data-id="' + CSS.escape(sel.id) + '"]')
      : document.querySelector('#gSvg [data-step="' + CSS.escape(step) + '"]');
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
  if (stats && stats.escape()) return true;  // the stats page, or the card under the badge
  if (closePop()) return true;
  if (toggleSettings(false)) return true;
  if (toggleLegend(false)) return true;
  // the step panel and the mascot's answer or input line (mascot.js Ask), one at a time: the one opened last first
  const ask = mascot ? mascot.ask : null, askAt = ask ? ask.shownAt() : 0;
  if (askAt && (!state.sel || askAt > (state.panelAt || 0))) return ask.escape();
  if (closePanel()) return true;
  return !!ask && ask.escape();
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
    standStages();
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

// What the page shows is not a state to move from: what comes next is there at once.
function atOnce() {
  state.stages = '';
  restStages();
  term.invalidate();
  graph.snap();
}

function onModel(change) {
  if (change && change.reset) {
    // A new run or a replay restart: ids start again from n1, so nothing selected or cached still holds.
    closePanel({ restore: false });
    panel.cache.clear();
    graph.setFollow(true);
    state.viewChosen = false;
  }
  // Nothing moves until the run's first steps are shown (the server may still be reading when the page opens;
  // another run; a replay from its start), nor at another moment of the run than its clock could have come to.
  const leapt = graph.leapt();
  if (!state.viewChosen || leapt) atOnce();
  if (!state.viewChosen && state.connected && model.run.started != null && model.rows.length) {
    // The first real data: choose the first view now.
    state.viewChosen = true;
    initialView();
  }
  const sel = state.sel;
  if ((sel && sel.kind === 'node' && !model.hasNode(sel.id)) || (sel && sel.kind === 'agent' && !model.agents.has(sel.id))
      || (sel && sel.kind === 'mark' && graph.story && !graph.story.stepById.has(sel.id))) closePanel({ restore: false });
  renderHeader();
  renderReplay();
  watchClock();
  if (stats) stats.tick(true);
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

// The first view: a run that fits shows all of it; a wider one shows now (or its end), and Follow keeps it there.
function initialView() {
  graph.update(true);
  graph.render(true);
  graph.setFollow(true, { scroll: true });
}

// The page's fixed words, where the run is drawn as a tree.
function asTree() {
  for (const [id, name, text] of [['railMap', 'aria-label', 'Run map'], ['railMap', 'title', 'Run map'], ['railHelp', 'aria-label', 'How to read the tree'], ['railHelp', 'title', 'How to read the tree (?)'],
    ['legend', 'aria-label', 'How to read the tree'], ['graphArea', 'aria-label', 'Run map: the run as a tree, its steps left to right'], ['gCaps', 'aria-label', 'Words on the tree'],
    ['gControls', 'aria-label', 'Map view'], ['termSearch', 'aria-label', 'Filter the terminal and highlight matching steps on the tree']]) $(id).setAttribute(name, text);
  const [story, hover] = $('gCaps').querySelectorAll('[data-captions]');
  story.title = 'The steps that tell the story have words beside them';
  hover.title = 'No words on the tree: hover a step to read it, click it to open it';
}

async function boot() {
  const size = inRows ? 20 : 18;
  $('railMap').appendChild(icon(inRows ? 'graph' : 'share', size));
  $('railHelp').appendChild(icon('help', size));
  $('railSettings').appendChild(icon(inRows ? 'gear' : 'sliders', size));
  if (!inRows) { asTree(); if (typeof ResizeObserver !== 'undefined') new ResizeObserver(() => { if (state.connected) fitLine(); }).observe($('titleBox')); }
  $('gFollowIcon').appendChild(icon('follow', 14));
  $('termIcon').appendChild(icon('terminal', 14));
  $('latestBtn').prepend(icon('arrowDown', 13));
  // what has come in is drawn as if it had always been there
  const came = (event) => {
    event.target.classList.remove('in');
    if (!event.target.classList.length) event.target.removeAttribute('class');
  };
  for (const name of ['animationend', 'animationcancel']) $('stepper').addEventListener(name, came);
  // A tab nobody sees moves nothing; the same when the system asks for less motion.
  document.addEventListener('visibilitychange', standStages);
  if (typeof window.matchMedia === 'function') {
    const query = window.matchMedia('(prefers-reduced-motion: reduce)');
    if (query.addEventListener) query.addEventListener('change', standStages);
  }
  graph = new (inRows ? GraphView : TreeView)(model, {
    scroll: $('gScroll'), row: $('gRow'), heads: $('gHeads'), canvas: $('gCanvas'), svg: $('gSvg'), tip: $('gTip'),
    ctl: { follow: $('gFollow'), fit: $('gFit') }, caps: $('gCaps'),
  }, {
    onSelect: (step, opts) => selectStep(step, Object.assign({ from: 'graph' }, opts || {})),
    onAgent: (id) => select('agent', id, { from: 'lane' }),
    nowSeconds, moving: runCanMove, settings: graphSettings,
    speed: () => (model.run.replay && model.run.replay.playing ? model.run.replay.speed : 1),
    setCaptions: (mode) => settings.set('captions', mode),
    timeLabel: (sec) => timeText(model, (model.run.started != null ? model.run.started : 0) + sec),
  });
  mascot = attachMascot(graph, settings.get('mascot'), inRows ? undefined : Jumper);
  mascot.holiday.set(holiday());
  term = new TerminalView(model, {
    root: $('term'), body: $('termBody'), inner: $('termInner'), search: $('termSearch'),
    count: $('termCount'), latest: $('latestBtn'), size: $('termSize'), empty: $('termEmpty'),
  }, {
    onSelect: (id, opts) => select('node', id, opts),
    onAgent: (id) => select('agent', id, { from: 'term' }),
    onQuery: (q) => graph.setMatches(q),
    onResize: () => { graph.schedule(false); requestAnimationFrame(() => onModel()); },
    standsFor: (id) => graph.nodeForRow(id),
    pace: () => graph.pace(),
    total: $('termTotal'),
    notes,
  });
  term.setState('normal');
  panel = new Panel(model, $('panel'), {
    onClose: () => closePanel(),
    onAgent: (id) => select('agent', id, { from: 'panel' }),
    onJump: (id) => jumpTo(id),
    fetchNode: (id) => api('/api/node/' + encodeURIComponent(id)),
    story: () => graph.story,
    timeLabel: (sec) => timeText(model, (model.run.started != null ? model.run.started : 0) + sec),
    fetchAgent: (id) => api('/api/agent/' + encodeURIComponent(id)),
    fetchWake: (offset) => api('/api/wake/' + encodeURIComponent(offset)),
  });
  $('railMap').addEventListener('click', () => { toggleSettings(false); toggleLegend(false); $('gScroll').focus({ preventScroll: true }); });
  $('railSettings').addEventListener('click', () => toggleSettings());
  $('railHelp').addEventListener('click', () => toggleLegend());
  // savings and checks (stats.js): the badge in the header, its card and the stats page
  stats = new Stats($('savedBtn'), {  // (its card lies over the graph's right side: the graph makes room for it)
    api: (path) => api(path),
    moving: runCanMove,
    mode: () => (model.run.replay ? 'replay' : (model.run.live === false || TERMINAL.has(model.run.status) ? 'recorded run' : 'live')),
    title: () => model.taskTitle() || '',
    behind: () => [$('app')],
    cover: (left) => coverGraph(left),
  });
  $('taskTitle').addEventListener('click', () => { const root = model.rootId(); if (root) select('node', root, { from: 'header' }); });
  settings.on(() => applySettings());
  wireKeys();
  applySettings();
  model.on(onModel);
  const seen = {};
  try {
    await openSession();
    const snapshot = await api('/api/map', null, seen);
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
    model, graph, term, panel, settings, select, closePanel, jumpTo, state, motion, stats,
    findNode: (text) => (model.rows.find((n) => (n.t || '').includes(text) || model.title(n).includes(text)) || {}).id,
    geometry: () => graph.geometry(),
    story: () => graph.story,
    settled: () => graph.settled() && term.settled() && !stagesMove() && (!mascot || mascot.settled()),
    mascot: () => mascot,
  };
  atOnce();
  onModel();
  graph.render(true);
  term.render();
  connectStream();
  stats.connect(seen.headers && seen.headers.get('X-Bello-Stats') === '1');
  // ask the mascot (mascot.js Ask), once the session is open, when the map server takes questions: a click on a step
  // the answer names opens it
  mascot.ask.connect(seen.headers && seen.headers.get('X-Bello-Asks') === '1', {
    get: (path) => api(path),
    post: (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Bello-CSRF': '1' }, body: JSON.stringify(body) }),
    select: (id) => select('node', id, { from: 'ask' }),
    lost: () => state.lost || '',
    title: (row) => term.titleOf(row),
  });
}

boot();
