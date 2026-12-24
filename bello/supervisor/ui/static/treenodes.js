// The steps of the tree view: how a step looks and how big it is. Every step sits in a knot of the wood (treeknots.js): a
// dark disc lit from above in its role's colour, a bright ring, and a sign that says what the agent did there: an eye (it
// read), a pencil (it wrote), a prompt (it ran a command), a tick on a filled disc (the tests pass), a red cross (they
// fail), an arrow back (something came back to the coder). Key steps are larger and keep the signs of the story: the task,
// the flag, the shield, the crosshair, the funnel, the end. Kept apart from the rest of the tree, so another look can take
// its place: treelayout.js asks only for sizeOf, tree.js for lookOf and drawStep. (The signs of the key steps: Lucide, ISC.)

import { Rng } from './treemath.js';
import { TREE } from './treepaint.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
export const SIZE = { small: 24, middle: 26, key: 34, end: 38 };   // px across
export const REACH = 30;                               // the pointer picks the nearest step within this many px

const KEY = new Set(['task', 'split', 'ready', 'verdict', 'intervene', 'restart', 'billing']);
const MIDDLE = new Set(['test', 'deliver', 'patch', 'finish', 'problem', 'escalate', 'decision', 'user', 'skip']);
const MUTED = '#4d8f70';                                // the ring of a review that was not held
export function sizeOf(step) { return step.kind === 'end' ? SIZE.end : KEY.has(step.kind) ? SIZE.key : MIDDLE.has(step.kind) || step.act === 'pass' || step.act === 'fail' ? SIZE.middle : SIZE.small; }

const ROLE_COLOR = { coder: TREE.coder, revision: TREE.coder, subagent: TREE.helper, completion: TREE.completion, adversary: TREE.adversary,
  checker: TREE.checker, runtime: TREE.amber, triage: TREE.amber, bello: '#c9d2dc' };
export function roleColor(role) { return ROLE_COLOR[role] || TREE.coder; }

// Signs of the small steps, on a square of 12.
const SMALL = {
  join: 'M1.8 2.6C6 2.6 5.6 6 10.2 6M1.8 9.4C6 9.4 5.6 6 10.2 6', write: 'M2.6 9.4L3.3 7.1L7.9 2.5L9.5 4.1L4.9 8.7z', read: 'M1.1 6C2.6 3.5 4.3 2.7 6 2.7S9.4 3.5 10.9 6C9.4 8.5 7.7 9.3 6 9.3S2.6 8.5 1.1 6zM6 4.7a1.3 1.3 0 1 0 .01 0z',
  run: 'M2.4 3L5.4 6L2.4 9M6.6 9.1H9.8', ok: 'M2.3 6.3L4.9 8.8L9.8 3.3', bad: 'M3.1 3.1L8.9 8.9M8.9 3.1L3.1 8.9', back: 'M9.7 9.4V7A2.4 2.4 0 0 0 7.3 4.6H2.8M5.2 2.1L2.6 4.6L5.2 7.1',
  talk: 'M2 2.6H10V8.2H6.2L3.7 10.2V8.2H2z', start: 'M4.3 2.9L9 6L4.3 9.1z', squeeze: 'M2.2 9.8L5 7M5 9.4V7H2.6M9.8 2.2L7 5M7 2.6V5H9.4', alert: 'M6 2.3V6.9M6 9.4V9.45', save: 'M6 2V7.4M3.7 5.3L6 7.6L8.3 5.3M2.6 9.9H9.4', dot: 'M6 5.4a.6.6 0 1 0 .01 0z',
};
// Signs of the key steps, on a square of 24.
const LARGE = {
  task: 'M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7ZM14 2v4a2 2 0 0 0 2 2h4M16 13H8M16 17H8M10 9H8', ready: 'M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1zM4 22v-7',
  review: 'M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1zM9 12l2 2 4-4',
  attack: 'M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0M22 12h-4M6 12H2M12 6V2M12 22v-4', funnel: 'M3 4h18l-7 8.5V19l-4 2v-8.5z', ok: 'M20 6 9 17l-5-5',
  bolt: 'M13 2L4 14h7l-1 8 9-12h-7z',
  restart: 'M1 4v6h6M3.5 15a9 9 0 1 0 2.1-9.4L1 10', revision: 'M4 6a2 2 0 1 0 4 0a2 2 0 1 0-4 0M4 18a2 2 0 1 0 4 0a2 2 0 1 0-4 0M16 8a2 2 0 1 0 4 0a2 2 0 1 0-4 0M6 8v8M18 10a6 6 0 0 1-6 6H8',
  billing: 'M2 7a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2zM2 10h20M6 15h4', alert: 'M12 4v10M12 19v.01', stop: 'M8 6h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2z', error: 'M18 6 6 18M6 6l12 12',
};

// Signs with a square of their own: [its size, the sign, how wide its lines are]. One line into three, and a shield that was
// never raised: a review that was not held.
const OWN = {
  split: [16, 'M2 8H5C8 8 7.6 3.4 11 3.4H13.6M5 8C8 8 7.6 12.6 11 12.6H13.6M5 8H13.6', 1.7],
  unheld: [24, 'M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1zM9 12h6', 2.5],
};

