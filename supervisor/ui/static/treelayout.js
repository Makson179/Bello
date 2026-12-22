// Where everything of the tree view stands, from the story (story.js) alone. No DOM: tree.js draws it, tests read it.
//
// The tree lies along the time axis. Its trunk is the coder and runs to the right from the edge of the ground; a check
// is a limb, up from the trunk (the completion review, the supervisor, cheap triage) or down from it (the adversary, the
// findings checker), with its own steps on it and its verdict at its end; a helper is a limb that goes along beside the
// trunk while it works. Leaves show a check that passed or work that finished, a bare limb one that was sent back, and
// the crown grows when the run completes. Numbers are px: x from the edge of the ground, y from the trunk's middle, up
// is negative.
//
// Two rules hold everywhere. Steps are placed in the order of their times and none stands left of an earlier one
// (steps of different agents within a few seconds may share an x). And what stands stays where it is while the run goes
// on: a step, a limb and its words get their places when they come, free of all that is there by then, and what comes
// later goes further right until it has room. So a tree that grew step by step equals one drawn at once.

import { STEP, Rng, clamp, curve, ease, wiggle } from './treemath.js';
import { TRUNK, axisAt, coreAt } from './treeform.js';
import { WOOD, knotOf } from './treeknots.js';
import { sizeOf } from './treenodes.js';
import { COLOR } from './treepaint.js';

const SHARE = 3;            // steps of different agents within this many seconds may share an x
const ORDER = 7;            // px from a step to the next one in time on another part of the tree, at least
const FIRST = 38;           // where the first step stands
const FOOT = [6, 40];       // how far the wood of a limb reaches to the left and to the right of where it leaves the trunk
const JOINT = 26;           // px the joint is long where a revision coder took over
const TIP = 54;             // how far the trunk goes on past its last step while the run goes on
const WORDS = 160;          // px a caption is wide, as a rule
const LANES = 9;            // px the strands of the limbs below take under the trunk on their way from the roots:
const LANE_R = 1.7, LANE_GAP = 2.2;   // two thin ones of each role, how thick and how far apart
const LINE_H = 20, TIME_H = 18;
const FACE = 'px Geist, Inter, system-ui, sans-serif', SAY = 14.5, NAME = 13;
const ROOM = { up: 312, down: 298 };   // the room above and below the trunk that the forms below are made for
const TALLER = 1.2;
const LEVEL = 56;           // px between two helpers beside each other
const CHECK_KIND = new Set(['verdict', 'escalate', 'intervene', 'decision', 'skip']);

export const ROOT_ORDER = ['completion', 'runtime', 'triage', 'coder', 'revision', 'adversary', 'checker'];

// ---- the forms of the limbs -----------------------------------------------------------------------------------------
// path: from the trunk's middle outwards ([along, away]); node: where the end step stands; past: how the line goes on
// behind it; clumps: [along, away from the end step, half width, half height, depth, z, where on the line its strand
// leaves (px from the end step)].
const FORMS = {
  review: { path: [[0, 6], [36, 46], [56, 96], [73, 142], [90, 178]], past: [[108, 206], [131, 236]], r: 4.5, taper: 215, clumps: [
    [26, 70, 54, 50, 40, -4, 60], [50, 6, 40, 36, 32, -14, -14], [-28, 46, 40, 44, 30, 8, -18], [34, -50, 31, 28, 26, -20, -82], [-70, -28, 28, 34, 24, 12, -88]] },
  adversary: { path: [[0, 12], [33, 44], [51, 88], [70, 127], [88, 160]], past: [[102, 186], [117, 210]], r: 4.6, taper: 200, clumps: [
    [10, 60, 54, 48, 38, -2, 46], [-46, 36, 42, 42, 30, 10, -24], [42, -12, 34, 28, 28, -14, -46], [-77, -26, 28, 34, 24, 14, -88]] },
  checker: { path: [[0, 12], [34, 44], [53, 86], [72, 121], [90, 151]], past: [[103, 173], [118, 192]], r: 4.4, taper: 195, clumps: [
    [31, 46, 45, 38, 34, -2, 44], [53, -8, 36, 32, 26, -12, -36], [-6, 46, 24, 25, 24, 12, -34]] },
  low: { path: [[0, 6], [30, 36], [58, 64], [92, 84], [118, 88]], past: [[138, 94], [156, 104]], r: 4.0, taper: 260, level: 88, clumps: [
    [34, 14, 30, 22, 20, -2, 30], [6, 24, 24, 16, 18, 6, -10], [-34, 20, 22, 15, 16, -10, -46]] },
  skip: { path: [[0, 6], [32, 38], [58, 80]], past: [], r: 2.6, taper: 160, clumps: [] },
};
const ROLE_FORM = { completion: 'review', adversary: 'adversary', checker: 'checker', runtime: 'low', triage: 'low' };
const DOWN = new Set(['adversary', 'checker']);

// ---- boxes ------------------------------------------------------------------------------------------------------------
// The places that are taken on each side of the trunk: [x0, y0, x1, y1].
function clumpBoxes(c, pad = 7) {
  const rx = c.rx * 1.08 + pad, ry = c.ry * 1.08 + pad, out = [];
  for (const [a, b] of [[-1, -0.6], [-0.6, -0.2], [-0.2, 0.2], [0.2, 0.6], [0.6, 1]]) {
    const w = rx * Math.sqrt(1 - Math.min(a * a, b * b, a * b < 0 ? 0 : 1));
    out.push([c.x - w, c.y + a * ry, c.x + w, c.y + b * ry]);
  }
  return out;
}
function lineBoxes(line, half, from = 0) {
  const out = [];
  for (let i = from; i < line.length; i += 2) out.push([line[i][0] - half, line[i][1] - half, line[i][0] + half, line[i][1] + half]);
  return out;
}
const hit = (a, b, m = 0) => a[0] < b[2] + m && b[0] < a[2] + m && a[1] < b[3] + m && b[1] < a[3] + m;

export function layoutTree(story, opts) { return new Layout(story, opts).run(); }

class Layout {
  // up, down: the room above and below the trunk; step, say: how large the steps and the words are, of their own size, when
  // the tree is drawn smaller than it is (they do not get as small as the wood does, so they need more of its px).
  constructor(story, { up = 338, down = 350, measure, label, captions = 'story', step = 1, say = 1 } = {}) {
    this.story = story;
    this.z = step; this.w = say;
    this.measure = measure || ((text) => text.length * 7.2);
    this.label = label || clockText;
    this.words = captions !== 'hover';
    // less room than the forms are made for: they are drawn flatter; more of it: a little taller
    this.v = clamp(Math.min((up - 14) / ROOM.up, (down - 52) / ROOM.down), 0.55, TALLER);
    this.up = up; this.down = down;
    this.live = !story.ended && !story.stopped;
    this.nodes = []; this.byId = new Map(); this.limbs = []; this.limbOf = new Map(); this.threads = []; this.fruits = []; this.captions = []; this.lanes = []; this.joints = [];
    this.taken = { up: [], down: [] };
    this.x = 0; this.t = -Infinity;                 // the last step placed: where, and its time
    this.trunk = { x: FIRST - this.rOf({ kind: 'task' }) - WOOD, r: 0, last: null };
    this.base = { up: 0, down: 0 };                 // where the last limb left the trunk on each side
    this.foot = 0;                                  // how far to the right the wood of a limb reaches on the trunk
    this.count = new Map();                         // limbs so far of each role
    this.end = null; this.crown = null; this.fray = null;
  }

  // ---- what happens, in order --------------------------------------------------------------------------------------
  run() {
    const events = this.events();
    for (const e of events) this[e.what](e);
    return this.result();
  }

