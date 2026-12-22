// The run graph: one row per agent that has acted, named in a column on the left; its steps evenly spaced
// left to right, connected only where something passes from one agent to another (layout.js says where).
// Captions: "story" writes the story steps' words and times on the graph, "hover" writes none (a step is
// read on hover and opened with a click). Built with DOM calls only: no innerHTML, no inline style
// attributes (styles go through the CSSOM, which the page's CSP allows).
//
// Drawn once and then kept: one element for each step, connector, caption, piece of a row's line, ruler mark
// and name, and an update touches only what the layout changed. What is new comes in, what is gone fades, and
// what moved goes there from where it is (motion.js). An element on its way carries a transform or an opacity
// and loses it when it arrives: the settled graph is the layout and nothing else.

import { counted, el } from './fmt.js';
import { icon } from './icons.js';
import { arrowOf, clockText, f1, isMilestone, layoutGraph, rowsOf } from './layout.js';
import { Off, run, still, stop } from './motion.js';
import { D, displayName, subagentOf } from './palette.js';
import { storyOf } from './story.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const HEAD_W = 172;        // the names' column: at least this wide, wider as its names and tags need
const HEAD_W_MAX = 236;
const HEAD_W_PHONE = 86;
const NAME_WRAP = 96;      // a subagent's name wider than this (plus 30) wraps onto a second line
const CAPS_INSET = 10;     // the captions switch keeps this far from the names' column's edges
const INDENT = 10;         // each level of subagent is indented this much under the agent that started it
const SANS = 'Inter, system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif';
const LIVE_MS = 1000;
const STALL = 2000;        // a clock that stood still for longer was not on its way all that time
const SHORT = { completion: 'Review', checker: 'Checker', runtime: 'Runtime', triage: 'Triage', revision: 'Revision', coder: 'Coder', adversary: 'Adversary' };
// How long things take, in milliseconds, when the run goes at its own pace (a fast replay shortens them: pace()).
const DUR = { enter: 260, draw: 300, cap: 220, move: 300, fade: 200, exit: 140, head: 260, tip: 120 };
const GROW = 0.3;          // a new step starts this much smaller than it is
const WAIT = 0.3;          // a new row comes in after this much of the other rows' move: when they have begun to make room
const FAR = 1.5;           // Follow glides to a place up to this many screens away, and jumps to a farther one
const SLIDE = 40;          // the end of a piece of a line glides this far at most: a longer way is another line
const SEEN = 0.25;         // a thing goes a shorter way than this at once: nobody would see it move
const GONE = ['data-step', 'role', 'tabindex', 'aria-label'];
const NOW = { dx: null };  // what the end of a line at work stands by: the now line

function S(tag, attrs) {
  const node = document.createElementNS(SVG_NS, tag);
  if (attrs) for (const key of Object.keys(attrs)) if (attrs[key] != null) node.setAttribute(key, attrs[key]);
  return node;
}
function T(x, y, text, attrs) {
  const node = S('text', Object.assign({ x: f1(x), y: f1(y) }, attrs || {}));
  node.textContent = text;
  return node;
}
function placedIcon(name, size, color, x, y) {
  const svg = icon(name, size);
  svg.setAttribute('x', f1(x));
  svg.setAttribute('y', f1(y));
  svg.setAttribute('stroke', color);
  return svg;
}
function setA(node, name, value) {
  if (value == null) node.removeAttribute(name);
  else node.setAttribute(name, value);
}
const r2 = (v) => Math.round(v * 100) / 100;
const r3 = (v) => Math.round(v * 1000) / 1000;
const on = (off) => !!off && off.on;
const at = (off, now) => (off ? off.at(now) : 0);

// A thing's offset is made when the thing first moves. With a way too short to see left to go, it is there.
function pushed(off, now, delta, dur) {
  if (!delta) return off;
  if (Math.abs(at(off, now) + delta) < SEEN) { if (off) off.snap(); return off; }
  return (off || new Off()).push(now, delta, dur);
}

// Put a layer's elements in the layout's order. What is fading out stays where it is.
function inOrder(layer, list) {
  let next = layer.firstChild;
  for (const node of list) {
    while (next && next._gone) next = next.nextSibling;
    if (node === next) next = next.nextSibling;
    else if (node.parentNode === layer && typeof layer.moveBefore === 'function') layer.moveBefore(node, next);
    else layer.insertBefore(node, next);
  }
}

// A connector between two steps as layout.js draws it, or only its first part (p < 1) while it is drawn in
// from its source. The corner never gets larger than the way to it, so rows may pass through each other.
function linkPath(xf, yf, xt, yt, same, atSource, rr, p) {
  if (same) return `M${f1(xf)} ${f1(yf)}H${f1(xf + (xt - xf) * p)}`;
  if (Math.abs(xt - xf) < 1) { const x = atSource ? xf : xt; return `M${f1(x)} ${f1(yf)}V${f1(yf + (yt - yf) * p)}`; }
  const dir = yt > yf ? 1 : -1, sx = xt > xf ? 1 : -1;
  const r = Math.min(rr, Math.abs(yt - yf), Math.abs(xt - xf));
  const cx = atSource ? xf : xt, cy = atSource ? yt : yf;                      // the corner
  const ax = atSource ? xf : xt - r * sx, ay = atSource ? yt - dir * r : yf;   // where the first straight piece ends
  const bx = atSource ? xf + r * sx : xt, by = atSource ? yt : yf + dir * r;   // where the second begins
  const l1 = Math.abs(ax - xf) + Math.abs(ay - yf), lc = 1.6 * r, l2 = Math.abs(xt - bx) + Math.abs(yt - by);
  const first = atSource ? 'V' : 'H', second = atSource ? 'H' : 'V';
  const start = `M${f1(xf)} ${f1(yf)}`;
  if (p >= 1) return `${start}${first}${f1(atSource ? ay : ax)}Q${f1(cx)} ${f1(cy)} ${f1(bx)} ${f1(by)}${second}${f1(atSource ? xt : yt)}`;
  let s = p * (l1 + lc + l2);
  if (s <= l1) { const u = l1 ? s / l1 : 1; return `${start}${first}${f1(atSource ? yf + (ay - yf) * u : xf + (ax - xf) * u)}`; }
  s -= l1;
  const head = `${start}${first}${f1(atSource ? ay : ax)}`;
  if (s <= lc) {
    const u = lc ? s / lc : 1, v = 1 - u;
    return `${head}Q${f1(ax + (cx - ax) * u)} ${f1(ay + (cy - ay) * u)} ${f1(v * v * ax + 2 * u * v * cx + u * u * bx)} ${f1(v * v * ay + 2 * u * v * cy + u * u * by)}`;
  }
  const w = l2 ? (s - lc) / l2 : 1;
  return `${head}Q${f1(cx)} ${f1(cy)} ${f1(bx)} ${f1(by)}${second}${f1(atSource ? bx + (xt - bx) * w : by + (yt - by) * w)}`;
}

// The now line: from top to bottom, with a gap where a caption stands on it.
function nowPath(x, ya, yb, cuts) {
  let y = ya, d = '';
  for (const [a, b] of cuts) { if (a > y) d += `M${f1(x)} ${f1(y)}V${f1(a)}`; y = Math.max(y, b); }
  if (y < yb) d += `M${f1(x)} ${f1(y)}V${f1(yb)}`;
  return d;
}

// The end of a connector at a step that is not drawn. The layout puts it by the step at the connector's other
// end, so it goes with that step, and glides the way its place by that step changes. The line that ends there
// stands by it as by a step: `n.x` is its place, and `dx` how far from it it still is.
class Post {
  constructor(first) { this.first = first; this.by = null; this.n = { x: 0 }; this.hx = null; this.dx = this; }
  at(now) { return at(this.by.dx, now) + at(this.hx, now); }
  get on() { return on(this.by.dx) || on(this.hx); }
}

// The step of a row that a place on its line stands by: the last one at or before it, else the first.
function standBy(recs, x) {
  if (!recs || !recs.length) return null;
  let lo = 0, hi = recs.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (recs[mid].n.x <= x + 0.01) lo = mid + 1; else hi = mid; }
  return recs[Math.max(0, lo - 1)];
}

// The stretches of a row's line that are drawn another way than they were (another style, or the dashes in
// other places), each with the piece that was there (none where there was no line) and the step its line
// stands by. Both lists run from left to right; `period` is the length the dashes repeat at.
function restyled(was, is, period) {
  const cuts = [];
  for (const p of was) cuts.push(p.a, p.b);
  for (const p of is) cuts.push(p.a, p.b);
  cuts.sort((u, v) => u - v);
  const out = [];
  let i = 0, j = 0;
  for (let c = 0; c + 1 < cuts.length; c++) {
    const u = cuts[c], v = cuts[c + 1];
    if (v - u < 0.75) continue;
    const mid = (u + v) / 2;
    while (i < was.length && was[i].b < mid) i++;
    while (j < is.length && is[j].b < mid) j++;
    const old = i < was.length && was[i].a <= mid ? was[i] : null;
    const cur = j < is.length && is[j].a <= mid ? is[j] : null;
    if (!old && !cur) continue;
    if (old && cur && old.key === cur.key) {
      if (!old.dash) continue;
      if (old.dash === cur.dash) {
        const shift = Math.abs(old.a - cur.a) % period;
        if (shift < 0.5 || period - shift < 0.5) continue;
      }
    }
    const last = out[out.length - 1];
    if (last && last.old === old && u - last.b < 0.75) last.b = v;
    else out.push({ a: u, b: v, old, by: (cur || old).by });
  }
  return out;
}

// Each agent's drawn steps and its status line, found once for a story.
const STATUS = new WeakMap();
function statusMemo(story) {
  let memo = STATUS.get(story);
  if (!memo) {
    memo = { own: new Map(), text: new Map() };
    for (const s of story.steps) {
      if (s.hidden) continue;
      const list = memo.own.get(s.agent);
      if (list) list.push(s); else memo.own.set(s.agent, [s]);
    }
    STATUS.set(story, memo);
  }
  return memo;
}

// One muted line under each name: what the agent does now, or what it did.
export function statusOf(agent, story) {
  const memo = statusMemo(story);
  let text = memo.text.get(agent.id);
  if (text == null) {
    text = statusText(agent, story, memo.own.get(agent.id) || []);
    memo.text.set(agent.id, text);
  }
  return text;
}

function statusText(agent, story, own) {
  const last = (pred) => { for (let i = own.length - 1; i >= 0; i--) if (pred(own[i])) return own[i]; return null; };
  if (!story.ended && !story.stopped) {
    const t = agent.nowType;
    if (t === 'nnfc') return 'compressing its context';
    if (t === 'work') return agent.role === 'adversary' ? 'attacking a copy' : agent.kind === 'reviewer' ? 'checking' : 'working';
    if (t === 'wait') {
      const note = (agent.nowSeg && agent.nowSeg.note) || '';
      if (/review|advers|checker|finding|observation/i.test(note)) return 'waiting for the reviews';
      if (/command/i.test(note)) return 'waiting for its commands';
      if (/subagent/i.test(note)) return note.length <= 28 ? note : 'waiting for its subagents';
      return 'waiting';
    }
  }
  const verdict = last((s) => s.kind === 'verdict' && !s.live);
  if (agent.role === 'completion') return verdict ? (verdict.verdict === 'accepted' ? 'accepted the work' : verdict.verdict === 'sent back' ? 'sent the work back' : 'done') : 'done';
  if (agent.role === 'adversary') {
    if (!verdict) return 'done';
    if (/^no findings/.test(verdict.verdict)) return 'found no defects';
    if (/possible/.test(verdict.verdict)) return 'possible findings';
    return /claimed/.test(verdict.verdict) ? 'claimed ' + verdict.verdict.replace(/ claimed$/, '') : 'wrote its report';
  }
  if (agent.role === 'checker') {
    if (!verdict) return 'done';
    if (/^no findings kept/.test(verdict.verdict)) return 'kept no findings';
    return /^(\d+) kept/.test(verdict.verdict) ? 'confirmed ' + counted(parseInt(verdict.verdict, 10), 'finding') : 'passed nothing on';
  }
  const times = (n) => (n === 1 ? 'once' : n === 2 ? 'twice' : n + ' times');
  if (agent.role === 'runtime') { const n = own.filter((s) => s.kind === 'intervene').length; return n ? 'stepped in ' + times(n) : 'watched; no action'; }
  if (agent.role === 'triage') { const n = own.filter((s) => s.kind === 'escalate').length; return n ? 'woke the runtime ' + times(n) : 'checked; no wake'; }
  if (agent.role === 'subagent') return agent.state === 'closed' || /delivered/i.test(agent.doing || '') ? 'delivered its result' : 'done';
  const doing = agent.doing || '';
  if (/^done/i.test(doing)) {
    const m = /(\d+) of (\d+) tests? pass/.exec(doing);
    return m ? (m[2] === '1' ? (m[1] === '1' ? 'done · its test passes' : 'done · its test fails') : m[1] === m[2] ? `done · all ${m[2]} tests pass` : `done · ${m[1]} of ${m[2]} tests pass`) : 'done';
  }
  return 'done';
}

