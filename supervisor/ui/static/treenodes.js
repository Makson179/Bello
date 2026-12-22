// The steps of the tree view: how a step looks and how big its place is. Kept apart from the rest of the tree, so another
// look can take its place: treelayout.js asks only for sizeOf, tree.js only for lookOf and drawStep.
//
// For now every step is a dark disc with a bright ring in its role's colour and a white sign in it: small ones 22 px,
// steps with a result 26 px, the key steps of the story 44 px, the end 50 px, each with a clear dark gap to the lines of
// the wood around it.

import { icon } from './icons.js';
import { TREE } from './treepaint.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
export const SIZE = { small: 22, mid: 26, key: 44, end: 50 };
export const GAP = 4;            // px of dark between a step's ring and the wood
export const REACH = 26;         // the pointer picks the nearest step within this many px

const KEY = new Set(['task', 'split', 'ready', 'verdict', 'intervene', 'skip', 'restart', 'billing']);
const MID = new Set(['test', 'batch', 'merge', 'deliver', 'escalate', 'decision', 'problem', 'user', 'finish']);

// The diameter of a step's disc in px. Its place on the tree is that and the gap around it.
export function sizeOf(step) {
  if (step.kind === 'end') return SIZE.end;
  if (KEY.has(step.kind)) return SIZE.key;
  return MID.has(step.kind) ? SIZE.mid : SIZE.small;
}

const ROLE_COLOR = { coder: TREE.coder, revision: TREE.coder, subagent: TREE.helper, completion: TREE.completion, adversary: TREE.adversary,
  checker: TREE.checker, runtime: TREE.amber, triage: TREE.amber, bello: TREE.white };
export function roleColor(role) { return ROLE_COLOR[role] || TREE.coder; }

const SIGN = { task: 'task', split: 'spawn', ready: 'ready', intervene: 'bolt', skip: 'skip', restart: 'restart', billing: 'billing', substart: 'spawned', merge: 'recv',
  deliver: 'recv', escalate: 'triage', decision: 'watch', problem: 'error', user: 'think', compress: 'nnfc', batch: 'batch', patch: 'write', finish: 'ok', command: 'exec' };

// What a step is drawn from: its size, the colour of its ring, its sign (or a short text in its place) and its state:
// open (a check that still runs: an empty ring), dashed (a check that did not happen), bad (it failed or was sent back).
// `tint`: the colour of what the step brings ('fail': findings to fix, 'amber': the supervisor's words).
export function lookOf(step, role, { tint = null, bad = false } = {}) {
  const look = { size: sizeOf(step), color: roleColor(role), sign: SIGN[step.kind] || step.icon || 'unknown', text: '', open: false, dashed: false, bad: false };
  const k = step.kind;
  if (k === 'verdict') {
    look.sign = step.icon;
    look.open = !!step.live;
    look.bad = !step.live && (step.verdict === 'sent back' || bad);
    if (look.bad) look.color = TREE.fail;
  } else if (k === 'end') {
    look.color = step.color === 'ok' ? TREE.white : step.color === 'fail' ? TREE.fail : step.color === 'warn' ? TREE.amber : '#9a9ea6';
    look.sign = step.icon && step.icon !== 'done' ? step.icon : 'ok';
  } else if (k === 'task') look.color = TREE.white;
  else if (k === 'test') { look.sign = step.color === 'fail' ? 'fail' : 'ok'; look.bad = step.color === 'fail'; }
  else if (k === 'command' || k === 'batch') look.bad = step.color === 'fail';
  else if (k === 'activity') { look.sign = ''; look.text = step.count > 99 ? '99+' : String(step.count || ''); }
  else if (k === 'skip') { look.dashed = true; look.color = TREE.amber; }
  else if (k === 'restart') { look.sign = step.icon === 'revision' ? 'revision' : 'restart'; look.color = TREE.amber; }
  else if (k === 'problem') { look.bad = true; look.color = TREE.fail; }
  else if (k === 'billing') look.color = TREE.amber;
  if (tint) look.color = tint === 'fail' ? TREE.fail : TREE.amber;
  return look;
}

export const sameLook = (a, b) => a.size === b.size && a.color === b.color && a.sign === b.sign && a.text === b.text && a.open === b.open && a.dashed === b.dashed && a.bad === b.bad;

function S(tag, attrs, parent) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const key of Object.keys(attrs)) if (attrs[key] != null) node.setAttribute(key, attrs[key]);
  if (parent) parent.appendChild(node);
  return node;
}

const f1 = (v) => (Math.round(v * 10) / 10).toString();

// Draw a step into `g` around its place (0, 0).
export function drawStep(g, look) {
  const r = look.size / 2, big = look.size >= 40;
  g.replaceChildren();
  S('circle', { class: 'tGap', r: f1(r + GAP), fill: TREE.bg, 'fill-opacity': big ? '.62' : '.86' }, g);
  if (big) S('circle', { class: 'tHalo', r: f1(r + 3.5), fill: 'none', stroke: look.color, 'stroke-opacity': '.36', 'stroke-width': '1' }, g);
  S('circle', { class: 'tDisc', r: f1(r - 1), fill: big ? '#101114' : '#0c0d10', stroke: look.color, 'stroke-width': big ? (look.size > 46 ? '2.6' : '2.2') : '2',
    'stroke-dasharray': look.dashed ? '5 4' : null }, g);
  if (look.open) { S('circle', { class: 'tWork', r: f1(r * 0.34), fill: look.color, 'fill-opacity': '.85' }, g); return; }
  if (look.text) {
    const t = S('text', { class: 'tCount', 'text-anchor': 'middle', y: '3.6', 'font-size': look.text.length > 2 ? '8.5' : '10.5', fill: '#fff' }, g);
    t.textContent = look.text;
    return;
  }
  const d = big ? Math.round(look.size * 0.44) : look.size >= 26 ? 14 : 12;
  const sign = icon(look.sign, d);
  sign.setAttribute('x', f1(-d / 2)); sign.setAttribute('y', f1(-d / 2));
  sign.setAttribute('stroke', look.bad && !big ? '#ff8d8d' : '#fff');
  sign.setAttribute('stroke-width', big ? '2' : look.sign === 'ok' || look.sign === 'fail' ? '3.2' : '2.4');
  g.appendChild(sign);
}