  events() {
    const story = this.story, out = [], push = (t, rank, what, data) => out.push({ t, rank, i: out.length, what, ...data });
    const roleOf = (id) => { const a = story.agentById.get(id); return a ? a.role : 'coder'; };
    const rows = story.model ? story.model.rows : [];
    const acts = new Map();                          // how much was done: the actions of a check or of a helper
    for (const r of rows) { const key = r.rv && r.rv !== '-' ? r.rv : r.a; acts.set(key, (acts.get(key) || 0) + 1); }
    const rowOf = (s) => (story.model && s.row ? story.model.byId.get(s.row) : null);
    // the checks, each with the limb it becomes
    const checks = new Map(), byAgent = new Map();
    for (const s of story.steps) {
      if (s.hidden || !CHECK_KIND.has(s.kind)) continue;
      const role = s.kind === 'verdict' ? s.role : s.kind === 'skip' ? 'completion' : s.kind === 'escalate' ? 'triage' : 'runtime';
      const row = rowOf(s), never = s.kind === 'verdict' && !s.live && row && row.t1 == null;
      const c = { id: s.id, step: s, role, start: s.start != null ? s.start : s.t, end: s.t, live: !!s.live, never, work: acts.get(s.row) || 0,
        failed: !!row && row.st === 'fail', dropped: !!row && (row.p || []).some((p) => p[0] === 'discarded'), agent: s.agent };
      checks.set(s.id, c);
      if (s.kind !== 'skip') { if (!byAgent.has(s.agent)) byAgent.set(s.agent, []); byAgent.get(s.agent).push(c); }
    }
    // the helpers, each with the step that started it and the times its results went back
    const helpers = new Map();
    for (const a of story.agents) if (a.role === 'subagent' && a.acted) helpers.set(a.id, { id: a.id, agent: a, role: 'subagent', results: [], from: null, start: Infinity, work: acts.get(a.id) || 0 });
    for (const l of story.links) {
      const f = story.stepById.get(l.from), t = story.stepById.get(l.to);
      if (!f || !t) continue;
      if (l.kind === 'spawn' && helpers.has(t.agent) && !helpers.get(t.agent).from) helpers.get(t.agent).from = f;
      if (l.kind === 'result' && helpers.has(f.agent)) helpers.get(f.agent).results.push({ t: f.t, to: t.id });
      if (l.kind === 'escalate' && checks.has(t.id)) checks.get(t.id).after = f.id;
      if (l.kind === 'trigger' && checks.has(t.id)) checks.get(t.id).after = checks.get(t.id).after || f.id;
    }
    this.links = story.links;
    const seen = new Set(), at = new Map(story.steps.map((s, i) => [s.id, i]));
    story.steps.forEach((s, i) => {
      if (s.hidden) return;
      const c = checks.get(s.id);
      if (c) {
        push(c.start, 0, 'open', { c, order: at.get(s.id + ':wake') ?? i });
        push(c.end, 2, 'close', { c, order: i });
        return;
      }
      const h = helpers.get(s.agent);
      if (h) {
        if (!seen.has(h.id)) { seen.add(h.id); h.start = s.t; push(s.t, 0, 'helper', { h, order: i }); }
        push(s.t, 1, 'onLimb', { s, h, order: i });
        return;
      }
      const list = byAgent.get(s.agent);
      const own = list && (list.find((q) => s.t >= q.start - 0.05 && s.t <= q.end + 0.05) || list.filter((q) => q.start <= s.t).pop() || list[0]);
      if (own) { push(Math.max(s.t, own.start), 1, 'onLimb', { s, c: own, order: i }); return; }
      push(s.t, 1, 'onTrunk', { s, order: i, role: roleOf(s.agent) });
    });
    for (const h of helpers.values()) {
      if (!seen.has(h.id)) { const g = h.agent.segs[0]; h.start = g ? g.t0 : 0; push(h.start, 0, 'helper', { h, order: 0 }); }
      const a = h.agent, busy = this.live && !a.closed && ['work', 'nnfc', 'wait'].includes(a.nowType);
      for (const r of h.results) push(r.t, 1.5, 'handBack', { h, r, order: (at.get(r.to) ?? 1e6) - 0.5 });
      const segs = a.segs.filter((g) => g.t1 != null && g.type !== 'idle' && g.type !== 'done'), last = segs.length ? segs[segs.length - 1].t1 : 0;
      h.open = busy;
      h.end = busy ? story.now : Math.max(h.start, a.last || 0, h.results.length ? h.results[h.results.length - 1].t : Math.min(last, story.now));
      push(h.end, 1.6, 'rest', { h, order: 1e6 });
    }
    // (at one moment: in the story's order; a limb begins before a step stands on it, a result comes before the step that reads it)
    return out.sort((p, q) => (p.t - q.t) || (p.order - q.order) || (p.rank - q.rank) || (p.i - q.i));
  }

  // The least x for a step at a time on a part of the tree where nothing else stands in its way.
  after(t, linked = false) { return this.x + (t - this.t <= SHARE && !linked ? 0 : ORDER); }
  placed(x, t) { this.x = Math.max(this.x, x); this.t = Math.max(this.t, t); }

  // ---- places that are taken ----------------------------------------------------------------------------------------
  // How far right boxes have to go until nothing is under them. Something without an end (a helper that still works) is
  // in their way for good: Infinity, or, `anyway`, as far as the rest of what is there wants it.
  push(boxes, side, margin = 4, anyway = false) {
    const list = anyway ? this.taken[side].filter((o) => o[2] < Infinity) : this.taken[side];
    let dx = 0;
    for (let round = 0; round < 60; round++) {
      let more = 0;
      for (const b of boxes) {
        const at = [b[0] + dx, b[1], b[2] + dx, b[3]];
        for (const o of list) if (hit(at, o, margin)) more = Math.max(more, o[2] + margin - at[0] + 0.5);
      }
      if (!more) return dx;
      if (more === Infinity) return Infinity;
      dx += more;
    }
    return Infinity;
  }
  take(boxes, side) { this.taken[side].push(...boxes); }
  free(boxes, side) { const drop = new Set(boxes); this.taken[side] = this.taken[side].filter((b) => !drop.has(b)); }

  // ---- words ----------------------------------------------------------------------------------------------------------
  // A caption's lines, as few and as even as they come in its measure, never cut.
  wrap(text, width = WORDS * this.w, most = 3, font = '400 ' + SAY * this.w + FACE) {
    const words = String(text).split(/\s+/).filter(Boolean), len = (s) => this.measure(s, font);
    const fill = (w) => { const out = []; let line = ''; for (const word of words) { const next = line ? line + ' ' + word : word; if (line && len(next) > w) { out.push(line); line = word; } else line = next; } if (line) out.push(line); return out; };
    let w = width, lines = fill(w);
    while (lines.length > most && w < 2 * width) lines = fill(w += 8);
    const n = lines.length;
    for (let less = w - 6; less > 50 * this.w && n > 1; less -= 6) { const even = fill(less); if (even.length > n || even.some((l) => len(l) > less)) break; lines = even; }
    return { lines, w: Math.ceil(Math.max(...lines.map(len))) };
  }

  captionOf(s) {
    const text = s.kind === 'task' ? taskWords(s) : s.captioned ? s.caption : '';
    if (!text) return null;
    const { lines, w } = this.wrap(text), time = this.label(s.kind === 'verdict' && s.live && s.start != null ? s.start : s.t);
    return { id: s.id, lines, time, w: Math.max(w, this.measure(time, '400 ' + 12 * this.w + 'px monospace')), h: (lines.length * LINE_H + TIME_H) * this.w };
  }

  // The first of some places ({x0 | x1 | xc, y0 | y1 | yc}: an edge or the middle) where a caption is free of the boxes
  // `own` and of all that is taken; `dx`: how far right everything has to go for it. `stays`: what it is about stands
  // already, so only a place that is free as it is will do; `inside`: it may stand before the trunk's own level (the end's).
  seat(c, places, side, { own = [], least = [112, 58], stays = false, inside = false } = {}) {
    const w = Math.max(c.w, least[0]), h = Math.max(c.h, least[1]);
    let best = null;
    places.forEach((p, rank) => {
      const where = p.side || side, x0 = p.x0 != null ? p.x0 : p.x1 != null ? p.x1 - w : p.xc - w / 2;
      const y0 = p.y0 != null ? p.y0 : p.y1 != null ? p.y1 - h : p.yc - h / 2, box = [x0, y0, x0 + w, y0 + h];
      if (y0 < -this.up + 8 || y0 + h > this.down - 54 || (!inside && y0 < TRUNK.far + LANES + 8 && y0 + h > -TRUNK.far - 8) || own.some((o) => hit(box, o, 3))) return;
      const dx = this.push([box], where, 6);
      if (dx < Infinity && !(stays && dx) && (!best || dx + 16 * rank < best.dx + 16 * best.rank)) best = { box, dx, rank, where, align: p.x1 != null ? 'right' : p.xc != null ? 'center' : 'left', p };
    });
    return best;
  }