// What a step is drawn from: its size, the colour of its ring, its sign, how many actions it stands for (a small mark by
// the ring), and its state: full (a filled disc), open (a check that still runs).
// `tint`: the colour of what the step brings back ('fail': findings to fix, 'amber': the supervisor's words); `bad`: it
// failed; `quiet`: a check that came to no end.
export function lookOf(step, role, { tint = null, bad = false, quiet = false } = {}) {
  const k = step.kind, look = { size: sizeOf(step), color: roleColor(role), sign: 'dot', count: 0, full: false, open: false };
  const fails = step.color === 'fail';
  if (k === 'activity') { look.sign = { read: 'read', write: 'write', run: 'run', talk: 'talk', pass: 'ok', fail: 'bad' }[step.act] || 'dot'; look.full = step.act === 'pass'; look.count = step.count > 1 ? step.count : 0; }
  else if (k === 'test') { look.sign = fails ? 'bad' : 'ok'; look.full = !fails; }
  else if (k === 'command') look.sign = fails ? 'bad' : 'run';
  else if (k === 'batch') { look.sign = fails ? 'bad' : step.act || (step.minor ? 'read' : 'run'); look.count = (step.members || []).length; }
  else if (k === 'compress') { look.sign = 'squeeze'; look.count = step.count > 1 ? step.count : 0; }
  else if (k === 'merge') look.sign = 'join';
  else if (k === 'deliver') look.sign = 'back';
  else if (k === 'substart') look.sign = 'start';
  else if (k === 'escalate') look.sign = 'alert';
  else if (k === 'decision') look.sign = 'read';
  else if (k === 'user') look.sign = 'talk';
  else if (k === 'patch') look.sign = 'save';
  else if (k === 'finish') look.sign = 'ok';
  else if (k === 'problem') { look.sign = 'bad'; look.color = TREE.fail; }
  else if (k === 'verdict') {
    look.sign = { review: 'review', attack: 'attack', funnel: 'funnel' }[step.icon] || 'review';
    look.open = !!step.live;
    if (!step.live && (step.verdict === 'sent back' || bad)) look.color = TREE.fail;
  } else if (k === 'end') {
    look.sign = { ok: 'ok', done: 'ok', alert: 'alert', error: 'error', stop: 'stop' }[step.icon] || 'ok';
    look.color = { ok: TREE.white, fail: TREE.fail, warn: TREE.amber }[step.color] || '#9a9ea6';
  } else if (k === 'task') { look.sign = 'task'; look.color = TREE.white; }
  else if (k === 'ready' || k === 'split' || k === 'billing') { look.sign = k; if (k === 'billing') look.color = TREE.amber; }
  else if (k === 'skip') { look.sign = 'unheld'; look.color = MUTED; }
  else if (k === 'intervene') look.sign = 'bolt';
  else if (k === 'restart') { look.sign = step.icon === 'revision' ? 'revision' : 'restart'; look.color = TREE.amber; }
  if (look.size < SIZE.key && fails) look.color = TREE.fail;
  if (tint) look.color = tint === 'fail' ? TREE.fail : TREE.amber;
  if (bad && k !== 'verdict') look.color = TREE.fail;
  if (quiet) look.color = dim(look.color);
  return look;
}

// ---- drawing ----------------------------------------------------------------------------------------------------------------
function S(tag, attrs, parent) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const key of Object.keys(attrs)) if (attrs[key] != null) node.setAttribute(key, attrs[key]);
  if (parent) parent.appendChild(node);
  return node;
}
const f1 = (v) => (Math.round(v * 10) / 10).toString();
const channels = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
const dim = (hex) => '#' + channels(hex).map((v) => Math.round(10 + (v - 10) * 0.55).toString(16).padStart(2, '0')).join('');
const light = (hex, t) => '#' + channels(hex).map((v) => Math.round(v + (255 - v) * t).toString(16).padStart(2, '0')).join('');

// The light on a disc and the glow round it, one gradient for each colour and size, kept beside the page's drawing.
let defs = null;
const made = new Set();
function gradient(kind, color) {
  const id = 'tn-' + kind + color.slice(1);
  if (made.has(id)) return id;
  if (!defs) defs = S('defs', {}, S('svg', { class: 'tDefs', width: '0', height: '0', 'aria-hidden': 'true' }, document.body));
  made.add(id);
  const stops = { small: [[0, color, 0.34], [0.78, '#0a0e13', 1]], key: [[0, color, 0.30], [0.74, '#0a0d11', 1]], glow: [[0.5, color, 0.30], [0.7, color, 0.11], [1, color, 0]], halo: [[0.48, color, 0.24], [0.68, color, 0.09], [1, color, 0]] }[kind];
  const g = S('radialGradient', kind === 'small' || kind === 'key' ? { id, cx: '.5', cy: kind === 'small' ? '.3' : '.28', r: '.62' } : { id }, defs);
  for (const [at, c, a] of stops) S('stop', { offset: at, 'stop-color': c, 'stop-opacity': a }, g);
  return id;
}