export class GraphView {
  constructor(model, parts, handlers) {
    this.model = model;
    Object.assign(this, parts);  // scroll, row, heads, canvas, svg, tip, ctl: {follow, fit}, caps
    this.handlers = handlers;
    this.follow = true;
    this.fit = false;
    this.sel = '';
    this.hover = '';
    this.focusId = '';
    this.matches = '';
    this.story = null;
    this.geo = null;
    this.key = '';
    this.own = { left: 0, top: 0 };  // where the page itself last put the scroll (not a person)
    this.frame = 0;
    this.timer = 0;
    this.measureCtx = document.createElement('canvas').getContext('2d');
    this.measureCache = new Map();
    this.measure = (text, font) => {
      const key = font + '|' + text;
      let w = this.measureCache.get(key);
      if (w == null) {
        this.measureCtx.font = font;
        w = this.measureCtx.measureText(String(text)).width;
        if (this.measureCache.size > 20000) this.measureCache.clear();
        this.measureCache.set(key, w);
      }
      return w;
    };
    // what is drawn: a record for each thing with its element, kept for as long as the thing is there
    this.layers = null;
    this.tracks = new Map();     // agent id → its row: where it belongs and how far from there it still is
    this.rowTracks = [];         // the same, by row
    this.headRecs = new Map();
    this.nodeRecs = new Map();
    this.capRecs = new Map();
    this.linkRecs = new Map();
    this.lineRecs = new Map();   // agent id → the pieces of its line, from left to right
    this.rowNodes = [];          // the steps of each row, from left to right
    this.posts = new Map();      // row → the ends of connectors at steps of the row that are not drawn
    this.markRecs = new Map();
    this.nowRec = null;
    this.nowDeco = null;         // what stands on top of the now line (mascot.js Holiday: a star): {el, h, place(x, y)}
    this.ringEl = null;
    this.ringOf = null;
    this.ringSig = '';
    this.tabEl = null;
    this.sizes = {};
    this.was = null;             // the sizes all things share, as last drawn
    this.rulerY = null;
    this.pass = 0;
    // what moves: the records not yet where they belong, what fades out, and the offsets many things share
    this.live = { rows: new Set(), heads: new Set(), nodes: new Set(), caps: new Set(), links: new Set(), segs: new Set(), marks: new Set(), now: false };
    this.fading = new Set();
    this.kOff = new Off();       // the size of everything
    this.nameOff = new Off();    // the size of the names
    this.headOff = new Off();    // the width of the names' column
    this.nowOff = new Off();     // the now line
    this.rulerOff = new Off();   // the ruler's height
    this.scrollOff = new Off();  // Follow's scroll
    this.scrollGoal = 0;
    this.cover = 0;              // px at the view's right that the docked answer of "ask the mascot" lies over (setCover)
    this.least = 0;              // and the view no further left than this while it does
    this.room = 0;               // px of empty graph at the drawing's right, for the view to move it out from under it
    this.tipOff = new Off();     // the hover card's opacity
    this.tipTarget = 0;
    this.tipLive = false;
    this.tipSig = '';
    this.dur = Object.assign({}, DUR);
    this.shown = false;          // a graph with steps is on the page: before that nothing comes in, it is there
    this.instant = false;        // the next drawing is another view or another moment: shown at once
    this.jumped = false;
    this.running = false;
    this.sized = false;
    this.refocus = false;
    this.lastT = 0;
    this.syncT = 0;
    this.frameT = 0;             // the time of the frame a drawing is made in
    this.viewKey = '';
    this.lastNow = null;
    this.lastWall = 0;
    this.lastSpeed = 1;
    this.viewL = 0;
    this.viewR = 0;
    this.nameSize = '';
    this.headsVar = 0;
    this.gliding = false;
    this.tight = null;
    this.ctlSig = '';
    this.tickFn = (now) => { if (this.step(now)) return true; this.running = false; return false; };
    this.wire();
  }

  phone() { return window.matchMedia('(max-width: 640px)').matches; }
  headWidth() { return this.phone() ? HEAD_W_PHONE : (this.headW || HEAD_W); }

  // The names' column is as wide as its widest line: a name (a long subagent name wraps) with its
  // "Subagent 1" tag, or a status line, within limits.
  headFor(story, nameSize) {
    let need = HEAD_W;
    for (const { agent, depth } of rowsOf(story)) {
      const sub = agent.role === 'subagent' && agent.startName && agent.startName !== agent.name;
      const left = 14 + Math.min(4, depth) * INDENT + 14, right = 8;
      const name = this.measure(agent.name, `600 ${nameSize}px ${SANS}`);
      // a subagent's "Subagent 1" stands above its name, so the name has the line to itself
      const line = sub ? Math.min(NAME_WRAP + 30, name) : name;
      const state = Math.min(150, this.measure(statusOf(agent, story), '400 11px ' + SANS));
      need = Math.max(need, left + Math.max(line, state) + right);
    }
    return Math.min(HEAD_W_MAX, Math.ceil(need));
  }
  captions() { return this.fit ? 'hover' : this.handlers.settings().captions; }

  // The mascot sits on a step (mascot.js): the step's words above it make room for it, and go back down when it
  // leaves. The words glide there as any caption does when its place changes.
  setLift(id, height, instant = false) {
    // (to a hundredth of a pixel: a step of the graph's size changes the mascot's height by less than a pixel when it
    // wears no hat, and its words follow that too)
    const key = id ? id + ':' + Math.round(height * 100) / 100 : '';
    if (key === (this.liftKey || '')) return;
    this.liftKey = key;
    this.lift = id ? { id, height } : null;
    // the mascot's first seat (the page's first drawing), a hidden page, or a seat taken right after a drawing
    // shown at once (a tab shown again, a jump in time): the words are where they belong at once
    if (instant || still() || this.jumped || (this.syncing && !this.syncMoves)) this.liftAtOnce = true;
    this.schedule(true);
  }

  liftCaption(geo) {
    const lift = this.lift;
    if (!geo || !lift) return;
    const c = geo.captions.find((x) => x.id === lift.id && x.side === 'above'), n = geo.nodes.find((x) => x.id === lift.id);
    if (!c || !n) return;
    const top = n.y - n.r - lift.height - 3;  // the mascot's head (and hat), with a little room
    const d = c.y1 - top;
    // (on the top row they rise into the room the layout keeps for them under the time ruler: layout.js heightAt)
    if (d > 0) { c.y0 -= d; c.y1 -= d; c.lifted = d; }
  }

  // The captions switch stands at the bottom of the names' column and stays inside it: where the column is too
  // narrow for its "Captions" word, the word goes (the switch keeps it as its accessible name and title).
  fitCaps(headW) {
    const caps = this.caps;
    if (!caps) return;
    if (this.phone()) { caps.style.maxWidth = ''; caps.classList.remove('bare'); caps.title = ''; return; }
    if (this.capsFull == null) {
      const was = caps.classList.contains('bare');
      caps.classList.remove('bare');
      this.capsFull = caps.offsetWidth;
      const label = caps.querySelector('.gCapsLabel');
      this.capsLabel = label ? label.offsetWidth + 6 + 6 : 0;  // the word, its margin and the extra left padding
      caps.classList.toggle('bare', was);
      if (!this.capsFull) { this.capsFull = null; return; }  // not laid out yet (a hidden page): try at the next change
    }
    const room = headW - 2 * CAPS_INSET, bare = this.capsFull > room;
    caps.classList.toggle('bare', bare);
    caps.style.maxWidth = room + 'px';
    // without its word the switch still says what it switches: on hover, and to a screen reader
    caps.title = bare ? 'Captions on the graph' : '';
    for (const button of caps.querySelectorAll('[data-captions]')) {
      if (button.dataset.title == null) button.dataset.title = button.title || '';
      const name = button.textContent.trim();
      button.title = bare ? 'Captions on the graph: ' + name + '. ' + button.dataset.title : button.dataset.title;
      if (bare) button.setAttribute('aria-label', 'Captions on the graph: ' + name); else button.removeAttribute('aria-label');
    }
  }
  speed() { return this.handlers.speed ? this.handlers.speed() : 1; }

  // A replay that runs fast leaves less time between its steps: what moves takes less time too.
  pace() {
    const speed = this.speed();
    return speed >= 100 ? 0.4 : speed >= 30 ? 0.55 : speed >= 10 ? 0.7 : 1;
  }

  // ---- input ------------------------------------------------------------------------------------
  wire() {
    const box = this.scroll;
    box.addEventListener('wheel', (event) => {
      const vOver = box.scrollHeight > box.clientHeight + 2;
      if (Math.abs(event.deltaY) > Math.abs(event.deltaX) && !event.shiftKey && !vOver && !event.ctrlKey) {
        box.scrollLeft += event.deltaY;
        event.preventDefault();
      }
      this.setFollow(false);
    }, { passive: false });
    box.addEventListener('pointerdown', (event) => {
      if (event.button !== 0 || (event.target.closest && event.target.closest('button,input,a,.gHead'))) return;
      this.drag = { x: event.clientX, y: event.clientY, l: box.scrollLeft, t: box.scrollTop, moved: false, id: event.pointerId };
    });
    box.addEventListener('pointermove', (event) => {
      const d = this.drag;
      if (!d) return;
      const mx = event.clientX - d.x, my = event.clientY - d.y;
      if (!d.moved && Math.abs(mx) + Math.abs(my) > 4) {
        d.moved = true;
        this.setFollow(false);
        // the page's own scroll may have gone on since the press: the pan starts from where the view is
        if (Math.abs(box.scrollLeft - d.l) > 0.5) d.l = box.scrollLeft + mx;
        if (Math.abs(box.scrollTop - d.t) > 0.5) d.t = box.scrollTop + my;
        try { box.setPointerCapture(d.id); } catch (err) { /* the pointer left */ }
        box.classList.add('dragging');
      }
      if (d.moved) { box.scrollLeft = d.l - mx; box.scrollTop = d.t - my; }
    });
    const up = () => {
      if (this.drag) { box.classList.remove('dragging'); this.dragged = this.drag.moved; }
      this.drag = null;
    };
    box.addEventListener('pointerup', up);
    box.addEventListener('pointercancel', up);
    box.addEventListener('scroll', () => {
      if (!this.drag && !this.ownScroll()) this.setFollow(false);
      if (this.room > this.cover && !this.scrollOff.on) this.trimRoom();
    }, { passive: true });
    box.addEventListener('keydown', (event) => this.onKey(event));
    this.canvas.addEventListener('mouseover', (event) => {
      // the card is for the marks themselves; a caption opens its step with a click, like its node
      const target = event.target.closest ? event.target.closest('[data-step]:not(.dCap)') : null;
      this.setHover(target ? target.dataset.step : '');
    });
    this.canvas.addEventListener('mouseleave', () => this.setHover(''));
    this.canvas.addEventListener('click', (event) => {
      if (this.dragged) { this.dragged = false; return; }
      const target = event.target.closest ? event.target.closest('[data-step]') : null;
      if (target) this.open(target.dataset.step);
    });
    this.heads.addEventListener('click', (event) => {
      const head = event.target.closest ? event.target.closest('.gHead') : null;
      if (head && head.dataset.agent) this.handlers.onAgent(head.dataset.agent);
    });
    // A new size: the browser may clamp the scroll (not a pan), and Follow puts now (or the end) back in view. A
    // scrollbar that comes or goes (where scrollbars take room) is no new size: what is drawn is laid out again for
    // the room it leaves, and goes there as any change does.
    let area = '';
    if (typeof ResizeObserver === 'function') {
      new ResizeObserver(() => {
        const size = box.offsetWidth + 'x' + box.offsetHeight;
        if (size !== area) { area = size; this.resized = true; }
        this.schedule(true);
      }).observe(box);
    }
    this.ctl.follow.addEventListener('click', () => this.setFollow(!this.follow, { scroll: true, glide: true }));
    this.ctl.fit.addEventListener('click', () => this.setFit(!this.fit));
    if (this.caps) {
      this.caps.addEventListener('click', (event) => {
        const button = event.target.closest ? event.target.closest('[data-captions]') : null;
        if (button) this.handlers.setCaptions(button.dataset.captions);
      });
    }
    // A tab nobody sees moves nothing, and shows the run as it is when somebody looks again. The same when
    // the system asks for less motion.
    document.addEventListener('visibilitychange', () => {
      this.snap();
      if (!document.hidden) this.schedule(false);
    });
    if (typeof window.matchMedia === 'function') {
      const query = window.matchMedia('(prefers-reduced-motion: reduce)');
      if (query.addEventListener) query.addEventListener('change', () => this.finish());
    }
  }

  open(stepId) {
    const step = this.story && this.story.stepById.get(stepId);
    if (!step) return;
    this.focusId = stepId;
    this.handlers.onSelect(step, { from: 'graph' });
  }