  putWords(c, seat, dx = 0) {
    const [x0, y0, x1, y1] = seat.box, w = x1 - x0, h = y1 - y0;
    const left = seat.align === 'right' ? x1 - c.w : seat.align === 'center' ? x0 + (w - c.w) / 2 : x0;
    const top = seat.p.y1 != null ? y1 - c.h : seat.p.yc != null ? y0 + (h - c.h) / 2 : y0;
    this.captions.push({ id: c.id, lines: c.lines, time: c.time, align: seat.align, x0: left + dx, x1: left + dx + c.w, y0: top, y1: top + c.h });
  }

  // ---- steps ------------------------------------------------------------------------------------------------------------
  rOf(s) { return (sizeOf(s) / 2) * this.z; }
  node(s, x, y, more = {}) {
    const n = { id: s.id, step: s, x, y, r: this.rOf(s), limb: null, ...more };
    this.nodes.push(n);
    this.byId.set(s.id, n);
    return n;
  }

  // The step from which what this one reads came, when that is the end of a limb: a thread runs between them.
  sources(s) {
    const out = [];
    for (const l of this.links) {
      if (l.to !== s.id && l.to !== s.id + ':wake') continue;
      const L = this.limbOf.get(l.from);
      if (L && L.node && !['finish', 'handoff', 'skipped', 'ready', 'trigger', 'escalate'].includes(l.kind)) out.push({ L, kind: l.kind });
    }
    return out;
  }

  onTrunk({ s, role }) {
    if (s.kind === 'end') { this.finish(s); return; }
    const r = this.rOf(s), T = this.trunk, from = this.sources(s), back = this.resultsFor(s), joint = s.kind === 'restart' && s.icon === 'revision' ? JOINT + WOOD : 0;
    let x = Math.max(Math.max(T.x + T.r, this.foot) + WOOD + joint + r, this.after(s.t, from.length > 0 || back.length > 0));
    for (const { L } of from) x = Math.max(x, L.node.x + 12);
    for (const h of back) x = Math.max(x, h.at[0] + 10);
    const c = this.captionOf(s);
    // a step that sets something off keeps the room for it: the review's limb over a "ready", the helpers beside a split
    const needs = s.kind === 'ready' && this.reviewed() ? [[this.reserve('review', 'completion').map(([a, b, c2, d]) => [a + 14, b, c2 + 14, d]), 'up']] : [];
    if (s.kind === 'split') for (const side of ['up', 'down']) needs.push([[[8, side === 'up' ? -this.up : 44, 90, side === 'up' ? -30 : this.down - 60]], side]);
    let seat = null;
    for (let round = 0; round < 12; round++) {
      let dx = 0;
      for (const [boxes, side] of needs) { const d = this.push(boxes.map((b) => [b[0] + x, b[1], b[2] + x, b[3]]), side); if (d < Infinity) dx = Math.max(dx, d); }
      if (!dx && c) { seat = this.seat(c, trunkPlaces(s, x, this.z), 'up'); if (seat) dx = seat.dx; }
      if (!dx) break;
      x += dx;
    }
    const y = axisAt(x);
    const n = this.node(s, x, y, { tint: from.length ? (from.some((q) => q.L.role === 'runtime') ? 'amber' : 'fail') : null });
    if (joint) this.joints.push(x - r - WOOD - JOINT / 2);
    T.x = x; T.r = r; T.last = n;
    this.placed(x, s.t);
    if (seat) { this.take([seat.box], seat.where); this.putWords(c, seat); }
    for (const { L, kind } of from) this.thread(L, n, kind);
    for (const h of back) this.thread(h, n, 'result');
  }

  reviewed() { const roles = this.story.model && this.story.model.run.roles; return !roles || roles.completion !== false; }
  resultsFor(s) { return [...this.limbOf.values()].filter((L) => L.role === 'subagent' && L.ends.some((e) => e.to === s.id)).map((L) => ({ ...L.ends.find((e) => e.to === s.id), L })); }

  // ---- checks -----------------------------------------------------------------------------------------------------------
  // The line of a form from the trunk at x on, its end step at `end` (further right than the form has it: the line goes
  // on level to it), and how it goes on behind it.
  lineOf(form, side, x, key, end = null) {
    const F = FORMS[form], v = form === 'low' ? Math.min(1, this.v) : this.v, y0 = axisAt(x), P = F.path.map(([a, b]) => [x + a, y0 + side * b * v]), N = P[P.length - 1];
    const to = Math.max(N[0], end != null ? end : 0), far = to - N[0];
    let ctrl = P, past = F.past.map(([a, b]) => [to + a - F.path[F.path.length - 1][0], y0 + side * b * v]);
    if (far > 3) {
      ctrl = P.slice(0, -1);
      const top = N[1], bend = Math.min(46, far * 0.5);
      ctrl.push([N[0] + bend * 0.35, top - side * 5 * v], ...(far > 100 ? [[N[0] + far * 0.5, top]] : []), [to, top]);
      past = [[to + 22, top + side * 10 * v], [to + 44, top + side * 26 * v]];
    }
    const own = curve(ctrl), all = past.length ? curve([...ctrl, ...past]) : own;
    let line = all.map(([a, b]) => [a, b, 8]);
    if (form !== 'skip') line = wiggle(line, new Rng(key + '/line'), 1.6, 270, 0.12);   // (long and low: its steps stand on it)
    let s = 0, near = Infinity;
    line.forEach((p, i) => { const d = Math.hypot(p[0] - to, p[1] - ctrl[ctrl.length - 1][1]); if (d < near) { near = d; s = i; } });
    return { line, iEnd: s, end: [line[s][0], line[s][1]] };
  }

  clumpsOf(form, side, end, key, size = 1) {
    const rng = new Rng(key + '/clumps');
    return FORMS[form].clumps.map(([a, b, rx, ry, rz, z, leave]) => ({ x: end[0] + a * (0.92 + 0.08 * size) + rng.range(-5, 5), y: end[1] + side * b * this.v * (0.92 + 0.08 * size) + rng.range(-4, 4),
      z, rx: rx * size, ry: ry * size * Math.max(0.7, this.v), rz: rz * size, leave }));
  }

  // The boxes a check may come to need, around a trunk at x = 0: its line, its end step, its leaves and the words beside them.
  reserve(form, role) {
    const side = DOWN.has(role) ? 1 : -1, { line, end } = this.lineOf(form, side, 0, form), boxes = lineBoxes(line, 12, 5);
    for (const c of this.clumpsOf(form, side, end, form, 1.1)) boxes.push(...clumpBoxes(c, 9));
    return boxes;
  }