// In winter a key step wears a cap of snow on its upper rim, each its own (`name`).
const CAP = (62 * Math.PI) / 180;    // it reaches this far round the step on each side
export function drawCap(g, look, name) {
  if (look.size < SIZE.key) return;
  const r = look.size / 2 - 0.6, rng = new Rng('cap' + name), up = [], low = [], n = 15;
  for (let i = 0; i <= n; i++) {
    const a = (2 * CAP * i) / n - CAP, q = 1 - Math.abs((2 * i) / n - 1) ** 2.2, h = q * (5.2 + rng.range(-1.1, 1.3)) + 0.2, sin = Math.sin(a), cos = -Math.cos(a);
    up.push([sin * (r + 0.6 * q + h * 0.55), cos * (r + 0.8) - h * 0.72]); low.push([sin * (r - 0.2 - q * rng.range(0.1, 1)), cos * (r - 0.2 - q * rng.range(0.1, 1))]);
  }
  const soft = (P) => P.slice(0, -1).map((p, i) => { const o = P[Math.max(0, i - 1)], q = P[i + 1], z = P[Math.min(P.length - 1, i + 2)]; return 'C' + [p[0] + (q[0] - o[0]) / 6, p[1] + (q[1] - o[1]) / 6, q[0] - (z[0] - p[0]) / 6, q[1] - (z[1] - p[1]) / 6, q[0], q[1]].map(f1).join(' '); }).join('');
  const to = (letter, p) => letter + f1(p[0]) + ' ' + f1(p[1]), shine = up.slice(2, -3).map(([x, y]) => [x * 0.93 - 0.5, y + 1.5]), cap = S('g', { class: 'tCap' }, g);
  S('path', { d: to('M', up[0]) + soft(up) + to('L', low[n]) + soft(low.slice().reverse()) + 'z', fill: `url(#${snow()})`, stroke: 'rgba(20,34,58,.55)', 'stroke-width': '.7' }, cap);
  S('path', { d: to('M', shine[0]) + soft(shine), fill: 'none', stroke: '#fff', 'stroke-width': '1.7', 'stroke-linecap': 'round' }, cap);
}
function snow() {
  if (made.has('snow')) return 'tn-snow';
  gradient('small', TREE.coder);                       // (so that there is a place for it)
  made.add('snow');
  const g = S('linearGradient', { id: 'tn-snow', x1: '.32', y1: '0', x2: '.62', y2: '1' }, defs);
  for (const [at, c] of [[0, '#ffffff'], [0.48, '#e6effb'], [1, '#8fa8cd']]) S('stop', { offset: at, 'stop-color': c }, g);
  return 'tn-snow';
}

// Draw a step into `g` around its place (0, 0).
export function drawStep(g, look) {
  const r = look.size / 2, key = look.size >= SIZE.key, c = look.color, ring = key ? 2.2 : 2;
  g.replaceChildren();
  S('circle', { class: 'tHalo', r: f1(key ? r * 2.05 : r * 1.9), fill: `url(#${gradient(key ? 'halo' : 'glow', c)})` }, g);
  if (key) S('circle', { r: f1(r + 2), fill: 'none', stroke: '#0a0d11', 'stroke-opacity': '.55', 'stroke-width': '4' }, g);
  S('circle', { r: f1(r - ring / 2), fill: '#0a0d11' }, g);
  S('circle', { class: 'tDisc', r: f1(r - ring / 2), fill: look.full ? c : `url(#${gradient(key ? 'key' : 'small', c)})`, stroke: key ? c : light(c, 0.12), 'stroke-width': ring }, g);
  const own = OWN[look.sign], size = key ? (look.size === SIZE.end ? 18 : 16) : own ? 15 : 13, box = own ? own[0] : key ? 24 : 12, scale = size / box;
  const loud = ['ok', 'bad', 'back', 'join', 'alert'].includes(look.sign);
  S('path', { class: 'tSign', d: own ? own[1] : (key ? LARGE : SMALL)[look.sign] || SMALL.dot, transform: `translate(${f1(-size / 2)} ${f1(-size / 2)}) scale(${scale.toFixed(3)})`, fill: 'none', stroke: look.full ? '#06202c' : key ? c : light(c, 0.62),
    'stroke-width': own ? own[2] : key ? '2.3' : loud ? '1.6' : '1.35', 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'stroke-opacity': look.open ? '.5' : null }, g);
  if (look.count > 1) {
    const text = look.count > 99 ? '99+' : String(look.count), w = 6.4 + 5.1 * text.length, mark = S('g', { class: 'tCount', transform: `translate(${f1(r * 0.80)} ${f1(-r * 0.86)})` }, g);
    S('rect', { x: f1(-w / 2), y: '-5.6', width: f1(w), height: '11.2', rx: '5.6', fill: '#0a0d11', stroke: light(c, 0.12), 'stroke-width': '1' }, mark);
    S('text', { y: '2.9', 'text-anchor': 'middle', 'font-size': '8.4', fill: light(c, 0.72) }, mark).textContent = text;
  }
}