  onKey(event) {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === '0') { this.setFit(!this.fit); event.preventDefault(); return; }
    if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Enter', ' '].includes(event.key)) return;
    const target = event.target.closest ? event.target.closest('[data-step]') : null;
    if (!target || !this.geo) return;
    const nodes = this.geo.nodes;
    const current = nodes.find((n) => n.id === target.dataset.step);
    if (!current) return;
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); this.open(current.id); return; }
    let best = null, score = Infinity;
    for (const n of nodes) {
      if (n.id === current.id) continue;
      let s = Infinity;
      if (event.key === 'ArrowRight' && n.x > current.x + 0.5) s = (n.x - current.x) + Math.abs(n.row - current.row) * 400;
      if (event.key === 'ArrowLeft' && n.x < current.x - 0.5) s = (current.x - n.x) + Math.abs(n.row - current.row) * 400;
      if (event.key === 'ArrowDown' && n.row > current.row) s = (n.row - current.row) * 1000 + Math.abs(n.x - current.x);
      if (event.key === 'ArrowUp' && n.row < current.row) s = (current.row - n.row) * 1000 + Math.abs(n.x - current.x);
      if (s < score) { score = s; best = n; }
    }
    if (!best) return;
    event.preventDefault();
    this.focusId = best.id;
    this.reveal(best.id);
    this.syncTab();
    const rec = this.nodeRecs.get(best.id);
    if (rec) rec.g.focus({ preventScroll: true });
  }

  // ---- state ------------------------------------------------------------------------------------
  setHover(id) {
    if (id === this.hover) return;
    this.hover = id;
    this.renderTip();
  }

  setFollow(on, { scroll = false, glide = false } = {}) {
    if (this.follow !== on) {
      this.follow = on;
      this.ctl.follow.setAttribute('aria-pressed', on ? 'true' : 'false');
      this.ctl.follow.classList.toggle('on', on);
    }
    if (!on) this.scrollOff.snap();  // the page's own scroll stops where it is
    // Follow starts from where the view is: how far down somebody has scrolled the rows is theirs to keep
    if (on) { this.own.left = this.scroll.scrollLeft; this.own.top = this.scroll.scrollTop; }
    if (on && scroll) this.followNow(!glide);
  }

  setFit(on) {
    if (this.fit === on) return;
    this.fit = on;
    this.ctl.fit.setAttribute('aria-pressed', on ? 'true' : 'false');
    this.ctl.fit.classList.toggle('on', on);
    this.ctl.fit.title = on ? 'Back to the normal size (0)' : 'The whole run in the width (0)';
    this.key = '';
    this.render(true);
    if (on) this.setScroll(this.least);
    else if (this.follow) this.followNow(true);
  }

  setScroll(left) {
    const box = this.scroll;
    this.scrollOff.snap();
    box.scrollLeft = Math.max(0, left);
    this.own.left = box.scrollLeft;  // as the browser kept it (it clamps to the canvas)
  }

  // Whether the scroll is where the page itself put it, or where the browser moved it because the canvas
  // got narrower (or the box wider) than that place allows: either way not a person's scroll. Told by
  // position, not by time: a slow frame can deliver the page's own scroll event late.
  ownScroll() {
    const box = this.scroll;
    const maxLeft = Math.max(0, box.scrollWidth - box.clientWidth);
    const maxTop = Math.max(0, box.scrollHeight - box.clientHeight);
    const left = box.scrollLeft, top = box.scrollTop;
    const leftOwn = Math.abs(left - this.own.left) <= 1 || (left >= maxLeft - 1 && this.own.left >= maxLeft - 1);
    const topOwn = Math.abs(top - this.own.top) <= 1 || (top >= maxTop - 1 && this.own.top >= maxTop - 1);
    if (leftOwn && topOwn) { this.own.left = left; this.own.top = top; return true; }
    return false;
  }

  select(id) {
    if ((id || '') === this.sel) return;
    this.sel = id || '';
    if (!this.geo || !this.layers) return;
    this.syncRing();
    this.syncTab();
  }

  // The terminal's search: the matching steps stay bright, the rest dims.
  setMatches(query) {
    if ((query || '') === this.matches) return;
    this.matches = query || '';
    const q = this.matches.toLowerCase();
    for (const rec of this.nodeRecs.values()) this.setDim(rec, !!q && !this.matchesQuery(rec.n.step, q));
    for (const rec of this.capRecs.values()) this.setDim(rec, !!(rec.nrec && rec.nrec.dim));
  }

  matchesQuery(s, q) {
    return [s.title, s.caption, s.belloTitle, s.agentName].concat((s.members || s.list || []).map((x) => x.title))
      .some((text) => text && String(text).toLowerCase().includes(q));
  }

  setDim(rec, dim) {
    if (dim === rec.dim) return;
    rec.dim = dim;
    rec.g.classList.toggle('dim', dim);
  }

  // The drawn step that stands for a row (or a mark's own id): the row's step, its batch, its compaction
  // series or activity mark, else the agent's latest drawn step before it.
  nodeForRow(rowId) {
    const story = this.story;
    if (!story || !rowId) return null;
    if (story.stepById.has(rowId) && !story.stepById.get(rowId).hidden) return rowId;
    const step = story.stepForRow(rowId);
    if (step) return step.id;
    const row = this.model.byId.get(rowId);
    if (!row) return null;
    // a reviewer's own read, command or message belongs to its check
    if (row.rv && row.rv !== '-' && story.stepById.has(row.rv) && !story.stepById.get(row.rv).hidden) return row.rv;
    const t = row.t0 != null ? row.t0 - story.start : null;
    const agent = row.rv && row.rv !== '-' ? (this.model.byId.get(row.rv) || {}).a : row.a;
    let best = null;
    for (const s of story.steps) {
      if (s.hidden || s.agent !== agent || (t != null && s.t > t + 0.05)) continue;
      if (!best || s.t >= best.t) best = s;
    }
    if (best) return best.id;
    const root = story.steps.find((s) => s.kind === 'task');
    return root ? root.id : null;
  }

  reveal(stepId) {
    const n = this.geo && this.geo.nodes.find((node) => node.id === stepId);
    if (!n) return;
    const box = this.scroll, headW = this.headWidth();
    const view = box.clientWidth - headW;
    if (n.x < box.scrollLeft + 40 || n.x > box.scrollLeft + view - 80) {
      this.setFollow(false);
      this.setScroll(n.x - view * 0.4);
    }
    if (n.y - 60 < box.scrollTop || n.y + 60 > box.scrollTop + box.clientHeight) {
      box.scrollTop = Math.max(0, n.y - box.clientHeight / 2);
      this.own.top = box.scrollTop;
    }
  }

  // ---- story and layout ---------------------------------------------------------------------------
  schedule(structural) {
    if (structural) this.key = '';
    this.watch();
    if (this.frame) return;
    this.frame = requestAnimationFrame((time) => {
      this.frame = 0;
      this.frameT = time;
      try { this.render(false); } finally { this.frameT = 0; }
    });
  }

  // While the run can move, its clock is drawn again every second; a run that cannot asks for nothing.
  watch() {
    if (this.timer || !this.handlers.moving()) return;
    this.timer = setInterval(() => {
      if (this.handlers.moving()) this.schedule(true);
      else { clearInterval(this.timer); this.timer = 0; }
    }, LIVE_MS);
  }

  // Another moment of the run: one its clock did not get to at its speed, in the time since it last moved (a
  // replay's clock moves in steps, and a new speed comes with the way gone at the old one). The next drawing
  // shows it at once.
  leapt() {
    const now = this.handlers.nowSeconds(), was = this.lastNow;
    const speed = Math.max(1, this.speed()), fastest = Math.max(speed, this.lastSpeed);
    this.lastSpeed = speed;
    if (now === was) return false;
    const wall = performance.now();
    const went = Math.min(wall - this.lastWall, STALL) / 1000;
    const far = was != null && (now - was < -3 || now - was > Math.max(5, 3 * fastest * went + 2));
    this.lastNow = now;
    this.lastWall = wall;
    if (far) this.instant = true;
    return far;
  }

  update(force) {
    const model = this.model;
    const box = this.scroll;
    const now = this.handlers.nowSeconds();
    const moving = this.handlers.moving();
    // the mascot lifts the words of a top-row step it sits on: the layout keeps room for that while it is shown
    // (layout.js heightAt), so switching it lays the graph out anew, as the other settings do
    const mascot = this.mascot && this.mascot.show ? this.mascot : null, lifts = mascot ? (mascot.hat ? 'hat' : 'mascot') : '';
    const key = [model.graphVersion, model.narr.v, model.showNarr, this.captions(), this.fit, box.clientWidth, box.clientHeight,
      this.phone(), model.timeMode, moving ? Math.floor(now) : 'still', model.run.status, model.run.ended, model.run.alive, lifts].join('|');
    if (!force && key === this.key && this.geo) return false;
    this.key = key;
    // another view of the run (its size, its captions, its clock) or another moment of it is shown at once:
    // only what happens while somebody watches is worth showing as it happens (the size with the scrollbars: where
    // they take room, the drawing brings them and takes them away, and that is no other view)
    const view = [this.captions(), this.fit, box.offsetWidth, box.offsetHeight, this.phone(), model.timeMode, model.showNarr, lifts].join('|');
    if (view !== this.viewKey) this.instant = true;
    this.leapt();
    this.viewKey = view;
    this.story = storyOf(model, now);
    const lay = () => layoutGraph(this.story, {
      width: box.clientWidth || 1200, height: box.clientHeight || 600, headWidth: this.headWidth(), phone: this.phone(),
      captions: this.captions(), fit: this.fit, measure: this.measure, timeLabel: this.handlers.timeLabel,
      lift: mascot ? (k) => mascot.heightAt(k) : null,
    });
    // the names grow with the graph: measured at the normal size first, again if the graph came out larger
    this.headW = this.phone() ? HEAD_W_PHONE : this.headFor(this.story, 12.5);
    this.geo = lay();
    if (!this.phone() && this.geo.nameSize > 12.5) {
      const wider = this.headFor(this.story, this.geo.nameSize);
      if (wider > this.headW) { this.headW = wider; this.geo = lay(); }
    }
    this.liftCaption(this.geo);
    return true;
  }

  // ---- drawing --------------------------------------------------------------------------------------
  render(force) {
    const changed = this.update(false) || force;
    if (!this.geo) return;
    if (changed) this.draw();
    const instant = this.resized || this.jumped;
    this.jumped = false;
    if (this.follow && !this.drag) this.followNow(instant);
    // (a view Follow put in its place at once needs no room kept for where it was)
    if (this.room > this.cover && !this.scrollOff.on) this.trimRoom();
    this.resized = false;
    this.renderControls();
  }

  // Follow: now (or the run's end) in view; a run that fits shows all of it. The view glides there, from
  // where it is and to wherever now has got to meanwhile; `instant` puts it there at once.
  // With the answer of "ask the mascot" docked over the graph (setCover), now stays left of it, the view goes at least
  // as far as keeps what the answer is about clear of it, and back from there it glides as Follow's ways do.
  followNow(instant) {
    const geo = this.geo;
    if (!geo) return;
    const box = this.scroll, least = this.least, back = this.room > 0, seen = this.viewWidth() - (geo.now ? this.cover : 0);
    if (this.fit) { if (least || back) this.glideTo(least, instant); else if (box.scrollLeft) this.setScroll(0); return; }
    const total = this.headWidth() + geo.svgW;
    if (total <= seen + 1 && !least && !back) { if (box.scrollLeft || instant) this.setScroll(0); return; }
    const end = geo.now ? geo.now.x + 14 + (geo.now.next ? this.measure(geo.now.next.text, '400 11px sans-serif') + 10 : 0) : geo.contentRight;
    // no further than the drawing goes (and, for now to stand left of a docked answer, as far again as it covers)
    const target = total <= seen + 1 ? 0 : Math.min(this.headWidth() + end + 24 - seen, total - seen);
    this.glideTo(Math.max(target, least), instant);
  }

  // The view to a place: it glides there from where it is (or from where it was going already); at once when told,
  // when nothing may move, or from far away. `here`: the move starts from where the view is, wherever a person left it
  // (as Follow does when it is turned on), so its first frame does not take that for a pan.
  glideTo(left, instant, here = false) {
    const box = this.scroll;
    const reach = Math.min(Math.max(0, left), Math.max(0, box.scrollWidth - box.clientWidth));
    const at = box.scrollLeft;
    if (here && !this.scrollOff.on) { this.own.left = at; this.own.top = box.scrollTop; }
    if (instant || still() || Math.abs(at - reach) > FAR * box.clientWidth) {
      if (Math.abs(at - reach) > 1) this.setScroll(reach);
      else this.scrollOff.snap();
      return;
    }
    const from = this.scrollOff.on ? this.scrollGoal : at;
    if (Math.abs(from - reach) <= 1) return;
    this.scrollOff.push(this.clock(), from - reach, DUR.move * this.pace());
    this.scrollGoal = reach;
    this.start();
  }

  // Where the view is going: where its glide goes, else where it is.
  aim() { return this.scrollOff.on ? this.scrollGoal : this.scroll.scrollLeft; }

  // ---- the answer of "ask the mascot" docked over the graph (mascot.js Ask) --------------------------------------
  // It lies over `cover` px of the view's right part: the drawing gets as much empty graph at its right, so the view
  // can move it out from under the answer, and Follow keeps now left of the answer and the view no further left than
  // `least`. When the answer goes (0, 0), that room stays until the view is out of it.
  setCover(cover, least) {
    this.cover = Math.max(0, Math.round(cover || 0));
    this.least = Math.max(0, least || 0);
    if (this.cover > this.room) this.setRoom(this.cover);
  }

  // (written at once: the view can go there in the same frame). Room beside a run that fits the width brings it no
  // scrollbar: one would take its height from the graph, and the whole graph would be laid out again a little higher.
  setRoom(px) {
    this.room = px;
    if (!this.geo) return;
    const total = this.headWidth() + this.geo.svgW, fits = total <= this.viewWidth() + 1;
    this.size(this.row, 'rowW', 'width', (total + px) + 'px');
    this.scroll.classList.toggle('roomy', px > 0 && fits);
  }

  // How wide the view is once what is drawn is in place. Where scrollbars take room, a drawing that fits the area's own
  // size has none: the scrollbars there now came with what was drawn before (a drawing a little wider for a moment
  // brings a horizontal one, the height it filled then overflows and a vertical one comes too) and go with it.
  viewWidth() {
    const box = this.scroll, geo = this.geo;
    const fits = geo && this.headWidth() + geo.svgW <= box.offsetWidth && geo.totalH <= box.offsetHeight;
    return fits ? box.offsetWidth : box.clientWidth;
  }

  // The room not needed any more: none of it left of where the view is or is going.
  trimRoom() {
    const box = this.scroll, geo = this.geo;
    if (!geo || this.room <= this.cover) return;
    const need = Math.ceil(Math.max(box.scrollLeft, this.aim()) + box.clientWidth - (this.headWidth() + geo.svgW));
    if (need < this.room) this.setRoom(Math.max(this.cover, need, 0));
  }

  draw() {
    if (!this.geo) return;
    this.sync();
    this.renderTip();
  }

  // ---- what is drawn, and what moves ------------------------------------------------------------------
  // The time things start to move at: the drawing's own, so that all it started move together.
  clock() {
    if (this.frameT) return this.frameT;
    const t = performance.now();
    return this.syncT && t - this.syncT < 8 ? this.syncT : t;
  }

  inView(x) { return x > this.viewL && x < this.viewR; }

  start() {
    if (this.running) return;
    this.running = true;
    run(this.tickFn);
  }

  // Everything at once where it was going: what moves arrives, what fades is gone.
  finish() {
    if (this.geo && this.layers) this.step(Infinity);
    stop(this.tickFn);
    this.running = false;
  }

  // The next drawing shows the run as it is then, with nothing on its way.
  snap() {
    this.instant = true;
    this.finish();
  }

  // Nothing is on its way and nothing is waiting to be drawn.
  settled() { return !this.frame && !this.running; }

  // A size written when it changed, or when something else changed it meanwhile.
  size(node, name, prop, value) {
    const was = this.sizes[name];
    if (was && was.set === value && node.style[prop] === was.got) return;
    node.style[prop] = value;
    this.sizes[name] = { set: value, got: node.style[prop] };
  }

  // An element leaves: at once, or it fades where it is, already nothing to the keyboard or to a pointer.
  drop(node, fade, now, dim) {
    if (document.activeElement === node) this.refocus = true;
    if (!fade) { node.remove(); return; }
    const shown = node.style.opacity !== '' ? parseFloat(node.style.opacity) : (dim ? 0.22 : 1);
    node._gone = true;
    for (const name of GONE) node.removeAttribute(name);
    node.setAttribute('aria-hidden', 'true');
    node.setAttribute('class', 'dGone');
    node.style.opacity = String(shown);
    this.fading.add({ el: node, x: new Off().set(now, 1, this.dur.exit, 3), base: shown, nrec: null, ox: 0, oy: 0 });
  }

  // Bring what is drawn to the layout: every element that stands for the same thing stays, only what changed
  // is written, what is new comes in, what is gone fades, and what moved goes on from where it is.
  sync() {
    const geo = this.geo, box = this.scroll, svg = this.svg;
    if (!this.layers) {
      const layer = (name) => S('g', { class: name });
      this.layers = { lines: layer('dLines'), links: layer('dLinks'), marks: layer('dMarks'), nodes: layer('dNodes'), words: layer('dWords'), over: layer('dOver') };
      svg.replaceChildren(this.layers.lines, this.layers.links, this.layers.marks, this.layers.nodes, this.layers.words, this.layers.over);
    }
    if (this.liftAtOnce) { this.instant = true; this.liftAtOnce = false; }
    const moves = this.shown && !this.instant && !still();
    this.syncing = true; this.syncMoves = moves;
    if (!moves) this.finish();
    // a drawing made in a frame moves things for the frame's own time, as the frames between two drawings do:
    // the time the story and the layout took is no part of anything's way
    const now = this.frameT || performance.now();
    this.syncT = now;
    const pace = moves ? this.pace() : 1;
    for (const key of Object.keys(DUR)) this.dur[key] = DUR[key] * pace;
    this.pass += 1;
    // only what is in view, with a screen to spare on each side, is worth moving: the rest is put in its place
    this.viewL = box.scrollLeft - box.clientWidth;
    this.viewR = box.scrollLeft + 2 * box.clientWidth;
    const headW = this.headWidth(), was = this.was;
    if (this.room > this.cover && !this.scrollOff.on) this.trimRoom();
    // a drawing narrower than where Follow has the view (the view as wide as it will be: see viewWidth): room at its
    // right keeps the view where it is, rather than the browser moving it at once, and Follow takes it from there
    const keep = this.follow && !this.drag ? Math.ceil(box.scrollLeft + this.viewWidth() - (headW + geo.svgW)) : 0;
    this.setRoom(Math.max(this.room, keep));
    this.size(this.row, 'rowH', 'height', geo.totalH + 'px');
    this.size(this.canvas, 'canvasW', 'width', geo.svgW + 'px');
    this.size(this.canvas, 'canvasH', 'height', geo.totalH + 'px');
    this.size(this.heads, 'headsH', 'height', geo.totalH + 'px');
    // the width the names are laid out for: the column itself takes it in step(), and the graph beside it goes along
    if (headW !== this.headsVar) { this.heads.style.setProperty('--heads-w', headW + 'px'); this.headsVar = headW; this.fitCaps(headW); }
    const w = String(geo.svgW), h = String(geo.totalH), viewBox = `0 0 ${geo.svgW} ${geo.totalH}`;
    if (svg.getAttribute('width') !== w) svg.setAttribute('width', w);
    if (svg.getAttribute('height') !== h) svg.setAttribute('height', h);
    if (svg.getAttribute('viewBox') !== viewBox) svg.setAttribute('viewBox', viewBox);

    this.syncRows(moves, now);
    if (moves && was) {
      if (was.k !== geo.k) this.kOff.push(now, was.k - geo.k, this.dur.move);
      if (was.nameSize !== geo.nameSize) this.nameOff.push(now, was.nameSize - geo.nameSize, this.dur.move);
      if (was.headW !== headW) this.headOff.push(now, was.headW - headW, this.dur.move);
    }
    // the lines of the agents at work end at the now line and go with it: where it is before and after its push
    const nowWas = was && was.nowX != null ? was.nowX - 2 + this.nowOff.at(now) : null;
    if (moves && was && was.nowX != null && geo.now) pushed(this.nowOff, now, was.nowX - geo.now.x, this.dur.move);
    else this.nowOff.snap();
    const nowAfter = this.nowOff.at(now);
    this.sized = true;

    this.syncHeads(moves, now);
    this.syncNodes(moves, now);
    this.syncCaps(moves, now);
    this.syncLinks(moves, now);
    this.syncSegs(moves, now, nowWas, nowAfter);
    const over = this.syncRuler(moves, now).concat(this.syncNow(moves, now));
    this.syncRing();
    if (this.ringEl) over.unshift(this.ringEl);
    inOrder(this.layers.over, over);
    this.syncTab();
    if (this.refocus) {
      this.refocus = false;
      if (this.tabEl) this.tabEl.focus({ preventScroll: true });
    }

    this.was = { k: geo.k, nameSize: geo.nameSize, headW, nowX: geo.now ? geo.now.x : null };
    if (geo.nodes.length) this.shown = true;
    this.jumped = !moves;
    this.instant = false;
    this.syncing = false;
    if (this.mascot) this.mascot.sync(now);  // the mascot (mascot.js): the new layout, before the frame that starts the glides
    if (this.step(now)) this.start();
  }

  // The rows: each agent's row goes to its new place, and takes its name, its steps and its line along.
  syncRows(moves, now) {
    const list = [];
    let fresh = null, made = false;
    for (const row of this.geo.rows) {
      const id = row.agent.id;
      let track = this.tracks.get(id);
      if (!track) {
        track = { id, row: 0, y: row.y, off: null, d: 0, from: 0, born: this.pass, pass: 0 };
        this.tracks.set(id, track);
        (fresh || (fresh = [])).push(track);
      } else if (track.y !== row.y) {
        if (moves) {
          track.off = pushed(track.off, now, track.y - row.y, this.dur.move);
          if (on(track.off)) { this.live.rows.add(track); made = true; }
        }
        track.y = row.y;
      }
      track.row = list.length;
      track.pass = this.pass;
      list.push(track);
    }
    // a new row's name, steps and line come in a moment later, when the rows that make room for it have begun to
    if (fresh && made) for (const track of fresh) track.from = now + WAIT * this.dur.move;
    if (this.tracks.size !== list.length) {
      for (const [id, track] of this.tracks) {
        if (track.pass === this.pass) continue;
        this.tracks.delete(id);
        this.live.rows.delete(track);
        if (track.off) track.off.snap();
        track.d = 0;
      }
    }
    this.rowTracks = list;
  }

  // The names' column: a name, its tag and its status line for each row.
  syncHeads(moves, now) {
    const geo = this.geo, story = this.story, model = this.model, phone = this.phone();
    const list = [];
    let renamed = null;
    for (let i = 0; i < geo.rows.length; i++) {
      const row = geo.rows[i], agent = row.agent, track = this.rowTracks[i];
      const modelAgent = model.agents.get(agent.id);
      const sub = agent.role === 'subagent';
      const cls = 'gHead' + (sub ? ' sub' : '');
      const title = (sub ? displayName(model, modelAgent) + ', ' + agent.startName + ': ' + subagentOf(model, modelAgent) : agent.name) + '. About this agent';
      const top = f1(row.y) + 'px';
      const pad = ((phone ? 8 : 14) + Math.min(4, row.depth) * (phone ? 6 : INDENT)) + 'px';
      const name = phone ? (sub ? agent.name : (SHORT[agent.role] || agent.name)) : agent.name;
      // "Subagent 1" beside the describer's name (a subagent not yet named is called that already)
      const tag = sub && agent.startName && agent.startName !== agent.name ? agent.startName : '';
      const status = phone ? null : statusOf(agent, story);
      let rec = this.headRecs.get(agent.id);
      if (!rec) {
        const dot = el('span', { class: 'gHeadDot' }), text = el('span', { class: 'gHeadText' });
        const line = el('span', { class: 'gHeadName' }, dot, text);
        const head = el('button', { type: 'button', class: cls, 'data-agent': agent.id }, line);
        rec = { id: agent.id, el: head, dot, text, line, tag: null, state: null, ghost: null, was: null, all: false, track, e: null, se: null,
          ne: null, sb: 1, nb: 1, tf: '', op: '', cls, title: null, top: null, pad: null, color: null, name: null, tagText: '', status: null, pass: 0 };
        this.headRecs.set(agent.id, rec);
        if (moves) rec.e = new Off().set(Math.max(now, track.from), 1, this.dur.head, 3);
      }
      const head = rec.el;
      if (rec.cls !== cls) { head.className = cls; rec.cls = cls; }
      if (rec.title !== title) { head.title = title; rec.title = title; }
      if (rec.top !== top) { head.style.top = top; rec.top = top; if (rec.was) rec.was.style.top = top; }
      if (rec.pad !== pad) { head.style.paddingLeft = pad; rec.pad = pad; if (rec.ghost) rec.ghost.style.left = pad; }
      if (rec.color !== row.color) { rec.dot.style.background = row.color; rec.color = row.color; }
      if (moves && !on(rec.e) && rec.name != null && (rec.name !== name || rec.tagText !== tag)) {
        this.headWas(rec, now);
        (renamed || (renamed = [])).push(rec);
      }
      if (rec.name !== name) { rec.text.textContent = name; rec.name = name; }
      if (rec.tagText !== tag) {
        if (tag && !rec.tag) { rec.tag = el('span', { class: 'gHeadTag' }); head.insertBefore(rec.tag, rec.line); }
        if (!tag && rec.tag) { rec.tag.remove(); rec.tag = null; }
        if (rec.tag) rec.tag.textContent = tag;
        rec.tagText = tag;
      }
      if (status == null) {
        if (rec.state) { rec.state.remove(); rec.state = null; rec.status = null; }
        if (rec.ghost) { rec.ghost.remove(); rec.ghost = null; head.style.minWidth = ''; }
      } else if (!rec.state) {
        rec.state = el('span', { class: 'gHeadState', text: status });
        head.appendChild(rec.state);
        rec.status = status;
      } else if (rec.status !== status) {
        if (moves && !on(rec.e)) {
          // the line that was fades out, from what it showed of itself, over the line that is, which fades in
          if (!rec.ghost) {
            rec.ghost = el('span', { class: 'gHeadGhost', 'aria-hidden': 'true' });
            rec.ghost.style.left = pad;
            head.appendChild(rec.ghost);
            head.style.minWidth = '100%';  // the line that was keeps its length, whatever the head now needs
          }
          rec.ghost.textContent = rec.status;
          rec.sb = 1 - at(rec.se, now);
          rec.se = (rec.se || new Off()).set(now, 1, this.dur.fade, 3);
        }
        rec.state.textContent = status;
        rec.status = status;
      }
      rec.track = track;
      rec.pass = this.pass;
      if (on(rec.e) || on(rec.se) || rec.ghost || rec.was || on(track.off)) this.live.heads.add(rec);
      list.push(head);
    }
    if (this.headRecs.size !== list.length) {
      for (const [id, rec] of this.headRecs) {
        if (rec.pass === this.pass) continue;
        this.headRecs.delete(id);
        this.live.heads.delete(rec);
        rec.el.remove();
        if (rec.was) rec.was.remove();
      }
    }
    inOrder(this.heads, list);
    // rows close together: names on one line, no status lines (the head's title still has them)
    const tight = geo.rows.length > 1 && geo.pitch < 54;
    if (tight !== this.tight) { this.heads.classList.toggle('tight', tight); this.tight = tight; }
    if (renamed) {
      // a name that takes another number of lines moves its dot and its status line as well: then all of the
      // head as it was fades out over all of the head as it is
      for (const rec of renamed) {
        rec.all = rec.was.offsetHeight !== rec.el.offsetHeight;
        if (rec.all) rec.was.classList.add('all');
      }
    }
  }

  // A name that changes in place: the head as it was is drawn over the head as it is, with only its name and
  // its tag to be seen, where they were. It fades out, from what it showed of itself, while the new name fades in.
  headWas(rec, now) {
    rec.nb = rec.was ? 1 - at(rec.ne, now) : 1;
    if (rec.was) {
      rec.was.remove();
      rec.text.style.opacity = '';
      if (rec.tag) rec.tag.style.opacity = '';
    }
    const dot = el('span', { class: 'gHeadDot' });
    dot.style.background = rec.color;
    const line = el('span', { class: 'gHeadName' }, dot, el('span', { class: 'gHeadText', text: rec.name }));
    const was = el('button', { type: 'button', class: rec.cls + ' gHeadWas', tabindex: '-1', 'aria-hidden': 'true', inert: true },
      rec.tagText ? el('span', { class: 'gHeadTag', text: rec.tagText }) : null, line,
      rec.status != null ? el('span', { class: 'gHeadState', text: rec.status }) : null);
    was._gone = true;
    was.style.top = rec.top;
    was.style.paddingLeft = rec.pad;
    if (rec.tf) was.style.transform = rec.tf;
    was.style.setProperty('--heads-w', this.was.headW + 'px');  // laid out for the column as it was
    rec.el.after(was);
    rec.was = was;
    rec.all = false;
    rec.ne = (rec.ne || new Off()).set(now, 1, this.dur.fade, 3);
  }

  // What a step's mark is drawn from: a mark is drawn again when any of it changes.
  keep(rec, n, s, k) {
    rec.kind = s.kind; rec.color = n.color; rec.rowColor = n.rowColor; rec.icon = s.icon;
    rec.hollow = !!s.live && s.kind === 'verdict'; rec.mile = isMilestone(s);
    rec.r = n.r; rec.k = k;
    rec.it = n.inline ? n.inline.text : null; rec.iw = n.inline ? n.inline.w : 0; rec.idx = n.inline ? n.inline.dx : 0;
  }

  syncNodes(moves, now) {
    const geo = this.geo, story = this.story, dur = this.dur, live = this.live.nodes;
    const k = geo.k, LW = 2 * Math.min(k, 1.2), kOn = this.kOff.on;
    const q = this.matches ? this.matches.toLowerCase() : '';
    const epoch = this.model.timeMode + '|' + this.model.run.started;
    const marks = [], nodes = [], byRow = this.rowNodes;
    let fresh = null;
    byRow.length = geo.rows.length;
    for (let i = 0; i < byRow.length; i++) { if (byRow[i]) byRow[i].length = 0; else byRow[i] = []; }
    for (const n of geo.nodes) {
      const s = n.step;
      const mark = s.kind === 'activity' || s.kind === 'compress';
      const track = this.rowTracks[n.row];
      let rec = this.nodeRecs.get(n.id);
      if (rec && rec.mark !== mark) { live.delete(rec); this.drop(rec.g, false, now, rec.dim); rec = null; }
      if (!rec) {
        const g = S('g', { class: mark ? 'dMark' : 'dNode', 'data-step': n.id, tabindex: '-1', role: 'button' });
        rec = { id: n.id, g, n, mark, track, dx: null, e: null, ghost: null, dim: false, tf: '', op: '', ox: n.x, oy: n.y, born: this.pass, pass: 0 };
        this.drawNode(g, n, s, k, LW);
        this.keep(rec, n, s, k);
        this.nodeRecs.set(n.id, rec);
        // a new step fades in and grows into its place
        if (moves && this.inView(n.x)) {
          rec.e = new Off().set(Math.max(now, track.from), 1, dur.enter, 3);
          live.add(rec);
          (fresh || (fresh = [])).push(rec);
        }
      } else {
        const g = rec.g, old = rec.n;
        const seen = this.inView(old.x) || this.inView(n.x);
        rec.ox = old.x; rec.oy = old.y;
        if (old.x !== n.x) {
          if (moves && seen) rec.dx = pushed(rec.dx, now, old.x - n.x, dur.move);
          else if (rec.dx) rec.dx.snap();
        }
        const look = rec.kind !== s.kind || rec.color !== n.color || rec.rowColor !== n.rowColor || rec.icon !== s.icon
          || rec.hollow !== (!!s.live && s.kind === 'verdict') || rec.mile !== isMilestone(s);
        const shape = old.x !== n.x || old.y !== n.y || rec.r !== n.r || rec.k !== k
          || rec.it !== (n.inline ? n.inline.text : null) || rec.iw !== (n.inline ? n.inline.w : 0) || rec.idx !== (n.inline ? n.inline.dx : 0);
        if (look || shape) {
          let ghost = rec.ghost && rec.ghost.el.parentNode === g ? rec.ghost : null;
          if (look && moves && seen && !mark) {
            // another state: what the mark was fades out over what it is (a counter just counts on), and with
            // it a mark from before that is still fading over it
            ghost = { el: S('g', { class: 'dGhost', 'aria-hidden': 'true' }), x: old.x, y: old.y };
            ghost.el.append(...g.childNodes);
            this.fading.add({ el: ghost.el, x: new Off().set(now, 1, dur.fade, 3), base: 1, nrec: null, ox: 0, oy: 0 });
          }
          g.replaceChildren();
          this.drawNode(g, n, s, k, LW);
          if (ghost) {
            setA(ghost.el, 'transform', n.x !== ghost.x || n.y !== ghost.y ? `translate(${r2(n.x - ghost.x)} ${r2(n.y - ghost.y)})` : null);
            g.appendChild(ghost.el);
          }
          rec.ghost = ghost;
          this.keep(rec, n, s, k);
        }
        rec.n = n;
        rec.track = track;
        if (seen && (on(rec.dx) || on(rec.e) || on(track.off) || kOn)) live.add(rec);
      }
      // the label and the search's dimming, when what they are made of changed
      const agent = story.agentById.get(s.agent);
      const label = s.kind === 'batch' ? s.caption : (s.title || s.caption || '');
      const who = agent ? agent.name : '';
      const when = s.kind === 'verdict' && s.start != null ? s.start : s.t;
      if (rec.aL !== label || rec.aW !== who || rec.aT !== when || rec.aE !== epoch) {
        rec.g.setAttribute('aria-label', this.ariaFor(s));
        rec.aL = label; rec.aW = who; rec.aT = when; rec.aE = epoch;
      }
      this.setDim(rec, !!q && !this.matchesQuery(s, q));
      rec.pass = this.pass;
      (mark ? marks : nodes).push(rec.g);
      if (byRow[n.row]) byRow[n.row].push(rec);
    }
    for (const recs of byRow) {
      for (let i = 1; i < recs.length; i++) if (recs[i].n.x < recs[i - 1].n.x) { recs.sort((p, q2) => p.n.x - q2.n.x); break; }
    }
    // a new step among steps on their way comes in beside them: it goes with the nearest one on its left that
    // was there already, and so do its words, its connector and its row's line
    if (fresh) {
      for (const rec of fresh) {
        let by = null;
        for (let ci = rec.n.col; ci >= 0 && !by; ci--) {
          for (const id of geo.cols[ci].steps) {
            const other = this.nodeRecs.get(id);
            if (other && other.born !== this.pass) { by = other; break; }
          }
        }
        if (by && on(by.dx)) rec.dx = Object.assign(new Off(), by.dx);
      }
    }
    if (this.nodeRecs.size !== geo.nodes.length) {
      for (const [id, rec] of this.nodeRecs) {
        if (rec.pass === this.pass) continue;
        this.nodeRecs.delete(id);
        live.delete(rec);
        this.drop(rec.g, moves && this.inView(rec.n.x), now, rec.dim);
      }
    }
    inOrder(this.layers.marks, marks);
    inOrder(this.layers.nodes, nodes);
  }

  // A caption's lines, its time and its tag, as text elements (capPlace says where and how large).
  capBuild(rec) {
    const c = rec.c, g = rec.g;
    const text = (content, attrs) => { const node = S('text', attrs); node.textContent = content; g.appendChild(node); return node; };
    rec.lines = c.lines.map((line) => text(line, { 'font-weight': String(c.weight), fill: c.color }));
    rec.timeEl = c.time ? text(c.time, { fill: D.dim }) : null;
    rec.tagEl = c.tag ? text(c.tag, { fill: D.muted }) : null;
  }

  // Put a caption's words at a place: where the layout has them (kd 0), or on the way there while the graph
  // changes its size (kd: how much larger than the layout's it is drawn just now).
  capPlace(rec, x0, y0, kd) {
    const geo = this.geo, c = rec.c, k = geo.k + kd;
    const LH = 14.5 * k, x = f1(x0), size = f1(geo.FS.cap + 2 * kd);
    let y = y0 + LH * 0.72;
    for (const line of rec.lines) {
      line.setAttribute('x', x); line.setAttribute('y', f1(y)); line.setAttribute('font-size', size);
      y += LH;
    }
    if (rec.timeEl || rec.tagEl) {
      const TH = 12.5 * k;
      const ty = f1(rec.lines.length ? y - LH + TH * 0.95 : y0 + TH * 0.8);
      let tx = x0;
      if (rec.timeEl) {
        const fs = geo.FS.time + 1.6 * kd;
        rec.timeEl.setAttribute('x', f1(tx)); rec.timeEl.setAttribute('y', ty); rec.timeEl.setAttribute('font-size', f1(fs));
        tx += this.measure(c.time, `400 ${geo.FS.time.toFixed(2)}px ${SANS}`) * (fs / geo.FS.time) + 7;
      }
      if (rec.tagEl) {
        rec.tagEl.setAttribute('x', f1(tx)); rec.tagEl.setAttribute('y', ty); rec.tagEl.setAttribute('font-size', f1(geo.FS.tag + 1.6 * kd));
      }
    }
    rec.px = x0; rec.py = y0; rec.pk = k;
  }

  syncCaps(moves, now) {
    const geo = this.geo, dur = this.dur, live = this.live.caps, k = geo.k, kOn = this.kOff.on;
    const list = [];
    for (const c of geo.captions) {
      const nrec = this.nodeRecs.get(c.id) || null;
      // a caption stands by its step and goes where the step goes: its own way is only its place beside it
      const relx = c.x0 - (nrec ? nrec.n.x : 0), rely = c.y0 - (nrec ? nrec.n.y : 0);
      // (words that go to the other side of their step are other words: they do not pass over it)
      const sig = c.lines.join('\n') + '|' + (c.time || '') + '|' + (c.tag || '') + '|' + c.color + '|' + c.weight + '|' + c.side;
      const seen = this.inView(c.x0) || this.inView(c.x1);
      let rec = this.capRecs.get(c.id);
      if (!rec) {
        rec = { id: c.id, g: S('g', { class: 'dCap', 'data-step': c.id, 'aria-hidden': 'true' }), c, nrec, sig, relx, rely, rx: null, ry: null, e: null,
          lines: [], timeEl: null, tagEl: null, px: null, py: null, pk: null, loose: false, dim: false, tf: '', op: '', pass: 0 };
        this.capBuild(rec);
        this.capPlace(rec, c.x0, c.y0, 0);
        this.capRecs.set(c.id, rec);
        if (moves && seen) { rec.e = new Off().set(nrec ? Math.max(now, nrec.track.from) : now, 1, dur.cap, 3); live.add(rec); }
      } else {
        if (sig !== rec.sig) {
          const coming = at(rec.e, now);
          if (moves && seen && !rec.loose && coming < 1) {
            // other words: the old ones fade out where they stand by their step, from what they showed of
            // themselves (less than all when they were still coming in), and the new ones fade in
            const ghost = S('g', { class: 'dGhost', 'aria-hidden': 'true' });
            const old = rec.nrec;
            ghost._gone = true;
            ghost.append(...rec.g.childNodes);
            if (rec.tf) ghost.setAttribute('transform', rec.tf);
            this.layers.words.insertBefore(ghost, rec.g);
            this.fading.add({ el: ghost, x: new Off().set(now, 1, dur.fade, 3), base: (1 - coming) * (rec.dim ? 0.22 : 1), nrec: old,
              ox: at(rec.rx, now) - (old ? old.ox : 0), oy: at(rec.ry, now) - (old ? old.oy : 0) });
            rec.e = (rec.e || new Off()).set(now, 1, dur.fade, 3);
          } else rec.g.replaceChildren();
          if (rec.rx) rec.rx.snap();
          if (rec.ry) rec.ry.snap();
          rec.c = c;
          rec.sig = sig;
          this.capBuild(rec);
          this.capPlace(rec, c.x0, c.y0, 0);
        } else {
          if (moves && seen) {
            rec.rx = pushed(rec.rx, now, rec.relx - relx, dur.move);
            rec.ry = pushed(rec.ry, now, rec.rely - rely, dur.move);
          } else {
            if (rec.rx) rec.rx.snap();
            if (rec.ry) rec.ry.snap();
          }
          rec.c = c;
          if (rec.px !== c.x0 || rec.py !== c.y0 || rec.pk !== k) this.capPlace(rec, c.x0, c.y0, 0);
        }
        rec.nrec = nrec; rec.relx = relx; rec.rely = rely;
        if (seen && (on(rec.rx) || on(rec.ry) || on(rec.e) || kOn || (nrec && (on(nrec.dx) || on(nrec.track.off))))) live.add(rec);
      }
      this.setDim(rec, !!(nrec && nrec.dim));
      rec.pass = this.pass;
      list.push(rec.g);
    }
    if (this.capRecs.size !== geo.captions.length) {
      for (const [id, rec] of this.capRecs) {
        if (rec.pass === this.pass) continue;
        this.capRecs.delete(id);
        live.delete(rec);
        this.drop(rec.g, moves && (this.inView(rec.c.x0) || this.inView(rec.c.x1)), now, rec.dim);
      }
    }
    inOrder(this.layers.words, list);
  }

  syncLinks(moves, now) {
    const geo = this.geo, k = geo.k, sw = f1(2 * Math.min(k, 1.2) * 0.8);
    const keys = new Set(), list = [];
    this.posts.clear();
    for (const c of geo.connectors) {
      const base = c.id != null ? 'e' + c.id : c.from + '>' + c.to;
      let key = base;
      for (let i = 2; keys.has(key); i++) key = base + '#' + i;
      keys.add(key);
      const dash = c.dashed ? `${f1(3 * k)} ${f1(4 * k)}` : null;
      let rec = this.linkRecs.get(key);
      if (!rec) {
        rec = { key, path: S('path', { fill: 'none', 'stroke-linejoin': 'round' }), c, from: null, to: null, tf: null, tt: null, draw: null,
          post: null, away: 0, d: null, color: null, sw: null, dash: undefined, pass: 0 };
        this.linkRecs.set(key, rec);
        // a new connector is drawn in from its source: when that is there (a new row's comes in a moment later)
        if (moves && (this.inView(c.xf) || this.inView(c.xt))) {
          const source = this.rowTracks[c.rf];
          rec.draw = new Off().set(source ? Math.max(now, source.from) : now, 1, this.dur.draw, 1.5);
        }
      }
      if (rec.color !== c.color) { rec.path.setAttribute('stroke', c.color); rec.color = c.color; }
      if (rec.sw !== sw) { rec.path.setAttribute('stroke-width', sw); rec.sw = sw; }
      if (rec.dash !== dash) {
        setA(rec.path, 'stroke-dasharray', dash);
        setA(rec.path, 'stroke-opacity', c.dashed ? null : '.9');
        rec.dash = dash;
      }
      rec.c = c;
      // an end at a step that is not drawn has a post: it goes with the step at the other end, and glides the
      // way its place by that step changes (a post that is one no longer stays where it was last shown)
      const from = this.nodeRecs.get(c.from) || null, to = this.nodeRecs.get(c.to) || null;
      const by = from && to ? null : from || to;
      const away = !by ? 0 : from ? c.xt - by.n.x : c.xf - by.n.x;
      let post = rec.post;
      if (post && (!by || post.first !== !from)) { post.n.x = post.by.n.x + rec.away; post = null; }
      if (by) {
        if (!post) post = new Post(!from);
        else if (moves && (this.inView(c.xf) || this.inView(c.xt))) post.hx = this.slid(post.hx, now, rec.away + at(post.hx, now) - away);
        else if (post.hx) post.hx.snap();
        post.by = by;
        post.n.x = from ? c.xt : c.xf;
        const row = from ? c.rt : c.rf;
        let posts = this.posts.get(row);
        if (!posts) this.posts.set(row, posts = []);
        posts.push(post);
      }
      rec.from = from || to;
      rec.to = to || from;
      rec.post = post; rec.away = away;
      rec.tf = this.rowTracks[c.rf] || null;
      rec.tt = this.rowTracks[c.rt] || null;
      rec.pass = this.pass;
      this.live.links.add(rec);
      list.push(rec.path);
    }
    if (this.linkRecs.size !== list.length) {
      for (const [key, rec] of this.linkRecs) {
        if (rec.pass === this.pass) continue;
        this.linkRecs.delete(key);
        this.live.links.delete(rec);
        if (rec.post) rec.post.n.x = rec.post.by.n.x + rec.away;
        this.drop(rec.path, moves && (this.inView(rec.c.xf) || this.inView(rec.c.xt)), now, false);
      }
    }
    inOrder(this.layers.links, list);
  }

  // The pieces of the agents' lines. An end of a piece goes with what it stands by, a step or the now line, and
  // glides a short way of its own. A stretch drawn another way than it was (at work, waiting, not there)
  // changes in place: the line as it was fades out over the line as it is.
  syncSegs(moves, now, nowWas, nowAfter) {
    const geo = this.geo, dur = this.dur, k = geo.k, LW = 2 * Math.min(k, 1.2);
    const segs = geo.lineSegs, list = [], live = this.live.segs;
    const nowX = geo.now ? geo.now.x - 2 : null;
    const where = (A) => (A === NOW ? nowWas : A ? A.n.x + at(A.dx, now) : 0);
    for (let i0 = 0, i1 = 0; i0 < segs.length; i0 = i1) {
      const agent = segs[i0].agent;
      for (i1 = i0 + 1; i1 < segs.length && segs[i1].agent === agent; i1++);
      const count = i1 - i0;
      const track = this.tracks.get(agent) || null;
      const steps = track ? this.rowNodes[track.row] : null;
      // the end of a line at a step that is not drawn stands by the end of the connector there
      const posts = track ? this.posts.get(track.row) : null;
      const stand = (x) => {
        const own = standBy(steps, x);
        if (posts && !(own && Math.abs(own.n.x - x) < 0.01)) for (const post of posts) if (Math.abs(post.n.x - x) < 0.01) return post;
        return own;
      };
      const born = !!track && track.born === this.pass;
      let recs = this.lineRecs.get(agent);
      if (!recs) { recs = []; this.lineRecs.set(agent, recs); }
      recs.pass = this.pass;
      // the line as it is shown just now, and whether it is made of the same pieces as it will be
      let same = recs.length === count;
      const before = [];
      if (moves) {
        for (let j = 0; j < recs.length; j++) {
          const rec = recs[j], old = rec.seg;
          if (j < count && old.dashed !== segs[i0 + j].dashed) same = false;
          rec.s1 = where(rec.a1) + rec.r1 + at(rec.o1, now);
          rec.s2 = where(rec.a2) + rec.r2 + at(rec.o2, now);
          if (rec.s2 - rec.s1 >= 0.5 && rec.s1 < this.viewR && rec.s2 > this.viewL) {
            before.push({ a: rec.s1, b: rec.s2, key: (old.dashed ? 'd' : 's') + old.color, color: old.color, sw: rec.sw, dash: rec.dash, by: rec.a1 });
          }
        }
      }
      const after = [];
      let other = !same;
      for (let j = 0; j < count; j++) {
        const seg = segs[i0 + j];
        const rides = nowX != null && Math.abs(seg.x2 - nowX) < 0.01;
        const a1 = stand(seg.x1), a2 = rides ? NOW : stand(seg.x2);
        const r1 = seg.x1 - (a1 ? a1.n.x : 0), r2 = rides ? 0 : seg.x2 - (a2 ? a2.n.x : 0);
        const sw = f1(seg.dashed ? LW * 0.75 : LW), dash = seg.dashed ? `${f1(4 * k)} ${f1(3.5 * k)}` : null;
        const near = seg.x1 < this.viewR && seg.x2 > this.viewL;
        let rec = recs[j];
        if (!rec) {
          rec = { path: S('path', { fill: 'none' }), seg: null, track: null, a1: null, a2: null, r1: 0, r2: 0, o1: null, o2: null, s1: 0, s2: 0,
            e: null, d: null, tf: '', op: '', color: null, sw: null, dash: undefined };
          recs[j] = rec;
          // a new row's line comes in with the row
          if (moves && born && near) rec.e = new Off().set(Math.max(now, track.from), 1, dur.fade, 3);
        }
        if (moves && same && near) {
          // where each end is shown, against where it now belongs: a short way it glides, a long one it is there
          const w1 = rec.s1 - ((a1 ? a1.n.x + at(a1.dx, now) : 0) + r1);
          const w2 = rec.s2 - ((rides ? nowX + nowAfter : a2 ? a2.n.x + at(a2.dx, now) : 0) + r2);
          if (Math.abs(w1) > SLIDE || Math.abs(w2) > SLIDE) other = true;
          rec.o1 = this.slid(rec.o1, now, w1);
          rec.o2 = this.slid(rec.o2, now, w2);
        } else {
          if (rec.o1) rec.o1.snap();
          if (rec.o2) rec.o2.snap();
        }
        if (rec.color !== seg.color) { rec.path.setAttribute('stroke', seg.color); rec.color = seg.color; }
        if (rec.sw !== sw) { rec.path.setAttribute('stroke-width', sw); rec.sw = sw; }
        if (rec.dash !== dash) {
          setA(rec.path, 'stroke-dasharray', dash);
          setA(rec.path, 'stroke-opacity', seg.dashed ? '.55' : null);
          setA(rec.path, 'stroke-linecap', seg.dashed ? null : 'round');
          rec.dash = dash;
        }
        live.add(rec);
        rec.seg = seg; rec.track = track; rec.a1 = a1; rec.a2 = a2; rec.r1 = r1; rec.r2 = r2;
        if (moves && near) {
          const a = seg.x1 + at(a1 && a1.dx, now) + at(rec.o1, now);
          const b = seg.x2 + (rides ? nowAfter : at(a2 && a2.dx, now)) + at(rec.o2, now);
          if (b - a >= 0.5) after.push({ a, b, key: (seg.dashed ? 'd' : 's') + seg.color, dash, by: a1 });
        }
        list.push(rec.path);
      }
      for (let j = count; j < recs.length; j++) { live.delete(recs[j]); recs[j].path.remove(); }
      recs.length = count;
      // another line between the steps: what it was fades out over what it is
      if (moves && other && !born) this.lineGhosts(restyled(before, after, 7.5 * k), segs[i0].y, track, LW, now);
    }
    if (this.lineRecs.size) {
      for (const [agent, recs] of this.lineRecs) {
        if (recs.pass === this.pass) continue;
        this.lineRecs.delete(agent);
        for (const rec of recs) { live.delete(rec); rec.path.remove(); }
      }
    }
    inOrder(this.layers.lines, list);
  }

  // An end of a piece shown `away` from where it now belongs goes there from where it is.
  slid(off, now, away) {
    if (Math.abs(away) > SLIDE) { if (off) off.snap(); return off; }
    const delta = away - at(off, now);
    return Math.abs(delta) < 0.01 ? off : pushed(off, now, delta, this.dur.move);
  }

  // Stretches of a row's line as they were, each on a cover of the background's colour that hides the line
  // under it: fading out, they show the new line come as the old one goes. They lie over all the lines and
  // under the connectors, the later ones under the earlier ones, and go with their row and with the step
  // their line stands by.
  lineGhosts(stretches, y, track, LW, now) {
    const layer = this.layers.links;
    for (const st of stretches) {
      if (st.b < this.viewL || st.a > this.viewR) continue;
      const g = S('g', { class: 'dGhost', 'aria-hidden': 'true' });
      const d = `M${f1(st.a)} ${f1(y)}H${f1(st.b)}`, old = st.old;
      g._gone = true;
      g.appendChild(S('path', { d, fill: 'none', stroke: D.bg, 'stroke-width': f1(LW + 2) }));
      if (old) {
        g.appendChild(S('path', { d, fill: 'none', stroke: old.color, 'stroke-width': old.sw, 'stroke-dasharray': old.dash,
          'stroke-dashoffset': old.dash ? f1(st.a - old.a) : null, 'stroke-opacity': old.dash ? '.55' : null }));
      }
      layer.insertBefore(g, layer.firstChild);
      this.fading.add({ el: g, x: new Off().set(track ? Math.max(now, track.from) : now, 1, this.dur.fade, 3), base: 1, nrec: null, ox: 0, oy: 0,
        track, by: st.by || null, dx0: at(st.by && st.by.dx, now), tf: null });
    }
  }

  // The way the steps of the column at a place are on, for a new thing there that goes with them.
  colOff(x) {
    const cols = this.geo.cols;
    let lo = 0, hi = cols.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (cols[mid].x < x - 0.01) lo = mid + 1; else hi = mid; }
    if (lo >= cols.length || cols[lo].x > x + 0.01) return null;
    for (const id of cols[lo].steps) {
      const rec = this.nodeRecs.get(id);
      if (rec && on(rec.dx)) return Object.assign(new Off(), rec.dx);
    }
    return null;
  }

  // The ruler's times: one element for each time it writes.
  syncRuler(moves, now) {
    const geo = this.geo, dur = this.dur, size = f1(10 * Math.min(geo.k, 1.15));
    const y = geo.ruler.length ? geo.ruler[0].y : null;
    if (moves && y != null && this.rulerY != null && y !== this.rulerY) this.rulerOff.push(now, this.rulerY - y, dur.move);
    this.rulerY = y;
    const list = [];
    for (const mark of geo.ruler) {
      let rec = this.markRecs.get(mark.text);
      if (!rec) {
        rec = { text: mark.text, el: T(mark.x, mark.y, mark.text, { class: 'dRuler', 'font-size': size, 'text-anchor': 'middle', fill: '#59616C' }),
          mark, ox: null, e: null, size, x: f1(mark.x), y: f1(mark.y), op: '', pass: 0 };
        this.markRecs.set(mark.text, rec);
        if (moves && this.inView(mark.x)) { rec.e = new Off().set(now, 1, dur.cap, 3); rec.ox = this.colOff(mark.x); }
      } else {
        if (rec.mark.x !== mark.x) {
          if (moves && (this.inView(mark.x) || this.inView(rec.mark.x))) rec.ox = pushed(rec.ox, now, rec.mark.x - mark.x, dur.move);
          else if (rec.ox) rec.ox.snap();
        }
        if (rec.size !== size) { rec.el.setAttribute('font-size', size); rec.size = size; }
        rec.mark = mark;
      }
      rec.pass = this.pass;
      this.live.marks.add(rec);
      list.push(rec.el);
    }
    if (this.markRecs.size !== list.length) {
      for (const [text, rec] of this.markRecs) {
        if (rec.pass === this.pass) continue;
        this.markRecs.delete(text);
        this.live.marks.delete(rec);
        this.drop(rec.el, moves && this.inView(rec.mark.x), now, false);
      }
    }
    return list;
  }

  // The now line, its clock and what comes next.
  syncNow(moves, now) {
    const geo = this.geo, nw = geo.now, dur = this.dur;
    let rec = this.nowRec;
    if (!nw) {
      if (rec) {
        for (const node of [rec.line, rec.clock, rec.next, rec.old]) if (node) this.drop(node, moves, now, false);
        if (rec.deco) rec.deco.el.remove();
        this.nowRec = null;
        this.live.now = false;
      }
      return [];
    }
    if (!rec) {
      rec = this.nowRec = {
        line: S('path', { class: 'dNow', stroke: D.worker, 'stroke-opacity': '.45', 'stroke-width': '1', fill: 'none' }),
        clock: S('text', { class: 'dNowClock', fill: D.worker, 'fill-opacity': '.85', 'text-anchor': 'middle' }),
        next: null, old: null, nw, ya: null, yb: null, e: null, ne: null, ob: 1, label: null, text: '',
        d: null, cx: '', cy: '', cs: '', nx: '', ny: '', ns: '', op: '', nop: '',
      };
      if (moves) rec.e = new Off().set(now, 1, dur.fade, 3);
    } else if (moves) {
      rec.ya = pushed(rec.ya, now, rec.nw.ya - nw.ya, dur.move);
      rec.yb = pushed(rec.yb, now, rec.nw.yb - nw.yb, dur.move);
    }
    rec.nw = nw;
    if (rec.label !== nw.label) { rec.clock.textContent = nw.label; rec.label = nw.label; }
    const text = nw.next ? nw.next.text : '';
    if (text !== rec.text) {
      // other words about what comes next: the old fade out, from what they showed of themselves, as the new
      // fade in, both going with the line
      const shown = 1 - at(rec.ne, now);
      if (rec.old) { rec.old.remove(); rec.old = null; }
      if (rec.next) {
        if (moves && text) { rec.old = rec.next; rec.old._gone = true; rec.old.setAttribute('class', 'dGhost'); rec.ob = shown; }
        else this.drop(rec.next, moves, now, false);
      }
      rec.next = text ? T(0, 0, text, { class: 'dNext', fill: D.dim }) : null;
      if (moves && text) rec.ne = (rec.ne || new Off()).set(now, 1, dur.fade, 3);
      else if (rec.ne) rec.ne.snap();
      rec.text = text;
      rec.nx = rec.ny = rec.ns = rec.nop = '';
    }
    // what stands on the line's top (the New Year star) comes and goes with the mood, and the line starts under it
    const deco = this.nowDeco;
    if (rec.deco !== deco) { if (rec.deco) rec.deco.el.remove(); rec.deco = deco || null; rec.dop = null; }
    this.live.now = true;
    const list = rec.next ? [rec.line, rec.clock, rec.next] : [rec.line, rec.clock];
    if (deco) list.push(deco.el);
    return list;
  }

  // The ring around the selected step.
  syncRing() {
    const rec = this.sel ? this.nodeRecs.get(this.sel) : null;
    if (!rec) {
      if (this.ringEl) this.ringEl.remove();
      this.ringEl = null; this.ringOf = null; this.ringSig = '';
      return;
    }
    const n = rec.n, k = this.geo.k;
    const sig = [n.x, n.y, n.r, k, n.step.kind === 'activity'].join('|');
    if (this.ringOf !== rec || this.ringSig !== sig || !this.ringEl) {
      const ring = this.ring(n, n.step, k);
      if (rec.tf) ring.setAttribute('transform', rec.tf);
      if (this.ringEl) this.ringEl.replaceWith(ring);
      else this.layers.over.insertBefore(ring, this.layers.over.firstChild);
      this.ringEl = ring; this.ringOf = rec; this.ringSig = sig;
    }
  }

  // The one step the Tab key stops at: the one last focused, else the selected one, else the latest.
  syncTab() {
    const geo = this.geo;
    let id = this.focusId && this.nodeRecs.has(this.focusId) ? this.focusId : '';
    if (!id && geo.nodes.length) id = this.sel && this.nodeRecs.has(this.sel) ? this.sel : geo.nodes[geo.nodes.length - 1].id;
    const rec = id ? this.nodeRecs.get(id) : null;
    const g = rec ? rec.g : null;
    if (g === this.tabEl) return;
    if (this.tabEl && !this.tabEl._gone) this.tabEl.setAttribute('tabindex', '-1');
    if (g) g.setAttribute('tabindex', '0');
    this.tabEl = g;
  }

  // One frame of everything that moves: each thing where it is at that time. False when all has arrived.
  step(now) {
    const geo = this.geo;
    if (!geo || !this.layers) return false;
    if (now !== Infinity) { if (now < this.lastT) now = this.lastT; this.lastT = now; }
    const live = this.live, box = this.scroll;
    // somebody moved the view while the page's own scroll was on its way: it ends where they put it
    if (this.scrollOff.on && now !== Infinity && !this.drag && !this.ownScroll()) this.setFollow(false);

    for (const track of live.rows) {
      track.d = r2(track.off.at(now));
      if (!track.off.on) { track.d = 0; live.rows.delete(track); }
    }
    const kd = this.kOff.at(now), kk = kd ? (geo.k + kd) / geo.k : 1, kOn = this.kOff.on;
    const nowV = this.nowOff.at(now), nowOn = this.nowOff.on;
    const rulerV = this.rulerOff.at(now), rulerOn = this.rulerOff.on;
    if (this.sized) {
      // the names' size, and the names' column on its way to its width: the graph stands beside it, so it goes along
      const nv = this.nameOff.at(now), hv = this.headOff.at(now), gliding = this.headOff.on;
      const size = nv ? (geo.nameSize + nv).toFixed(2) + 'px' : geo.nameSize.toFixed(1) + 'px';
      if (size !== this.nameSize) { this.heads.style.setProperty('--name-size', size); this.nameSize = size; }
      this.size(this.heads, 'headsW', 'width', Math.round(this.headWidth() + hv) + 'px');
      if (gliding !== this.gliding) { this.heads.classList.toggle('gliding', gliding); this.row.classList.toggle('gliding', gliding); this.gliding = gliding; }
      this.sized = this.nameOff.on || gliding;
    }

    for (const rec of live.heads) {
      const d = rec.track.d, e = at(rec.e, now), se = at(rec.se, now), ne = rec.was ? at(rec.ne, now) : 0;
      const tf = d ? `translateY(calc(-50% + ${d}px))` : '';
      if (tf !== rec.tf) { rec.el.style.transform = tf; rec.tf = tf; if (rec.was) rec.was.style.transform = tf; }
      const op = e ? String(r3(1 - e)) : ne && rec.all ? String(r3(1 - ne)) : '';
      if (op !== rec.op) { rec.el.style.opacity = op; rec.op = op; }
      if (rec.ghost) {
        if (se) { rec.ghost.style.opacity = String(r3(se * rec.sb)); rec.state.style.opacity = String(r3(1 - se)); }
        else { rec.ghost.remove(); rec.ghost = null; rec.el.style.minWidth = ''; if (rec.state) rec.state.style.opacity = ''; }
      }
      if (rec.was) {
        if (!rec.all) {
          const shown = ne ? String(r3(1 - ne)) : '';
          rec.text.style.opacity = shown;
          if (rec.tag) rec.tag.style.opacity = shown;
        }
        if (ne) rec.was.style.opacity = String(r3(ne * rec.nb));
        else { rec.was.remove(); rec.was = null; rec.all = false; }
      }
      if (!on(rec.e) && !on(rec.se) && !rec.ghost && !rec.was && !on(rec.track.off)) live.heads.delete(rec);
    }

    const tip = this.tip;
    for (const rec of live.nodes) {
      const n = rec.n, track = rec.track;
      const dx = at(rec.dx, now), dy = track.d, e = at(rec.e, now);
      const s = kk * (1 - GROW * e);
      const tf = s !== 1 ? `translate(${r2(n.x + dx)} ${r2(n.y + dy)}) scale(${r3(s)}) translate(${r2(-n.x)} ${r2(-n.y)})`
        : dx || dy ? `translate(${r2(dx)} ${dy})` : '';
      if (tf !== rec.tf) {
        setA(rec.g, 'transform', tf || null);
        rec.tf = tf;
        if (rec === this.ringOf && this.ringEl) setA(this.ringEl, 'transform', tf || null);
      }
      const op = e ? String(r3((1 - e) * (rec.dim ? 0.22 : 1))) : '';
      if (op !== rec.op) { rec.g.style.opacity = op; rec.op = op; }
      if (rec.id === this.hover && !tip.hidden) { tip.style.left = f1(n.x + dx) + 'px'; tip.style.top = f1(n.y + dy) + 'px'; }
      if (!on(rec.dx) && !on(rec.e) && !on(track.off) && !kOn) live.nodes.delete(rec);
    }

    for (const rec of live.caps) {
      const c = rec.c, nrec = rec.nrec;
      const dx = (nrec ? at(nrec.dx, now) : 0) + at(rec.rx, now), dy = (nrec ? nrec.track.d : 0) + at(rec.ry, now);
      const e = at(rec.e, now);
      let tf = '';
      if (kd) { this.capPlace(rec, c.x0 + dx, c.y0 + dy, kd); rec.loose = true; }
      else {
        if (rec.loose) { this.capPlace(rec, c.x0, c.y0, 0); rec.loose = false; }
        if (dx || dy) tf = `translate(${r2(dx)} ${r2(dy)})`;
      }
      if (tf !== rec.tf) { setA(rec.g, 'transform', tf || null); rec.tf = tf; }
      const op = e ? String(r3((1 - e) * (rec.dim ? 0.22 : 1))) : '';
      if (op !== rec.op) { rec.g.style.opacity = op; rec.op = op; }
      if (!on(rec.rx) && !on(rec.ry) && !on(rec.e) && !kOn && !(nrec && (on(nrec.dx) || on(nrec.track.off)))) live.caps.delete(rec);
    }

    for (const rec of live.links) {
      const c = rec.c, from = rec.from, to = rec.to, post = rec.post;
      const fx = at(post && post.first ? post : from && from.dx, now), tx = at(post && !post.first ? post : to && to.dx, now);
      const fy = rec.tf ? rec.tf.d : 0, ty = rec.tt ? rec.tt.d : 0;
      const p = rec.draw ? 1 - rec.draw.at(now) : 1;
      const d = fx || tx || fy || ty || kd || p < 1
        ? linkPath(c.xf + fx, c.yf + fy, c.xt + tx, c.yt + ty, c.rf === c.rt, c.atSource, c.rr * kk, p)
          + (c.arrow && p >= 1 ? arrowOf(c.xf + fx, c.yf + fy, c.xt + tx, c.yt + ty, c.atSource, this.geo.k * kk) : '') : c.d;
      if (d !== rec.d) { rec.path.setAttribute('d', d); rec.d = d; }
      if (!on(rec.draw) && !on(post) && !kOn && !(from && on(from.dx)) && !(to && on(to.dx)) && !(rec.tf && on(rec.tf.off)) && !(rec.tt && on(rec.tt.off))) live.links.delete(rec);
    }

    for (const rec of live.segs) {
      const seg = rec.seg, track = rec.track, a1 = rec.a1, a2 = rec.a2;
      const x1 = seg.x1 + at(a1 && a1.dx, now) + at(rec.o1, now);
      const x2 = seg.x2 + (a2 === NOW ? nowV : at(a2 && a2.dx, now)) + at(rec.o2, now);
      // a line at work that the now line has not yet reached is not there yet
      const d = x2 >= x1 ? `M${f1(x1)} ${f1(seg.y)}H${f1(x2)}` : '';
      if (d !== rec.d) { rec.path.setAttribute('d', d); rec.d = d; }
      const tf = track && track.d ? `translate(0 ${track.d})` : '';
      if (tf !== rec.tf) { setA(rec.path, 'transform', tf || null); rec.tf = tf; }
      const e = at(rec.e, now), op = e ? String(r3(1 - e)) : '';
      if (op !== rec.op) { rec.path.style.opacity = op; rec.op = op; }
      if (!on(rec.o1) && !on(rec.o2) && !on(rec.e) && !(a2 === NOW && nowOn) && !on(a1 && a1.dx) && !on(a2 && a2.dx) && !(track && on(track.off))) live.segs.delete(rec);
    }

    for (const rec of live.marks) {
      const x = f1(rec.mark.x + at(rec.ox, now)), y = f1(rec.mark.y + rulerV), e = at(rec.e, now);
      if (x !== rec.x) { rec.el.setAttribute('x', x); rec.x = x; }
      if (y !== rec.y) { rec.el.setAttribute('y', y); rec.y = y; }
      const op = e ? String(r3(1 - e)) : '';
      if (op !== rec.op) { rec.el.style.opacity = op; rec.op = op; }
      if (!on(rec.ox) && !on(rec.e) && !rulerOn) live.marks.delete(rec);
    }

    if (live.now) {
      const rec = this.nowRec;
      if (!rec) live.now = false;
      else {
        const nw = rec.nw, main = this.rowTracks[geo.main] || null;
        const x = nw.x + nowV, ya = nw.ya + at(rec.ya, now);
        const deco = rec.deco;
        const d = nowPath(x, ya + (deco ? deco.h : 0), nw.yb + at(rec.yb, now), nw.cuts);
        if (d !== rec.d) { rec.line.setAttribute('d', d); rec.d = d; }
        if (deco) deco.place(x, ya);
        const cx = f1(x), cy = f1(ya - 5), cs = f1(geo.FS.time);
        if (cx !== rec.cx) { rec.clock.setAttribute('x', cx); rec.cx = cx; }
        if (cy !== rec.cy) { rec.clock.setAttribute('y', cy); rec.cy = cy; }
        if (cs !== rec.cs) { rec.clock.setAttribute('font-size', cs); rec.cs = cs; }
        const e = at(rec.e, now), ne = at(rec.ne, now);
        const op = e ? String(r3(1 - e)) : '';
        if (op !== rec.op) { rec.line.style.opacity = op; rec.clock.style.opacity = op; rec.op = op; }
        if (deco && op !== rec.dop) { deco.el.style.opacity = op; rec.dop = op; }
        if (rec.next && nw.next) {
          const nx = f1(nw.next.x + nowV), ny = f1(nw.next.y + (main ? main.d : 0) + geo.FS.tag * 0.35), ns = f1(geo.FS.tag);
          if (nx !== rec.nx || ny !== rec.ny || ns !== rec.ns) {
            for (const node of rec.old ? [rec.next, rec.old] : [rec.next]) { node.setAttribute('x', nx); node.setAttribute('y', ny); node.setAttribute('font-size', ns); }
            rec.nx = nx; rec.ny = ny; rec.ns = ns;
          }
          const nop = e || ne ? String(r3((1 - e) * (1 - ne))) : '';
          if (nop !== rec.nop) { rec.next.style.opacity = nop; rec.nop = nop; }
          if (rec.old) rec.old.style.opacity = String(r3((1 - e) * ne * rec.ob));
        }
        if (rec.old && !ne) { rec.old.remove(); rec.old = null; }
        live.now = nowOn || on(rec.ya) || on(rec.yb) || on(rec.e) || on(rec.ne) || !!(main && on(main.off));
      }
    }

    for (const fade of this.fading) {
      const a = fade.x.at(now);
      if (!fade.x.on) { fade.el.remove(); this.fading.delete(fade); continue; }
      fade.el.style.opacity = String(r3(a * fade.base));
      const nrec = fade.nrec, track = fade.track;
      if (nrec) fade.el.setAttribute('transform', `translate(${r2(fade.ox + nrec.n.x + at(nrec.dx, now))} ${r2(fade.oy + nrec.n.y + nrec.track.d)})`);
      else if (track) {
        const dx = fade.by ? r2(at(fade.by.dx, now) - fade.dx0) : 0;
        const tf = dx || track.d ? `translate(${dx} ${track.d})` : '';
        if (tf !== fade.tf) { setA(fade.el, 'transform', tf || null); fade.tf = tf; }
      }
    }

    if (this.tipLive) {
      const a = this.tipTarget + this.tipOff.at(now);
      if (this.tipOff.on) tip.style.opacity = String(r3(a));
      else {
        tip.style.opacity = '';
        if (!this.tipTarget) tip.hidden = true;
        this.tipLive = false;
      }
    }

    // last, when all else is written: the view on its way to where Follow wants it
    if (this.scrollOff.on) {
      box.scrollLeft = this.scrollGoal + this.scrollOff.at(now);
      this.own.left = box.scrollLeft;
    }
    // back from where a docked answer had it: the room at the drawing's right goes once the view has arrived
    if (this.room > this.cover && !this.scrollOff.on) this.trimRoom();

    const going = live.rows.size > 0 || live.heads.size > 0 || live.nodes.size > 0 || live.caps.size > 0 || live.links.size > 0 || live.segs.size > 0
      || live.marks.size > 0 || live.now || this.fading.size > 0 || this.sized || this.tipLive || this.scrollOff.on || kOn || nowOn || rulerOn;
    if (this.mascot && now !== Infinity) this.mascot.graphFrame(now);  // it goes along with the graph; a trip waits for rest
    return going;
  }

  drawNode(g, n, s, k, LW) {
    const { x, y, r } = n;
    const color = n.color;
    const hit = S('circle', { cx: f1(x), cy: f1(y), r: f1(Math.max(r + 5, 11)), fill: 'transparent' });
    if (s.kind === 'activity') {
      const dc = n.rowColor;
      g.appendChild(S('rect', { x: f1(x - 7.5 * k), y: f1(y - 5 * k), width: f1(15 * k), height: f1(10 * k), rx: f1(5 * k), fill: D.bg, stroke: dc,
        'stroke-opacity': '.55', 'stroke-width': '1' }));
      for (const i of [-1, 0, 1]) g.appendChild(S('circle', { cx: f1(x + i * 3.4 * k), cy: f1(y), r: f1(1.5 * k), fill: dc }));
      this.inlineText(g, n, x + 8 * k, k);
      g.appendChild(S('rect', { x: f1(x - 9 * k), y: f1(y - 9 * k), width: f1(n.inline.dx + n.inline.w + 12 * k), height: f1(18 * k), fill: 'transparent' }));
      return;
    }
    if (s.kind === 'compress') {
      const rc = r;
      g.appendChild(S('circle', { cx: f1(x), cy: f1(y), r: f1(rc), fill: D.bg }));
      g.appendChild(placedIcon('nnfc', 12 * k, D.muted, x - 6 * k, y - 6 * k));
      if (n.inline.text) this.inlineText(g, n, x + rc, k);
      g.appendChild(S('rect', { x: f1(x - rc - 2), y: f1(y - rc - 2), width: f1(n.inline.dx + n.inline.w + rc + 6), height: f1(2 * rc + 4), fill: 'transparent' }));
      return;
    }
    if (s.kind === 'test') g.appendChild(S('circle', { cx: f1(x), cy: f1(y), r: f1(r), fill: color }));
    else if (s.kind === 'end') {
      g.appendChild(S('circle', { cx: f1(x), cy: f1(y), r: f1(r), fill: D.bg, stroke: color, 'stroke-width': f1(LW * 1.25) }));
      g.appendChild(placedIcon(s.icon && s.icon !== 'done' ? s.icon : 'ok', 13 * k, color, x - 6.5 * k, y - 6.5 * k));
    } else if (isMilestone(s)) {
      g.appendChild(S('circle', { cx: f1(x), cy: f1(y), r: f1(r), fill: D.bg, stroke: color, 'stroke-width': f1(LW),
        'stroke-dasharray': s.kind === 'skip' ? `${f1(3.2 * k)} ${f1(2.4 * k)}` : null }));
      const hollow = s.live && s.kind === 'verdict';
      const name = s.kind === 'batch' ? 'batch' : s.kind === 'split' ? 'spawn' : s.icon || 'unknown';
      if (!hollow) g.appendChild(placedIcon(name, 12 * k, color, x - 6 * k, y - 6 * k));
    } else {
      g.appendChild(S('circle', { cx: f1(x), cy: f1(y), r: f1(r), fill: D.bg, stroke: color, 'stroke-width': f1(LW) }));
    }
    g.appendChild(hit);
  }

  inlineText(g, n, from, k) {
    const geo = this.geo;
    const fs = geo.FS.tag;
    g.appendChild(S('rect', { x: f1(from), y: f1(n.y - fs * 0.7), width: f1(Math.max(0, n.x + n.inline.dx - from + n.inline.w + 4)), height: f1(fs * 1.4), fill: D.bg }));
    g.appendChild(T(n.x + n.inline.dx, n.y + fs * 0.35, n.inline.text, { 'font-size': f1(fs), fill: D.muted }));
  }

  ring(n, s, k) {
    if (s.kind === 'activity') {
      return S('rect', { class: 'dSel', x: f1(n.x - 10 * k), y: f1(n.y - 8 * k), width: f1(20 * k), height: f1(16 * k), rx: f1(8 * k), fill: 'none', stroke: '#FFFFFF', 'stroke-width': '2' });
    }
    return S('circle', { class: 'dSel', cx: f1(n.x), cy: f1(n.y), r: f1(n.r + 4), fill: 'none', stroke: '#FFFFFF', 'stroke-width': '2' });
  }

  ariaFor(s) {
    const agent = this.story.agentById.get(s.agent);
    const who = agent ? agent.name : '';
    const when = this.handlers.timeLabel(s.kind === 'verdict' && s.start != null ? s.start : s.t);
    return [s.kind === 'batch' ? s.caption : (s.title || s.caption || ''), who, when].filter(Boolean).join(', ');
  }

  // The hover card: the step's title, one sentence, the agent and the time.
  renderTip() {
    const tip = this.tip;
    const story = this.story;
    const rec = this.hover && this.geo ? this.nodeRecs.get(this.hover) : null;
    if (!rec || !story) { this.showTip(false); return; }
    const n = rec.n, s = n.step;
    const agent = story.agentById.get(s.agent);
    const modelAgent = agent ? this.model.agents.get(agent.id) : null;
    const who = agent ? [agent.name, subagentOf(this.model, modelAgent)].filter(Boolean).join(' · ') : '';
    const when = s.kind === 'verdict' && s.start != null
      ? this.handlers.timeLabel(s.start) + (s.live ? ' → now' : ' → ' + this.handlers.timeLabel(s.t))
      : this.handlers.timeLabel(s.t) + (s.kind === 'activity' && s.t1 != null && s.t1 - s.t >= 1 ? ' → ' + this.handlers.timeLabel(s.t1) : '');
    const title = s.kind === 'batch' ? s.caption : (s.title || s.caption || '');
    const meta = [who, when].filter(Boolean).join(' · ');
    const sig = title + '\n' + (s.explain || '') + '\n' + meta;
    if (sig !== this.tipSig) {
      tip.replaceChildren(el('div', { class: 'gTipTitle', text: title }),
        s.explain ? el('div', { class: 'gTipText', text: s.explain }) : '',
        el('div', { class: 'gTipMeta', text: meta }));
      this.tipSig = sig;
    }
    // by its step, also while the step is on its way
    tip.style.left = f1(n.x + at(rec.dx, this.lastT)) + 'px';
    tip.style.top = f1(n.y + rec.track.d) + 'px';
    tip.classList.toggle('below', n.y < 160);
    tip.classList.toggle('left', n.x > this.geo.svgW - 260);
    this.showTip(true);
  }

  // The card comes and goes with a short fade.
  showTip(show) {
    const tip = this.tip, target = show ? 1 : 0;
    if (target === this.tipTarget) return;
    if (still()) {
      this.tipOff.snap();
      this.tipTarget = target;
      this.tipLive = false;
      tip.style.opacity = '';
      tip.hidden = !show;
      return;
    }
    const now = this.clock();
    const shown = tip.hidden ? 0 : this.tipTarget + this.tipOff.at(now);
    this.tipTarget = target;
    this.tipOff.set(now, shown - target, DUR.tip, 3);
    if (show) { tip.style.opacity = String(r3(shown)); tip.hidden = false; }
    this.tipLive = true;
    this.start();
  }

  renderControls() {
    const mode = this.caps ? this.handlers.settings().captions : '';
    const sig = this.follow + '|' + this.fit + '|' + mode;
    if (sig === this.ctlSig) return;
    this.ctlSig = sig;
    const c = this.ctl;
    c.follow.setAttribute('aria-pressed', this.follow ? 'true' : 'false');
    c.follow.classList.toggle('on', this.follow);
    c.fit.setAttribute('aria-pressed', this.fit ? 'true' : 'false');
    c.fit.classList.toggle('on', this.fit);
    if (this.caps) {
      for (const button of this.caps.querySelectorAll('[data-captions]')) {
        button.setAttribute('aria-pressed', button.dataset.captions === mode ? 'true' : 'false');
        button.classList.toggle('on', button.dataset.captions === mode);
      }
    }
  }

  // ---- for tests and screenshots ----------------------------------------------------------------------
  geometry() {
    // laid out again here, it is drawn again (and followed) too: the page never shows another layout than this
    // one, and a scroll the browser clamps meanwhile is judged against the canvas it clamped to. What is on its
    // way arrives: this is the graph as it is, not as it looks just now.
    if (this.update(false)) {
      this.draw();
      if (this.follow && !this.drag) this.followNow(true);
      this.jumped = false;
    }
    this.finish();
    const geo = this.geo;
    if (!geo) return null;
    return {
      k: geo.k, level: geo.level, hover: geo.hover, fit: geo.fit, svgW: geo.svgW, totalH: geo.totalH, headWidth: this.headWidth(),
      nodes: geo.nodes.map((n) => ({ id: n.id, kind: n.step.kind, row: n.row, col: n.col, x: n.x, y: n.y, r: n.r, t: n.step.t,
        agent: n.step.agent, count: n.step.count || null, inline: n.inline ? { text: n.inline.text, x0: n.x, x1: n.x + n.inline.dx + n.inline.w } : null })),
      captions: geo.captions.map((c) => ({ id: c.id, x0: c.x0, y0: c.y0, x1: c.x1, y1: c.y1, lines: c.lines, time: c.time, tag: c.tag })),
      connectors: geo.connectors.map((c) => ({ from: c.from, to: c.to, kind: c.kind, vx: c.vx, vy0: c.vy0, vy1: c.vy1, hy: c.hy, hx0: c.hx0, hx1: c.hx1, d: c.d })),
      lines: geo.lineSegs.map((l) => ({ agent: l.agent, x1: l.x1, x2: l.x2, y: l.y, dashed: l.dashed })),
      ruler: geo.ruler.map((r) => ({ x: r.x, t: r.t, text: r.text })),
      cols: geo.cols, rows: geo.rows.map((r) => ({ id: r.agent.id, role: r.agent.role, name: r.agent.name, depth: r.depth, y: r.y })),
      now: geo.now ? { x: geo.now.x, next: geo.now.next ? geo.now.next.text : null } : null, start: this.story.start,
    };
  }
}

export { clockText };