  open({ c }) {
    const s = c.step, side = DOWN.has(c.role) ? 1 : -1, where = side < 0 ? 'up' : 'down', T = this.trunk;
    // the supervisor that a triage check woke goes on along the same limb
    const before = c.after ? this.limbOf.get(c.after) : null;
    if (before && before.role === 'triage' && !before.next) { this.goOn(before, c); return; }
    let form = s.kind === 'skip' ? 'skip' : ROLE_FORM[c.role];
    const n = (this.count.get(c.role) || 0) + 1, key = c.role + ':' + n;
    this.count.set(c.role, n);
    // it leaves the trunk at the step that set it off, or under the end of the limb that did
    let x = T.x + T.r + WOOD + FOOT[0];
    if (c.role === 'adversary') x = Math.max(x, this.x - 60);
    if (c.role === 'checker') { const a = this.last('adversary'); x = Math.max(x, a && a.node ? a.node.x + 108 - FORMS.checker.path[4][0] : this.x - 20); }
    x = Math.max(x, this.base[where] + (this.base[where] ? FOOT[0] + FOOT[1] + WOOD : 0));
    const at = (f, x0) => {
      const L = this.lineOf(f, side, x0, key), clumps = this.clumpsOf(f, side, L.end, key, 1.12), boxes = lineBoxes(L.line, 14 * this.z + 1, 5);
      boxes.push([L.end[0] - 30, L.end[1] - 30, L.end[0] + 30, L.end[1] + 30]);
      for (const q of clumps) boxes.push(...clumpBoxes(q));
      return { L, clumps, boxes };
    };
    let P = at(form, x), dx = this.push(P.boxes, where, 4, true);
    if (dx > 120 && form === 'review') { const low = at('low', x), d = this.push(low.boxes, where, 4, true); if (d < dx) { form = 'low'; P = low; dx = d; } }
    if (dx && dx < Infinity) { x += dx; P = at(form, x); }
    const L = { id: c.id, key, role: c.role, side, form, x, line: P.L.line, iEnd: P.L.iEnd, end: P.L.end, r: FORMS[form].r, steps: [], node: null, state: 'open', work: c.work,
      start: c.start, next: null, c, boxes: P.boxes, where, s: 0, live: c.live, ends: [], marks: [] };
    // the words it will have when it ends well, beside its leaves; free of what is there now
    if (this.words && s.kind !== 'escalate' && s.kind !== 'skip') {
      const own = [...P.boxes], want = { w: WORDS * this.w, h: 78 * this.w }, seat = this.seat(want, limbPlaces(form, side, P.L.end, P.clumps), where, { own });
      if (seat) { L.seat = seat; if (seat.dx) { for (const b of [...L.boxes, seat.box]) { b[0] += seat.dx; b[2] += seat.dx; } this.shift(L, seat.dx); } L.boxes = [...L.boxes, seat.box]; }
    }
    this.take(L.boxes, where);
    this.base[where] = L.x;
    this.foot = Math.max(this.foot, L.x + FOOT[1]);
    // its first step stands where it has come out of the trunk
    while (L.s < 60 && Math.abs(L.line[Math.round(L.s / STEP)][1] - axisAt(L.x)) < coreAt(L.x) + 2) L.s += STEP;
    this.limbs.push(L);
    this.limbOf.set(c.id, L);
    if (c.after) L.after = c.after;
  }

  // (before anything else knows where it is)
  shift(L, dx) { const P = this.lineOf(L.form, L.side, L.x + dx, L.key); L.x += dx; L.line = P.line; L.iEnd = P.iEnd; L.end = P.end; }

  last(role) { for (let i = this.limbs.length - 1; i >= 0; i--) if (this.limbs[i].role === role) return this.limbs[i]; return null; }

  // The supervisor's part of a limb that cheap triage began.
  goOn(L, c) {
    L.next = c; L.live = c.live; L.work += c.work; L.role = 'runtime'; L.closed = false; L.state = 'open';
    this.limbOf.set(c.id, L);
    L.s = L.s0;
  }

  // A step of the check itself, on its limb.
  onLimb({ s, c, h }) {
    if (h) { this.onHelper(s, h); return; }
    const L = this.limbOf.get(c.id), r = this.rOf(s);
    if (!L) return;
    // free of the one before it, and with room for the end step behind it: else the limb gets longer
    const need = this.after(s.t), last = L.marks[L.marks.length - 1], rest = r + WOOD + this.rOf({ kind: 'verdict' }) + 2;
    const free = (i) => L.line[i][0] >= need && (last ? Math.hypot(L.line[i][0] - last.x, L.line[i][1] - last.y) >= last.r + WOOD + r : i * STEP >= L.s + WOOD + r);
    let i = 0;
    for (let round = 0; round < 6; round++) {
      i = Math.ceil(L.s / STEP);
      while (i < L.line.length - 1 && !free(i)) i++;
      const lack = i * STEP + rest - L.iEnd * STEP;
      if (lack <= 0) break;
      const P = this.lineOf(L.form, L.side, L.x, L.key, Math.max(L.end[0] + lack + 1, need + rest));
      L.line = P.line; L.iEnd = P.iEnd; L.end = P.end;
    }
    const p = L.line[i];
    L.marks.push(this.node(s, p[0], p[1], { limb: L.id }));
    L.steps.push(s.id);
    L.s = i * STEP + r;
    this.placed(p[0], s.t);
  }

  // The check is over (or still runs, at this moment): its end step, its leaves, its words, what it sends back.
  close({ c }) {
    const L = this.limbOf.get(c.id), s = c.step;
    if (!L) return;
    const r = this.rOf(s), first = s.kind === 'escalate' && !L.next;
    if (first) {                             // cheap triage: a middle step on the way up, the limb ends a little behind it
      let i = Math.ceil((L.s + WOOD + r) / STEP);
      while (i < L.iEnd && L.line[i][0] < this.after(s.t)) i++;
      const p = L.line[i];
      L.node = this.node(s, p[0], p[1], { limb: L.id });
      L.marks.push(L.node);
      L.s0 = L.s = i * STEP + r; L.iEnd = i; L.end = [p[0], p[1]]; L.state = 'stub';
      this.placed(p[0], s.t);
      return;
    }
    const need = Math.max(this.after(s.t), L.next ? L.line[0][0] + FORMS.low.path[4][0] : 0);
    if (L.next || need > L.end[0] + 2) {
      const P = this.lineOf(L.form, L.side, L.x, L.key, need);
      L.line = P.line; L.iEnd = P.iEnd; L.end = P.end;
    }
    const [x, y] = L.end;
    L.state = s.kind === 'skip' || c.never || c.dropped ? 'dashed' : c.live ? 'open' : c.failed || s.verdict === 'sent back' || s.kind === 'intervene' ? 'bare' : 'leaves';
    if (L.state === 'dashed' && s.kind !== 'skip') { const P = this.lineOf('skip', L.side, L.x, L.key, this.after(s.t)); L.form = 'skip'; L.line = P.line; L.iEnd = P.iEnd; L.end = P.end; }
    L.node = this.node(s, L.end[0], L.end[1], { limb: L.id, bad: c.failed });
    this.placed(L.end[0], s.t);
    // what it takes now, in place of the room it kept
    this.free(L.boxes, L.where);
    const size = 0.84 + 0.28 * (1 - Math.exp(-L.work / 14));
    L.clumps = L.state === 'leaves' || L.state === 'bare' || L.state === 'open' ? this.clumpsOf(L.form, L.side, L.end, L.key, size) : [];
    // (its leaves keep clear of the steps on it)
    for (const q of L.clumps) for (let i = 0; i < 8 && L.marks.some((n) => ((q.x - n.x) / (q.rx + n.r + 4)) ** 2 + ((q.y - n.y) / (q.ry + n.r + 4)) ** 2 < 1); i++) q.x += q.x < L.end[0] ? -7 : 7;
    const boxes = [...lineBoxes(L.line.slice(0, L.state === 'leaves' ? undefined : L.iEnd + 1), 12, 5), [x - r - 7, y - r - 7, x + r + 7, y + r + 7], ...L.marks.map((n) => [n.x - n.r - 6, n.y - n.r - 9, n.x + n.r + 9, n.y + n.r + 6])];
    const leaves = L.clumps.flatMap((q) => clumpBoxes(q));
    if (L.state !== 'dashed' && (L.state === 'leaves' || c.live)) boxes.push(...leaves);
    const w = this.words ? this.captionOf(s) : null;
    if (w) {
      // among the leaves' neighbours when it ended well, close by the step otherwise
      const well = L.state === 'leaves', moved = L.seat && L.end[0] - L.x < 125;
      let seat = well && moved && w.w <= WORDS * this.w + 2 && w.h <= 80 * this.w ? { ...L.seat, dx: 0 } : null;
      const own = well ? boxes : boxes.slice(0, boxes.length - (c.live ? leaves.length : 0)), least = [0, 0];
      if (!seat) seat = this.seat(w, well ? limbPlaces(L.form, L.side, L.end, L.clumps) : barePlaces(L.side, L.end, r), L.where, { own, least, stays: true });
      if (!seat) seat = this.seat(w, [...barePlaces(L.side, L.end, r), ...limbPlaces(L.form, L.side, L.end, L.clumps), ...nearPlaces(L.end)], L.where, { own, least, stays: true });
      if (seat) { this.putWords(w, seat); boxes.push(seat.box); if (c.live && L.seat) boxes.push(L.seat.box); }
    } else if (c.live && L.seat) boxes.push(L.seat.box);
    L.boxes = boxes;
    this.take(boxes, L.where);
    if (c.role === 'checker' && !c.live) this.claims(L, s);
  }

  // The adversary's claims hang as fruit between its end and the checker's: the ones that hold, and the ones crossed out.
  claims(L, s) {
    const A = this.last('adversary');
    if (!A || !A.node || A.fruited || L.state === 'dashed') return;
    const { claimed, kept } = claimsOf(A.node.step, s);
    const all = Math.max(claimed || 0, kept), n = Math.min(6, all);
    if (!n) return;
    A.fruited = true;
    const a = A.end, k = L.end, xm = (a[0] + k[0]) / 2, ym = (a[1] + k[1]) / 2, gap = n > 4 ? 16 : 20;
    for (let i = 0; i < n; i++) {
      const y = ym + (i - (n - 1) / 2) * gap + 12, sag = y - ym;
      const line = curve([[a[0] + 15, a[1] + clamp(sag * 0.5, -14, 16)], [xm - 22, y - 1], [xm, y], [xm + 22, y - 1], [k[0] - 15, k[1] + clamp(sag * 0.5, -14, 16)]], 8);
      this.fruits.push({ x: xm, y, kept: i < kept, line, limb: L.id, from: A.id });
    }
    L.kept = kept;
    this.take([[xm - 12, ym - n * gap / 2 - 4, xm + 12, ym + n * gap / 2 + 18]], 'down');
  }

  // A thin line from the end of a limb back to the trunk, to the step that reads what it found.
  thread(L, n, kind) {
    const result = kind === 'result', from = result ? L.at : L.end, side = result ? L.L.side : L.side, r = result ? 0 : L.node.r;
    const d = n.x - from[0], A = [from[0] + r * 0.5, from[1] - side * r * 0.86], B = [n.x, n.y + side * (n.r + 1)], h = Math.abs(from[1] - n.y);
    const c1 = [A[0] + Math.max(14, d * 0.7), A[1] - side * h * 0.26], c2 = [B[0] + 3, B[1] + side * h * 0.42], pts = [];
    for (let i = 0; i <= 22; i++) {
      const t = i / 22, u = 1 - t;
      pts.push([u ** 3 * A[0] + 3 * u * u * t * c1[0] + 3 * u * t * t * c2[0] + t ** 3 * B[0], u ** 3 * A[1] + 3 * u * u * t * c1[1] + 3 * u * t * t * c2[1] + t ** 3 * B[1]]);
    }
    const color = result ? 'helper' : L.role === 'runtime' ? 'amber' : 'fail';
    this.threads.push({ id: (result ? L.L.id : L.id) + '>' + n.id, to: n.id, pts, color, n: result ? 1 : clamp(L.kept || 1, 1, 3), limb: result ? L.L.id : L.id });
    this.take(pts.filter((_, i) => i % 2 === 0).map((p) => [p[0] - 5, p[1] - 5, p[0] + 5, p[1] + 5]), side < 0 ? 'up' : 'down');
  }

  // ---- helpers ------------------------------------------------------------------------------------------------------------
  // A helper leaves the step that started it and goes along beside the trunk, on the first level that is free from there
  // on: as few of them beside each other as can be on either side, the lower side first.
  helper({ h }) {
    const from = h.from ? this.byId.get(h.from.id) : null, parent = from && from.limb ? this.limbOf.get(from.limb) || this.limbs.find((L) => L.id === from.limb) : null;
    const n = (this.count.get('subagent') || 0) + 1, key = 'helper:' + n;
    this.count.set('subagent', n);
    const x0 = from ? from.x : this.trunk.x, tries = [];
    const sides = parent ? [parent.side] : [1, -1];
    for (const side of sides) {
      const where = side < 0 ? 'up' : 'down', room = side < 0 ? this.up - 16 : this.down - 56;
      const near = side > 0 ? 88 : this.supervised() ? 158 : 88;    // a supervisor's low limb fits between the trunk and the first level above it
      const going = this.limbs.filter((L) => L.role === 'subagent' && L.side === side && !L.rested).length;
      for (let l = parent ? parent.level + 1 : 0; l < 12; l++) {
        const H = near + l * LEVEL, over = H > room - 30;
        if (over && l > 0) { tries.push({ side, where, l, H, cost: 100 + l * 2 + going, dx: 0 }); break; }
        const boxes = [[x0 + 58, side * H - 26, x0 + 230, side * H + 26]], dx = this.push(boxes, where);
        if (dx > 60) continue;
        tries.push({ side, where, l, H, cost: l * 2 + going * 1.5 + (side < 0 ? 0.5 : 0) + dx / 40, dx });
        break;
      }
    }
    tries.sort((p, q) => p.cost - q.cost);
    const T = tries[0] || { side: 1, where: 'down', l: 0, H: 88, dx: 0 };
    const rise = 58 + T.H * 0.34, x = (parent ? x0 + from.r + WOOD : x0 + (from ? from.r : 0) + WOOD + FOOT[0]) + T.dx;
    const L = { id: h.id, key, role: 'subagent', side: T.side, where: T.where, level: T.l, H: T.H, x, y0: parent ? from.y : axisAt(x), rise: parent ? 60 : rise, form: 'helper', r: 3.7, steps: [], node: null, state: 'open',
      work: h.work, start: h.start, ends: [], h, parent: parent ? parent.id : null, last: { x: x - 10, r: 0 }, live: h.open };
    L.phase = new Rng(key).range(0, 6.28);
    if (!parent) this.foot = Math.max(this.foot, x + FOOT[1]);
    this.limbs.push(L);
    this.limbOf.set(h.id, L);
    L.boxes = [[x + 6, T.side < 0 ? -T.H : 30, x + L.rise, T.side < 0 ? -30 : T.H], [x + L.rise * 0.6, T.side * T.H - 26, Infinity, T.side * T.H + 26]];
    this.take(L.boxes, T.where);
    L.far = x + L.rise;
    // its name stands along it, over the limb
    const name = h.agent.name || 'Subagent';
    L.name = { text: name, w: this.measure(name, '400 ' + NAME * this.w + FACE) };
  }

  supervised() { const roles = this.story.model && this.story.model.run.roles; return !!roles && roles.runtime !== false; }

  // The height of a helper's line at x.
  helperY(L, x) {
    const f = clamp((x - L.x) / L.rise, 0, 1), up = L.H * L.side, from = L.parent ? L.y0 : L.y0 + L.side * 6;
    const wave = ease((f - 0.8) / 0.2) * (2.4 * Math.sin((x - L.x) / 47 + L.phase) + 1.4 * Math.sin((x - L.x) / 19 + 2 * L.phase));
    return from + (up - from) * (0.62 * Math.sin((f * Math.PI) / 2) ** 1.25 + 0.38 * ease(f)) + wave;
  }

  onHelper(s, h) {
    const L = this.limbOf.get(h.id), r = this.rOf(s);
    if (!L) return;
    let x = Math.max(this.after(s.t), L.last.r ? L.last.x + L.last.r + WOOD + r : L.x + L.rise * 0.86);
    const c = this.words ? this.captionOf(s) : null;
    if (L.steps.length === 1 && L.name) x = Math.max(x, L.last.x + 26);
    if (s.kind === 'split') { const d = this.push([[x + 8, L.side * L.H + L.side * 20 - (L.side < 0 ? 60 : 0), x + 90, L.side * L.H + L.side * 20 + (L.side < 0 ? 0 : 60)]], L.where); if (d < 200) x += d; }
    const n = this.node(s, x, this.helperY(L, x), { limb: L.id });
    L.steps.push(s.id);
    L.last = { x, r };
    L.far = Math.max(L.far, x + r);
    this.placed(x, s.t);
    const back = this.resultsFor(s);
    for (const q of back) this.thread(q, n, 'result');
    if (c) {
      const y = n.y, seat = this.seat(c, L.side < 0 ? [{ x1: x + 8, y1: y - r - 6 }, { x0: x - 8, y1: y - r - 6 }, { x1: x - r, y0: y + 14 }] : [{ x1: x + 8, y0: y + r + 6 }, { x0: x - 8, y0: y + r + 6 }, { x1: x - r, y1: y - 14 }], L.where);
      if (seat && !seat.dx) { this.putWords(c, seat); this.take([seat.box], seat.where); }
    }
  }

  // Its result goes back: leaves at that place of its limb, from where a thread runs to the step that reads it.
  handBack({ h, r }) {
    const L = this.limbOf.get(h.id);
    if (!L) return;
    const name = L.name ? L.x + L.rise + 14 + Math.min(L.name.w, 150) + 8 : 0;
    let x = Math.max(this.after(r.t), L.last.x + L.last.r + 24, L.ends.length ? L.ends[L.ends.length - 1].at[0] + 60 : 0, L.ends.length ? 0 : Math.max(L.x + L.rise + 44, name));
    // its thread to the trunk passes the leaves of a helper nearer to it that ended just before
    const near = this.limbs.filter((q) => q !== L && q.role === 'subagent' && q.side === L.side && q.level < L.level && q.rested && !q.parent);
    for (const q of near) for (const e of q.ends) if (x < e.at[0] + 66 && x > e.at[0] - 30) x = e.at[0] + 68;
    L.ends.push({ at: [x, this.helperY(L, x)], to: r.to, t: r.t });
    L.last = { x, r: 0 };
    L.far = Math.max(L.far, x);
    this.placed(x, r.t);
  }

  // Where the helper is now, or where it stopped.
  rest({ h }) {
    const L = this.limbOf.get(h.id);
    if (!L) return;
    const E = L.ends[L.ends.length - 1];
    let x = L.far;
    if (h.open) x = Math.max(L.last.x + L.last.r + 26, this.after(h.end) - 4, L.x + L.rise + 10);
    else if (!E || E.at[0] < L.far - 4) x = Math.max(L.far + 18, L.x + L.rise + 10);
    if (h.open || !E) this.placed(x - (h.open ? 22 : 0), h.end);
    L.rested = !h.open; L.live = h.open;
    L.state = h.open ? 'open' : E ? 'leaves' : 'stub';
    L.far = x;
    // its line: up to its level, then along beside the trunk
    const pts = [];
    for (let q = L.x; q < x; q += 3) pts.push([q, this.helperY(L, q)]);
    pts.push([x, this.helperY(L, x)]);
    const y = pts[pts.length - 1][1], past = E ? [[x + 18, y + L.side * 3], [x + 36, y + L.side * 9]] : [];
    L.line = curve(thinned([...pts, ...past])).map(([a, b]) => [a, b, 6]);
    let i = 0, near = Infinity;
    L.line.forEach((p, k) => { const d = Math.hypot(p[0] - x, p[1] - y); if (d < near) { near = d; i = k; } });
    L.iEnd = i; L.end = [L.line[i][0], L.line[i][1]];
    const size = 0.78 + 0.30 * (1 - Math.exp(-L.work / 12)), rng = new Rng(L.key + '/clumps'), out = L.side;
    L.clumps = [];
    L.ends.forEach((e, k) => {
      const last = k === L.ends.length - 1 && E.at[0] >= x - 4, form = last ? [[34, 5, 30, 21, 20, -2, 32], [8, 21, 26, 15, 17, 6, -6], [-22, 14, 20, 13, 14, -10, -34]] : [[10, 20, 20, 13, 14, 2, -8]];
      for (const [a, b, rx, ry, rz, z, leave] of form) L.clumps.push({ x: e.at[0] + a + rng.range(-3, 3), y: e.at[1] + out * b + rng.range(-2, 2), z, rx: rx * size, ry: ry * size, rz: rz * size, leave: leave + (e.at[0] - x) });
    });
    this.free(L.boxes, L.where);
    const band = L.side * L.H;
    L.boxes = [...lineBoxes(L.line.filter((p) => p[0] < L.x + L.rise + 6), 9, 4), [L.x + L.rise * 0.6, band - 14, h.open ? Infinity : x, band + 14], ...L.clumps.flatMap((q) => clumpBoxes(q, 5))];
    if (L.name && this.words) {
      const w = Math.min(L.name.w, Math.max(120, x - (L.x + L.rise) - 18)), x1 = L.x + L.rise + 16;
      L.nameAt = [x1, L.helperTop = Math.min(...L.line.filter((p) => p[0] >= x1 - 4 && p[0] <= x1 + w).map((p) => p[1]), band) - 23, w];
      L.boxes.push([x1 - 2, L.nameAt[1] - 12, x1 + w + 2, L.nameAt[1] + 4]);
    }
    this.take(L.boxes, L.where);
  }

  // ---- the end --------------------------------------------------------------------------------------------------------------
  finish(s) {
    const T = this.trunk, r = this.rOf(s), good = s.color === 'ok', from = this.sources(s);
    let x = Math.max(Math.max(T.x + T.r, this.foot) + WOOD + (good ? Math.max(r, CROWN_FOOT) : r), this.after(s.t, true));
    const c = this.words ? this.captionOf(s) : null;
    if (good) {
      // the crown's own boxes have to be free of the last limbs, their leaves and their words
      const shape = crownOf(0, this.v), boxes = { up: [], down: [] };
      for (const L of shape.limbs) {
        const side = L.line[Math.floor(L.line.length / 2)][1] < 0 ? 'up' : 'down';
        boxes[side].push(...lineBoxes(L.line, 9, 9));
        for (const q of L.clumps) boxes[q.y < 0 ? 'up' : 'down'].push(...clumpBoxes(q, 2));
      }
      const words = [r + 12, -46 * this.w, r + 18 + Math.max(140 * this.w, c ? c.w : 0) + 12, 48 * this.w];
      for (let round = 0; round < 12; round++) {
        const dx = Math.max(...['up', 'down'].map((side) => { const d = this.push([...boxes[side], words].map((b) => [b[0] + x, b[1], b[2] + x, b[3]]), side); return d < Infinity ? d : 0; }));
        if (!dx) break;
        x += dx;
      }
      this.crown = crownOf(x, this.v);
    } else this.fray = { end: x + 118 };
    const n = this.node(s, x, axisAt(x));
    this.end = n;
    T.x = x; T.r = r; T.last = n;
    this.placed(x, s.t);
    for (const { L, kind } of from) if (kind !== 'handoff') this.thread(L, n, kind);
    if (c) {
      const y = axisAt(x), places = good ? [{ x0: x + r + 18, yc: y - 2 }] : [{ x0: x - 20, y1: y - 40 }, { x0: x - 20, y0: y + 46 }, { x0: x + 130, yc: y }];
      const seat = this.seat(c, places, 'up', { least: [0, 0], inside: true }) || { box: [x + r + 18, y - c.h / 2, x + r + 18 + c.w, y + c.h / 2], align: 'left', p: places[0], where: 'up' };
      this.putWords(c, seat);
    }
  }

  // ---- all of it ----------------------------------------------------------------------------------------------------------
  // The knots the steps sit in: where, and which way the wood goes there. In the trunk, and in each limb.
  knots() {
    const at = (n, dx, dy) => { const L = Math.hypot(dx, dy) || 1; return { id: n.id, x: n.x, y: n.y, tx: dx / L, ty: dy / L, ...knotOf(n.r / this.z, this.z) }; }, trunk = [];
    for (const L of this.limbs) L.knots = [];
    for (const n of this.nodes) {
      const L = n.limb ? this.limbOf.get(n.limb) : null;
      if (!n.limb) { trunk.push(at(n, 2, axisAt(n.x + 1) - axisAt(n.x - 1))); continue; }
      if (!L || L.state === 'dashed') continue;
      let i = 0, near = Infinity;
      L.line.forEach((p, k) => { const d = Math.hypot(p[0] - n.x, p[1] - n.y); if (d < near) { near = d; i = k; } });
      const a = L.line[Math.max(0, i - 2)], b = L.line[Math.min(L.line.length - 1, i + 2)];
      L.knots.push(at(n, b[0] - a[0], b[1] - a[1]));
    }
    return trunk;
  }

  // The roles that act in this run or are sure to: the roots share the height between them.
  expected(acted) {
    const on = (this.story.model && this.story.model.run.roles) || {}, has = (role) => acted.some((a) => a.role === role);
    return ROOT_ORDER.filter((role) => has(role) || role === 'coder' || (role === 'completion' && on.completion !== false) || ((role === 'adversary' || role === 'checker') && (on.adversary || has('adversary'))));
  }

  result() {
    const T = this.trunk, story = this.story, lanes = [];
    // the strands of the limbs below the trunk run along its lower edge: from the roots to the first limb of their role,
    // later ones from where the last limb left
    let from = 0, red = null;
    for (const L of this.limbs) {
      if (L.role === 'subagent' || L.side < 0) {
        L.lane = L.role === 'subagent' ? null : { key: 'lane:' + L.key, n: L.form === 'low' ? 3 : FORMS[L.form].clumps.length || 2, r: L.r, side: -1, off: (x) => coreAt(x) * 0.45, gap: 1.5, from: Math.max(0, L.x - 70), to: L.x + 60, under: true };
        continue;
      }
      const under = red && red.to > from ? red : null;
      const lane = { key: 'lane:' + L.key, color: COLOR[L.role], role: L.role, n: 2, r: LANE_R, side: 1, gap: LANE_GAP, from, to: L.x + 12, at: L.x,
        off: under ? (x) => coreAt(x) - 0.6 + 2 * LANE_GAP * ease(clamp((under.to + 40 - x) / 60, 0, 1)) : (x) => coreAt(x) - 0.6 };
      if (L.role === 'adversary') red = lane; else from = L.x - 30;
      if (lane.to > lane.from + 12) lanes.unshift(lane);
      L.lane = lane;
    }
    // the trunk goes as far as the run has got
    let tip = null;
    if (!this.end) tip = Math.max(T.x + T.r + TIP, this.x + 34, Math.max(this.base.up, this.base.down) + 60);
    const right = Math.max(tip || 0, this.fray ? this.fray.end : 0, ...this.nodes.map((n) => n.x + n.r), ...this.captions.map((c) => c.x1), ...[...this.taken.up, ...this.taken.down].map((b) => (b[2] < Infinity ? b[2] : 0)),
      ...(this.crown ? this.crown.limbs.flatMap((L) => L.clumps.map((q) => q.x + q.rx + 14)) : []));
    const acted = story.agents.filter((a) => a.acted && ROOT_ORDER.includes(a.role)).sort((a, b) => ROOT_ORDER.indexOf(a.role) - ROOT_ORDER.indexOf(b.role));
    return { nodes: this.nodes, byId: this.byId, knots: this.knots(), limbs: this.limbs, limbOf: this.limbOf, threads: this.threads, fruits: this.fruits, captions: this.words ? this.captions : [], lanes, joints: this.joints,
      crown: this.crown, fray: this.fray, end: this.end, tip, stopped: story.stopped, live: this.live, right: Math.ceil(right + 14), front: Math.max(this.x, tip || 0),
      names: this.limbs.filter((L) => L.nameAt).map((L) => ({ id: 'name:' + L.key, agent: L.id, text: L.name.text, x: L.nameAt[0], y: L.nameAt[1], w: L.nameAt[2] })), tipY: axisAt(tip || (this.end ? this.end.x : 0)),
      top: Math.min(-120, ...this.taken.up.map((b) => b[1])), bottom: Math.max(120, ...this.taken.down.map((b) => b[3])),
      acted, roles: this.expected(acted), z: this.z, w: this.w, v: this.v, up: this.up, down: this.down };
  }
}

// ---- where words may stand ------------------------------------------------------------------------------------------------
function trunkPlaces(s, x, z) {
  // (the wood swells round the step: free of it, and of the lanes under the trunk)
  const W = coreAt(x), R = knotOf(sizeOf(s) / 2, z).R, above = axisAt(x) - Math.hypot(W, R) - 11, below = axisAt(x) + Math.hypot(W + LANES, R) + 11;
  if (s.kind === 'task') return [{ x0: x - 8, y1: above - 20 }, { x0: x - 8, y1: above }];
  if (s.kind === 'ready') return [{ x0: x - 44, y0: below, side: 'down' }, { x1: x + 40, y0: below, side: 'down' }, { x1: x + 14, y1: above }, { x0: x - 44, y0: below + 24, side: 'down' }];
  if (s.kind === 'split') return [{ x1: x + 6, y1: above }, { x1: x + 6, y0: below, side: 'down' }, { x1: x - 20, y1: above - 40 }];
  return [{ x0: x - 40, y1: above }, { x1: x + 40, y1: above }, { x0: x - 40, y0: below, side: 'down' }, { x1: x + 40, y0: below, side: 'down' }, { x1: x + 40, y1: above - 40 }];
}

// Beside the leaves of a limb: left of them or right of them, at the heights where they leave room, or under them.
function limbPlaces(form, side, end, clumps) {
  if (form === 'low') return [{ x0: end[0] + 78, yc: end[1] }, { x1: end[0] - 66, y1: end[1] - 14 }, { x0: end[0] - 20, y1: end[1] - 52 }];
  const left = Math.min(...clumps.slice(0, 3).map((c) => c.x - c.rx * 1.08)) - 7, right = Math.max(...clumps.slice(0, 3).map((c) => c.x + c.rx * 1.08)) + 7;
  const low = side * (Math.max(...clumps.slice(0, 3).map((c) => side * c.y + c.ry * 1.08)) + 7);
  if (side < 0) {
    // (over the small clump that stands lower on its left)
    const foot = clumps.slice(3).filter((c) => c.x < end[0])[0], over = foot ? foot.y - foot.ry * 1.08 - 12 : end[1] - 20;
    return [{ x1: left - 5, y1: over }, { x1: left - 5, y1: over - 24 }, { x1: (foot ? foot.x - foot.rx * 1.08 : left) - 14, y0: end[1] - 60 }, { x0: right + 6, y0: end[1] - 96 }, { x0: right + 6, y0: end[1] - 60 }];
  }
  if (form === 'checker') return [{ x0: end[0] - 12, y0: low + 4 }, { x0: right + 6, y0: end[1] + 14 }, { x0: right + 6, y0: end[1] - 40 }, { x0: end[0] + 50, y0: low - 6 }];
  return [{ x1: left - 5, y0: end[1] + 22 }, { x1: left - 5, y0: end[1] + 44 }, { x1: left - 26, y0: end[1] + 4 }, { x0: right + 6, y0: end[1] + 40 }];
}

// Close by the end step of a limb without leaves.
function barePlaces(side, end, r) {
  const [x, y] = end, far = side < 0 ? 'y1' : 'y0', out = y + side * (r + 24);
  return [{ x0: x + r + 20, yc: y + side * 10 }, { xc: x, [far]: out }, { x1: x + r, [far]: out }, { x0: x - r, [far]: out }, { x0: x + r + 20, yc: y + side * 46 }, { x1: x - r - 14, yc: y + side * 40 }];
}

// And wherever else around a step there may be room: the nearest places first.
function nearPlaces([x, y]) {
  const out = [];
  for (const [a, b] of [[60, 0], [40, 60], [40, -60], [90, 40], [90, -40], [60, 100], [60, -100], [120, 80], [120, -80], [150, 0]]) for (const s of [1, -1]) out.push(s > 0 ? { x0: x + a, yc: y + b } : { x1: x - a, yc: y + b });
  return out;
}

// ---- the crown ------------------------------------------------------------------------------------------------------------
// The end of a run that completed: around the end step at x the trunk parts into six limbs. [where it leaves the trunk,
// its line, its clumps: [how far along the line, x, y, half width, half height, depth, z]].
const CROWN_FOOT = 76;      // how far to the left of the end the wood of the crown's first limbs reaches
const CROWN = [
  [-68, [[-68, -8, -6], [-32, -42, -10], [4, -94, -14], [34, -146, -16], [57, -202, -18], [73, -248, -18]], [[0.98, 73, -272, 51, 44, 34, -16], [0.70, 63, -200, 39, 38, 28, -20], [0.80, 114, -238, 43, 40, 30, -12]]],
  [-48, [[-48, -10, 0], [0, -46, 4], [44, -94, 6], [88, -130, 4], [128, -164, 0], [162, -176, -4]], [[0.98, 164, -198, 53, 52, 36, -4], [0.72, 133, -212, 43, 42, 30, -14], [0.66, 137, -138, 42, 33, 28, 8]]],
  [-28, [[-28, -12, 4], [18, -54, 6], [67, -90, 8], [121, -106, 6], [164, -98, 2], [200, -86, 0]], [[0.98, 204, -112, 46, 50, 36, 0], [0.66, 175, -76, 41, 27, 28, 10]]],
  [-28, [[-28, -10, 4], [18, 34, 6], [67, 72, 8], [121, 84, 6], [164, 76, 2], [200, 64, 0]], [[0.98, 207, 84, 45, 48, 36, 0], [0.66, 173, 102, 40, 30, 28, 10]]],
  [-50, [[-50, -10, 0], [-5, 32, 4], [36, 82, 6], [79, 126, 4], [120, 154, 0], [157, 168, -4]], [[0.66, 132, 128, 40, 31, 28, 8], [0.98, 166, 180, 52, 47, 36, -4], [0.72, 130, 208, 44, 40, 30, -14]]],
  [-70, [[-70, -8, -6], [-40, 34, -10], [-14, 88, -14], [12, 138, -16], [38, 184, -18], [60, 222, -18]], [[0.80, 107, 224, 44, 38, 30, -12], [0.70, 52, 186, 39, 36, 28, -20], [0.98, 66, 242, 52, 40, 34, -16]]],
];
function crownOf(x, v) {
  const mid = axisAt(x);
  return { key: 'crown', x, x0: x - 130, leafColor: COLOR.crown, limbs: CROWN.map(([leave, line, clumps], i) => ({ leave: x + leave,
    line: wiggle(curve(line.map(([a, b, z]) => [x + a, a < 0 && Math.abs(b) < 14 ? axisAt(x + a) + b * 0.4 : mid + b * v, z])), new Rng('crown' + i), 3, 88, 0.25),
    clumps: clumps.map(([depart, a, b, rx, ry, rz, z]) => ({ depart, x: x + a, y: mid + b * v, z, rx, ry: ry * Math.max(0.72, v), rz })) })) };
}

// ---- the roots ---------------------------------------------------------------------------------------------------------------
// Each role's place on the left, in px of the screen from the trunk's level (`up` and `down`: the room above and below it):
// its bundle of roots at `y`, its name above it (the roles above the trunk and the coder) or under it. They share the
// height; with four roles the bundles lie where the picture has them. The room of the
// roles that are sure to act is kept from the start, so the ones that stand need not move when they do.
export function rootRows(acted, roles, up, down) {
  const top = -up + 26, bottom = down - 66, rows = [], agents = roles.map((role) => acted.find((a) => a.role === role) || { role });
  const size = { completion: [76, 38], runtime: [58, 26], triage: [44, 18], coder: [88, 42], revision: [58, 26], adversary: [74, 34], checker: [66, 30] };
  const above = agents.filter((a) => ['completion', 'runtime', 'triage', 'coder', 'revision'].includes(a.role)), below = agents.filter((a) => !above.includes(a));
  const NAME = 44, spanOf = (list) => list.reduce((s, a) => s + NAME + size[a.role][0], 0);
  // from the trunk outwards: the coder's bundle ends a little above the trunk's own level, the adversary's begins under it
  const upRoom = -32 - top, downRoom = bottom - 34, fu = Math.min(1, upRoom / Math.max(1, spanOf(above))), fd = Math.min(1, downRoom / Math.max(1, spanOf(below)));
  let y = -28;
  const spare = Math.max(0, upRoom - spanOf(above)) / Math.max(1, above.length);
  for (const a of above.slice().reverse()) {
    const h = size[a.role][0] * fu, bundle = y - h / 2;
    y -= h + NAME * Math.max(0.8, fu);
    rows.unshift({ agent: a, y: bundle, spread: size[a.role][1] * fu, name: y - 2, above: true });
    y -= Math.min(28, spare);
  }
  y = 34;
  const spareDown = Math.max(0, downRoom - spanOf(below)) / Math.max(1, below.length);
  for (const a of below) {
    const h = size[a.role][0] * fd, bundle = y + h / 2;
    y += h;
    rows.push({ agent: a, y: bundle, spread: size[a.role][1] * fd, name: y + 4, above: false });
    y += NAME * Math.max(0.8, fd) + Math.min(24, spareDown);
  }
  return rows.filter((row) => row.agent.id != null);
}

// ---- words and numbers of the story -----------------------------------------------------------------------------------------
function taskWords(s) {
  const title = String(s.caption || s.title || '').replace(/^Task: /, '');
  return title ? 'Task: ' + (/^[A-Z][a-z]/.test(title) ? title.charAt(0).toLowerCase() + title.slice(1) : title) : '';
}

// How many claims the adversary made and how many of them the checker kept, as far as the record or the descriptions say.
const NUMBER = { no: 0, one: 1, two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7, eight: 8, nine: 9, ten: 10 };
const numberOf = (text) => (text == null ? null : /^\d+$/.test(text) ? +text : NUMBER[String(text).toLowerCase()] ?? null);
export function claimsOf(attack, check) {
  const kept = /^(\d+) kept/.test(check.verdict || '') ? +RegExp.$1 : 0;
  let claimed = null;
  const said = /^(\d+) findings? claimed/.exec(attack.verdict || '');
  if (said) claimed = +said[1];
  const of = /\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten) of (?:the )?(\d+|two|three|four|five|six|seven|eight|nine|ten)\b/i.exec(check.title || '');
  if (claimed == null && of && /claim|finding|defect/i.test(check.title)) claimed = numberOf(of[2]);
  const words = /\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten) (?:possible |claimed |new )?(?:defects?|findings?|claims?|bugs?|problems?)\b/i.exec(attack.title || '');
  if (claimed == null && words) claimed = numberOf(words[1]);
  if (claimed == null && /^possible/.test(attack.verdict || '') && !kept) claimed = 1;
  return { claimed: claimed == null ? kept : Math.max(claimed, kept), kept };
}

function thinned(P) { return P.filter((_, i) => i % 4 === 0 || i === P.length - 1); }

export function clockText(sec) {
  const s = Math.max(0, Math.round(sec)), h = Math.floor(s / 3600), two = (v) => String(v).padStart(2, '0');
  return (h ? h + ':' : '') + two(Math.floor((s % 3600) / 60)) + ':' + two(s % 60);
}

// ---- the limbs as wood -------------------------------------------------------------------------------------------------------
// What treewood.js needs to grow a limb.
export function woodSpec(L) {
  const color = COLOR[L.role] != null ? COLOR[L.role] : 0, sEnd = L.iEnd * STEP;
  if (L.form === 'skip' || L.state === 'dashed') return null;
  const n = L.form === 'helper' ? 3 : FORMS[L.form].clumps.length, clumps = (L.clumps || []).slice();
  // the strands from the limb's left side to its right, as their clumps lie
  const list = [];
  if (L.form === 'helper') {
    const at = (i) => clumps[clumps.length - 3 + i] || null;
    for (let i = 0; i < 3; i++) list.push({ clump: L.ends.length ? at(i) : null, leave: L.ends.length && at(i) ? at(i).leave : -i * 9 });
    for (let i = 0; i < clumps.length - 3; i++) list.push({ clump: clumps[i], leave: clumps[i].leave });
  } else {
    // (while the check runs its first strands close round the knot of its end step)
    const end = L.state === 'stub' ? 18 : 34;
    for (let i = 0; i < n; i++) list.push({ clump: clumps[i] || null, leave: i < 3 && (L.state === 'open' || L.state === 'stub') ? end : FORMS[L.form].clumps[i][6] });
  }
  const a = L.line[Math.max(0, L.iEnd - 4)], b = L.line[L.iEnd], tx = b[0] - a[0], ty = b[1] - a[1], T = Math.max(Math.hypot(tx, ty), 1e-6);
  list.forEach((s, i) => { s.off = s.clump ? (-ty / T) * (s.clump.x - b[0]) + (tx / T) * (s.clump.y - b[1]) : i; });
  const rank = list.slice().sort((p, q) => p.off - q.off);
  const strands = list.map((s) => ({ order: rank.indexOf(s) - (list.length - 1) / 2, depart: clamp(sEnd + s.leave, 24, (L.line.length - 1) * STEP), clump: s.clump }));
  return { key: L.key, color, r: L.r, line: L.line, sEnd, end: L.end, state: L.state === 'stub' ? 'open' : L.state, strands, lane: L.lane, taper: L.form === 'helper' ? 620 : FORMS[L.form].taper,
    least: L.form === 'helper' ? 0.6 : 0.36, spacing: L.form === 'helper' || L.form === 'low' ? 9.6 : 11.6, from: L.parent ? null : trunkPart(L.x, L.side), pull: [0.2, 0],
    leaf: L.form === 'helper' || L.form === 'low' ? { along: 2, size: [4.4, 7.4] } : { along: 2 } };
}
// Where a helper's strands come from inside the trunk.
function trunkPart(x, side) { const out = []; for (let q = x - 60; q < x - 6; q += STEP) out.push([q, axisAt(q) + side * coreAt(q) * 0.5, -6]); return out; }
