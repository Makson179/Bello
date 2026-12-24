// Where everything of the tree view stands, from the story (story.js) alone. No DOM: tree.js draws it, tests read it.
//
// The tree lies along the time axis. Its trunk is the coder and runs to the right from the edge of the ground; a check
// is a limb, up from the trunk (the completion review, the supervisor, cheap triage) or down from it (the adversary),
// with its own steps on it and its verdict at its end; what it found flows back from there into the trunk. The findings
// checker reads what the adversary claims, so its limb goes on from the adversary's last step: one way from the trunk
// through both of them and back. A helper (a subagent) is a branch that parts from the trunk, goes along beside it and
// flows back into it where the coder takes its result (treeloop.js); a plate in its wood says who it is. Leaves show a
// check that passed, a bare limb one that was sent back, and the crown grows when the run completes. Numbers are px: x
// from the edge of the ground, y from the trunk's middle, up is negative.
//
// Two rules hold everywhere. Steps are placed in the order of their times and none stands left of an earlier one
// (steps of different agents within a few seconds may share an x). And what stands stays where it is while the run goes
// on: a step, a limb and its words get their places when they come, free of all that is there by then, and what comes
// later goes further right until it has room. So a tree that grew step by step equals one drawn at once.

import { STEP, Rng, clamp, curve, ease, wiggle } from './treemath.js';
import { BACK, IN, INSIDE, backY, branchY, levelOf, lineOver, runOf } from './treeloop.js';
import { TRUNK, axisAt, coreAt } from './treeform.js';
import { WOOD, knotOf, plateKnot } from './treeknots.js';
import { sizeOf } from './treenodes.js';
import { COLOR } from './treepaint.js';

const SHARE = 3;            // steps of different agents within this many seconds may share an x
const ORDER = 7;            // px from a step to the next one in time on another part of the tree, at least
const FIRST = 38;           // where the first step stands
const FOOT = [6, 40];       // how far the wood of a limb reaches to the left and to the right of where it leaves the trunk
const JOINT = 26;           // px the joint is long where a revision coder took over
const TIP = 54;             // how far the trunk goes on past its last step while the run goes on
const WORDS = 160;          // px a caption is wide, as a rule
const LINE_H = 20, TIME_H = 18;
const FACE = 'px Geist, Inter, system-ui, sans-serif', SAY = 14.5, NAME = 13;
const ROOM = { up: 312, down: 298 };   // the room above and below the trunk that the forms below are made for
const TALLER = 1.2;
const ONWARD = 130;         // px from the adversary's last step to the findings checker's, at least
const NAME_OFF = 21;        // px from the middle of a helper's branch to its name
// The plate at the beginning of a helper's branch: who it is, and under that what it works on. It is as wide as its words,
// `most` at the most; the steps leave it that much room from the start, for what a helper works on is known a little later.
export const PLATE = { most: 124, least: 72, pad: 6, one: 24, two: 37, who: '600 12.5', does: '400 11.5' };
const CHECK_KIND = new Set(['verdict', 'escalate', 'intervene', 'decision', 'skip']);
const LATE = new Set(['finish', 'handoff', 'skipped', 'ready', 'trigger', 'escalate']);   // links that bring nothing back to the coder

export const ROOT_ORDER = ['completion', 'runtime', 'triage', 'coder', 'revision', 'adversary', 'checker'];

// ---- the forms of the limbs -----------------------------------------------------------------------------------------
// path: from the trunk's middle outwards ([along, away]); node: where the end step stands; past: how the line goes on
// behind it; clumps: [along, away from the end step, half width, half height, depth, z, where on the line its strand
// leaves (px from the end step)].
const FORMS = {
  review: { path: [[0, 6], [36, 46], [56, 96], [73, 142], [90, 178]], past: [[108, 206], [131, 236]], r: 4.5, taper: 215, clumps: [
    [26, 70, 54, 50, 40, -4, 60], [50, 6, 40, 36, 32, -14, -14], [-28, 46, 40, 44, 30, 8, -18], [34, -50, 31, 28, 26, -20, -82], [-70, -28, 28, 34, 24, 12, -88]] },
  adversary: { path: [[0, 12], [33, 44], [51, 88], [70, 127], [88, 160]], past: [[102, 186], [117, 210]], r: 4.6, taper: 200, clumps: [
    [0, 62, 54, 48, 38, -2, 46], [-52, 36, 42, 42, 30, 10, -24], [38, 44, 32, 30, 28, -14, 14], [-77, -26, 28, 34, 24, 14, -88]] },
  checker: { path: [[0, 12], [34, 44], [53, 86], [72, 121], [90, 151]], past: [[103, 173], [118, 192]], r: 4.4, taper: 195, clumps: [
    [31, 46, 45, 38, 34, -2, 44], [53, -8, 36, 32, 26, -12, -36], [-6, 46, 24, 25, 24, 12, -34]] },
  // (the checker's when it goes on from the adversary's end: nearly level, its leaves below it)
  onward: { path: [[0, 0], [ONWARD, 0]], past: [[16, 24], [30, 52]], r: 4.3, taper: 260, clumps: [
    [16, 56, 48, 40, 34, -2, 40], [56, 36, 34, 28, 26, -12, 8], [-20, 42, 32, 29, 26, 12, -26]] },
  low: { path: [[0, 6], [30, 36], [58, 64], [92, 84], [118, 88]], past: [[138, 94], [156, 104]], r: 4.0, taper: 260, level: 88, clumps: [
    [34, 14, 30, 22, 20, -2, 30], [6, 24, 24, 16, 18, 6, -10], [-34, 20, 22, 15, 16, -10, -46]] },
  under: { path: [[0, 6], [20, 27], [38, 43], [60, 52]], past: [[72, 56], [84, 59]], r: 3.4, taper: 150, clumps: [
    [21, 2, 17, 10, 12, -2, 22], [2, 9, 12, 7, 10, 5, -8], [16, -9, 11, 7, 9, -6, -20]] },
  twig: { path: [[0, 6], [18, 34], [34, 60], [48, 86]], past: [[56, 102]], r: 2.6, taper: 130, clumps: [] },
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
  // the tree is drawn smaller than it is (they do not get as small as the wood does, so they need more of its px); plates:
  // whether the helpers' branches have them (not on a tree so small that nobody can read them); brief: on a narrow screen
  // the name over a branch is only "Subagent 1".
  constructor(story, { up = 338, down = 350, measure, label, captions = 'story', plates = true, brief = false, step = 1, say = 1 } = {}) {
    this.story = story;
    this.z = step; this.w = say;
    this.gap = WOOD * step;                         // px of wood between the rims of two steps
    this.measure = measure || ((text) => text.length * 7.2);
    this.label = label || clockText;
    this.words = captions !== 'hover'; this.plates = plates; this.brief = brief;
    // less room than the forms are made for: they are drawn flatter; more of it: a little taller
    this.v = clamp(Math.min((up - 14) / ROOM.up, (down - 52) / ROOM.down), 0.55, TALLER);
    this.up = up; this.down = down;
    this.live = !story.ended && !story.stopped;
    this.nodes = []; this.byId = new Map(); this.limbs = []; this.limbOf = new Map(); this.captions = []; this.joints = [];
    this.taken = { up: [], down: [] };
    this.x = 0; this.t = -Infinity;                 // the last step placed: where, and its time
    this.trunk = { x: FIRST - this.rOf({ kind: 'task' }) - this.gap, r: 0, last: null };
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
      if (l.kind === 'result' && helpers.has(f.agent)) helpers.get(f.agent).results.push({ t: t.t, to: t.id });
      if (l.kind === 'escalate' && checks.has(t.id)) checks.get(t.id).after = f.id;
      if (l.kind === 'trigger' && checks.has(t.id)) checks.get(t.id).after = checks.get(t.id).after || f.id;
    }
    this.links = story.links;
    const end = story.steps.find((s) => s.kind === 'end'), broken = story.stopped || (!!end && end.color !== 'ok');
    const seen = new Set(), at = new Map(story.steps.map((s, i) => [s.id, i]));
    story.steps.forEach((s, i) => {
      if (s.hidden) {
        const h = s.kind === 'substart' ? helpers.get(s.agent) : null;
        if (h && !seen.has(h.id)) { seen.add(h.id); h.start = s.t; push(s.t, 0, 'helper', { h, order: i }); }
        return;
      }
      const c = checks.get(s.id);
      if (c) {
        push(c.start, 0, 'open', { c, order: at.get(s.id + ':wake') ?? i - 0.5 });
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
      if (own) { const t = Math.min(Math.max(s.t, own.start), own.end); push(t, 1, 'onLimb', { s, c: own, order: t >= own.end ? at.get(own.id) - 0.25 : i }); return; }
      push(s.t, 1, 'onTrunk', { s, order: i, role: roleOf(s.agent) });
    });
    for (const h of helpers.values()) {
      if (!seen.has(h.id)) { const g = h.agent.segs[0]; h.start = g ? g.t0 : 0; push(h.start, 0, 'helper', { h, order: 0 }); }
      const a = h.agent, busy = this.live && !a.closed && ['work', 'nnfc', 'wait'].includes(a.nowType);
      const segs = a.segs.filter((g) => g.t1 != null && g.type !== 'idle' && g.type !== 'done'), last = segs.length ? segs[segs.length - 1].t1 : 0;
      h.open = busy;
      h.waits = this.live && !a.closed;                                    // (its result may still come)
      h.broken = broken && !h.results.length;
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

  captionOf(s, wide = false) {
    const text = s.kind === 'task' ? taskWords(s) : s.captioned ? s.caption : '';
    if (!text) return null;
    const { lines, w } = wide ? this.wrap(text, 420 * this.w, 1) : this.wrap(text), time = this.label(s.kind === 'verdict' && s.live && s.start != null ? s.start : s.t);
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
      if (y0 < -this.up + 8 || y0 + h > this.down - 54 || (!inside && y0 < TRUNK.far + 8 && y0 + h > -TRUNK.far - 8) || own.some((o) => hit(box, o, 3))) return;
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

  // The checks whose findings reach the coder at this step.
  sources(s) {
    const out = [];
    for (const l of this.links) {
      if (l.to !== s.id && l.to !== s.id + ':wake') continue;
      const L = this.limbOf.get(l.from);
      if (L && L.node && !L.back && !LATE.has(l.kind)) out.push({ L, kind: l.kind });
    }
    return out;
  }

  onTrunk({ s, role }) {
    if (s.kind === 'end') { this.finish(s); return; }
    const r = this.rOf(s), T = this.trunk, from = this.sources(s), back = this.resultsFor(s), joint = s.kind === 'restart' && s.icon === 'revision' ? JOINT + this.gap : 0;
    let x = Math.max(Math.max(T.x + T.r, this.foot) + this.gap + joint + r, this.after(s.t, from.length > 0 || back.length > 0));
    for (const { L } of from) x = Math.max(x, L.node.x + backRoom(L));
    for (const L of back) x = Math.max(x, this.backAt(L));
    const c = this.captionOf(s);
    // a step that sets something off keeps the room for it: the review's limb over a "ready", the helpers beside a split
    const needs = s.kind === 'ready' && this.reviewed() ? [[this.reserve('review', 'completion').map(([a, b, c2, d]) => [a + 14, b, c2 + 14, d]), 'up']] : [];
    if (s.kind === 'split') for (const side of ['up', 'down']) needs.push([[[20, side === 'up' ? -levelOf(1) - 20 : 44, 230, side === 'up' ? -30 : levelOf(1) + 20]], side]);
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
    if (joint) this.joints.push(x - r - this.gap - JOINT / 2);
    T.x = x; T.r = r; T.last = n;
    this.placed(x, s.t);
    if (seat) { this.take([seat.box], seat.where); this.putWords(c, seat); }
    for (const { L } of from) this.wayBack(L, n);
    for (const L of back) this.join(L, x);
  }

  reviewed() { const roles = this.story.model && this.story.model.run.roles; return !roles || roles.completion !== false; }
  // The branches of the helpers whose results a step takes.
  resultsFor(s) { return this.limbs.filter((L) => L.form === 'loop' && L.q.u1 == null && !L.bare && L.h.results.some((r) => r.to === s.id)); }

  // ---- checks -----------------------------------------------------------------------------------------------------------
  // The line of a form from the trunk at x on, its end step at `end` (further right than the form has it: the line goes
  // on level to it), and how it goes on behind it.
  lineOf(form, side, x, key, end = null) {
    const F = FORMS[form], v = form === 'low' ? Math.min(1, this.v) : form === 'under' || form === 'twig' ? 1 : this.v, y0 = axisAt(x), P = F.path.map(([a, b]) => [x + a, y0 + side * b * v]), N = P[P.length - 1];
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
    if (form !== 'twig') line = wiggle(line, new Rng(key + '/line'), 1.6, 270, 0.12);   // (long and low: its steps stand on it)
    let s = 0, near = Infinity;
    line.forEach((p, i) => { const d = Math.hypot(p[0] - to, p[1] - ctrl[ctrl.length - 1][1]); if (d < near) { near = d; s = i; } });
    return { line, iEnd: s, end: [line[s][0], line[s][1]] };
  }

  // The line from the adversary's last step on to the findings checker's: nearly level, its height a function of x alone, so
  // what stands on it stays where it is when it gets longer; behind its end it goes down to its leaves.
  onwardOf(before, key, end = null) {
    const [x0, y0] = before.end, to = Math.max(x0 + ONWARD, end || 0), ph = new Rng(key).range(0, 6.28), ctrl = [];
    const y = (x) => y0 + 7 * ease((x - x0) / 80) + 2.4 * Math.sin((x - x0) / 60 + ph) * clamp((x - x0) / 60, 0, 1);
    for (let x = x0; x < to - 14; x += 24) ctrl.push([x, y(x)]);
    ctrl.push([to, y(to)]);
    const line = curve([...ctrl, ...FORMS.onward.past.map(([a, b]) => [to + a, y(to) + b * this.v])]).map(([a, b]) => [a, b, 6]);
    let i = 0;
    while (i < line.length - 1 && line[i][0] < to - STEP / 2) i++;
    return { line, iEnd: i, end: [line[i][0], line[i][1]] };
  }
  // The line of a limb, its end step at `end` or further right.
  lineFor(L, end = null) { return L.before ? this.onwardOf(L.before, L.key, end) : this.lineOf(L.form, L.side, L.x, L.key, end); }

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
    let form = s.kind === 'skip' ? 'twig' : ROLE_FORM[c.role];
    const n = (this.count.get(c.role) || 0) + 1, key = c.role + ':' + n;
    this.count.set(c.role, n);
    // the findings checker reads what the adversary claims: its limb goes on from the adversary's last step
    const claims = c.role === 'checker' ? this.last('adversary') : null;
    if (claims && claims.node && !claims.live && !claims.then) { this.onward(claims, c, key); return; }
    // it leaves the trunk at the step that set it off, or under the end of the limb that did
    let x = T.x + T.r + this.gap + FOOT[0];
    if (c.role === 'adversary') x = Math.max(x, this.x - 60);
    if (c.role === 'checker') x = Math.max(x, this.x - 20);
    x = Math.max(x, this.base[where] + (this.base[where] ? FOOT[0] + FOOT[1] + this.gap : 0));
    const at = (f, x0) => {
      const L = this.lineOf(f, side, x0, key), clumps = this.clumpsOf(f, side, L.end, key, 1.12), boxes = lineBoxes(L.line, 14 * this.z + 1, 5);
      const out = f === 'under' ? 17 * this.z + 3 : 30;
      boxes.push([L.end[0] - out, L.end[1] - out, L.end[0] + out, L.end[1] + out]);
      for (const q of clumps) boxes.push(...clumpBoxes(q));
      return { L, clumps, boxes };
    };
    let P = at(form, x), dx = this.push(P.boxes, where, 4, true);
    // a helper's branch lies over it: a lower form fits between that and the trunk
    if (form === 'low') { const over = (boxes) => this.taken[where].some((o) => o.loop && boxes.some((b) => hit(b, o))), low = at('under', x); if (over(P.boxes)) { form = 'under'; P = low; dx = this.push(P.boxes, where, 4, true); } }
    if (dx > 120 && form === 'review') { const low = at('low', x), d = this.push(low.boxes, where, 4, true); if (d < dx) { form = 'low'; P = low; dx = d; } }
    if (dx && dx < Infinity) { x += dx; P = at(form, x); }
    const L = { id: c.id, key, role: c.role, side, form, x, line: P.L.line, iEnd: P.L.iEnd, end: P.L.end, r: FORMS[form].r, steps: [], node: null, state: 'open', work: c.work,
      start: c.start, next: null, c, boxes: P.boxes, where, s: 0, live: c.live, ends: [], marks: [] };
    if (s.kind !== 'escalate' && s.kind !== 'skip') this.keepSeat(L, P.clumps);
    this.take(L.boxes, where);
    this.base[where] = L.x;
    this.foot = Math.max(this.foot, L.x + FOOT[1]);
    // its first step stands where it has come out of the trunk
    while (L.s < 60 && Math.abs(L.line[Math.round(L.s / STEP)][1] - axisAt(L.x)) < coreAt(L.x) + 2) L.s += STEP;
    this.limbs.push(L);
    this.limbOf.set(c.id, L);
    if (c.after) L.after = c.after;
  }

  // The findings checker's limb, on from the adversary's last step (`before`). It is as long as its end step, its leaves, its
  // words and the way back need to be free of what is there.
  onward(before, c, key) {
    const where = before.where, form = 'onward', ends = (to) => {
      const line = this.onwardOf(before, key, to), clumps = this.clumpsOf(form, before.side, line.end, key, 1.12), [x, y] = line.end;
      return { line, clumps, boxes: [[x - 30, y - 30, x + 30, y + 30], ...clumps.flatMap((q) => clumpBoxes(q)), ...backBoxes({ side: before.side, u0: x, v0: y, u1: x + BACK })] };
    };
    let P = ends(null);
    for (let round = 0; round < 12; round++) { const dx = this.push(P.boxes, where, 4, true); if (!dx || dx === Infinity) break; P = ends(P.line.end[0] + dx); }
    const L = { id: c.id, key, role: c.role, side: before.side, form, before, x: before.end[0], line: P.line.line, iEnd: P.line.iEnd, end: P.line.end, r: FORMS[form].r, steps: [], node: null, state: 'open', work: c.work,
      start: c.start, next: null, c, boxes: P.boxes, where, s: before.node.r, live: c.live, ends: [], marks: [] };
    before.then = L.id;                             // (one limb goes on from it, no more)
    this.keepSeat(L, P.clumps);
    this.take(L.boxes, where);
    this.limbs.push(L);
    this.limbOf.set(c.id, L);
  }

  // The words a limb will have when it ends well, beside its leaves; free of what is there now.
  keepSeat(L, clumps) {
    if (!this.words) return;
    const seat = this.seat({ w: WORDS * this.w, h: 78 * this.w }, limbPlaces(L.form, L.side, L.end, clumps), L.where, { own: L.boxes });
    if (!seat) return;
    L.seat = seat;
    if (seat.dx) { for (const b of [...L.boxes, seat.box]) { b[0] += seat.dx; b[2] += seat.dx; } this.shift(L, seat.dx); }
    L.due = L.end[0];
    L.boxes = [...L.boxes, seat.box];
  }

  // (before anything else knows where it is)
  shift(L, dx) {
    if (!L.before) L.x += dx;
    const P = this.lineFor(L, L.before ? L.end[0] + dx : null);
    L.line = P.line; L.iEnd = P.iEnd; L.end = P.end;
  }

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
    const need = this.after(s.t), last = L.marks[L.marks.length - 1], rest = r + this.gap + this.rOf({ kind: 'verdict' }) + 3;
    const free = (i) => L.line[i][0] >= need && (last ? Math.hypot(L.line[i][0] - last.x, L.line[i][1] - last.y) >= last.r + this.gap + r : i * STEP >= L.s + this.gap + r);
    let i = 0;
    for (let round = 0; round < 6; round++) {
      i = Math.ceil(L.s / STEP);
      while (i < L.line.length - 1 && !free(i)) i++;
      const lack = i * STEP + rest - L.iEnd * STEP;
      if (lack <= 0) break;
      const P = this.lineFor(L, Math.max(L.end[0] + lack + 1, need + rest));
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
      let i = Math.ceil((L.s + this.gap + r) / STEP);
      const least = this.after(s.t);
      if (L.line[L.iEnd][0] < least) { const P = this.lineFor(L, least + 4); L.line = P.line; L.iEnd = P.iEnd; }
      while (i < L.iEnd && L.line[i][0] < least) i++;
      const p = L.line[i];
      L.node = this.node(s, p[0], p[1], { limb: L.id });
      L.marks.push(L.node);
      L.s0 = L.s = i * STEP + r; L.iEnd = i; L.end = [p[0], p[1]]; L.state = 'stub';
      this.placed(p[0], s.t);
      return;
    }
    const need = Math.max(this.after(s.t), L.next ? L.line[0][0] + FORMS[L.form].path[FORMS[L.form].path.length - 1][0] : 0);
    // its end step stands behind its last one, and not left of what came before: else the limb gets longer
    const last = L.marks[L.marks.length - 1], lack = () => (last ? last.r + this.gap + r - Math.hypot(L.end[0] - last.x, L.end[1] - last.y) : 0);
    for (let round = 0, more = !!L.next; round < 6 && (more || need > L.end[0] + 2 || lack() > 0.2); round++, more = false) {
      const P = this.lineFor(L, more ? need : Math.max(need, L.end[0] + Math.max(0, lack()) + 1));
      L.line = P.line; L.iEnd = P.iEnd; L.end = P.end;
    }
    const [x, y] = L.end;
    L.state = c.live ? 'open' : s.kind === 'skip' || c.never || c.dropped || c.failed || s.verdict === 'sent back' || s.kind === 'intervene' ? 'bare' : 'leaves';
    L.node = this.node(s, L.end[0], L.end[1], { limb: L.id, bad: c.failed, quiet: !c.failed && (c.never || c.dropped) });
    this.placed(L.end[0], s.t);
    // what it takes now, in place of the room it kept
    this.free(L.boxes, L.where);
    const size = 0.84 + 0.28 * (1 - Math.exp(-L.work / 14));
    L.clumps = this.clumpsOf(L.form, L.side, L.end, L.key, size);
    // (its leaves keep clear of the steps on it)
    for (const q of L.clumps) for (let i = 0; i < 8 && L.marks.some((n) => ((q.x - n.x) / (q.rx + n.r + 4)) ** 2 + ((q.y - n.y) / (q.ry + n.r + 4)) ** 2 < 1); i++) q.x += q.x < L.end[0] ? -7 : 7;
    const boxes = [...lineBoxes(L.line.slice(0, L.state === 'leaves' ? undefined : L.iEnd + 1), 12, 5), [x - r - 7, y - r - 7, x + r + 7, y + r + 7], ...L.marks.map((n) => [n.x - n.r - 6, n.y - n.r - 9, n.x + n.r + 9, n.y + n.r + 6])];
    const leaves = L.clumps.flatMap((q) => clumpBoxes(q));
    if (L.state === 'leaves' || c.live) boxes.push(...leaves);
    // (what it found will flow back from here)
    if (!c.live && findsSomething(s)) boxes.push(...backBoxes({ side: L.side, u0: x, v0: y, u1: x + backRoom(L) }));
    const w = this.words ? this.captionOf(s, L.form === 'under') : null;
    if (w) {
      // among the leaves' neighbours when it ended well, close by the step otherwise
      const well = L.state === 'leaves', kept = L.seat && (L.before ? L.end[0] < L.due + 3 : L.end[0] - L.x < 125);
      let seat = well && kept && w.w <= WORDS * this.w + 2 && w.h <= 80 * this.w ? { ...L.seat, dx: 0 } : null;
      const own = well ? boxes : boxes.slice(0, boxes.length - (c.live ? leaves.length : 0)), least = [0, 0];
      if (!seat) seat = this.seat(w, well ? limbPlaces(L.form, L.side, L.end, L.clumps) : barePlaces(L.side, L.end, r), L.where, { own, least, stays: true });
      if (!seat) seat = this.seat(w, [...barePlaces(L.side, L.end, r), ...limbPlaces(L.form, L.side, L.end, L.clumps), ...nearPlaces(L.end)], L.where, { own, least, stays: true });
      if (seat) { this.putWords(w, seat); boxes.push(seat.box); if (c.live && L.seat) boxes.push(L.seat.box); }
    } else if (c.live && L.seat) boxes.push(L.seat.box);
    L.boxes = boxes;
    this.take(boxes, L.where);
  }

  // What a check found flows back to the coder: from its last step into the trunk, to the step `n` that reads it.
  wayBack(L, n) {
    if (L.back) return;
    L.back = { side: L.side, u0: L.node.x, v0: L.node.y, u1: n.x, to: n.id, color: L.role === 'runtime' || L.role === 'triage' ? 'runtime' : 'adversary' };
    this.take(backBoxes(L.back), L.where);
  }

  // ---- helpers ------------------------------------------------------------------------------------------------------------
  // A helper's branch parts from the trunk behind the step that started it and goes along beside it, on the nearest lane
  // that is free from there on, below and above in turn. (The branch of a helper's own helper parts from that branch.)
  helper({ h }) { this.branch(h, h.from ? this.byId.get(h.from.id) : null); }

  branch(h, from) {
    const under = from && from.limb ? this.limbOf.get(from.limb) : null, over = under && under.form === 'loop' && under.q.u1 == null ? under : null, start = from && (over || !from.limb) ? from : this.trunk.last;
    const n = (this.count.get('subagent') || 0) + 1, key = 'helper:' + n;
    let u0 = start ? start.x + start.r + 13 : FIRST;
    this.count.set('subagent', n);
    let best = null;
    for (const side of over ? [over.side] : [1, -1]) {
      const where = side < 0 ? 'up' : 'down', own = this.limbs.filter((L) => L.form === 'loop' && L.side === side && (L.q.u1 == null || L.q.u1 > u0)), open = own.filter((L) => L.q.u1 == null).length;
      const others = this.taken[where].filter((o) => !o.loop);
      for (let lane = over ? over.lane + 1 : 0; ; lane++) {
        if (own.some((L) => L.lane === lane)) continue;
        // (what else stands there: words, leaves, the limb of a check)
        const y = side * levelOf(lane), q = { side, level: levelOf(lane), u0, u1: null, ph: 0, over: over ? over.q : null }, run = runOf(q), out = [[u0 + run * 0.6, y - 18, Infinity, y + 18], ...(this.plates ? [[u0 + run, y - 27, u0 + run + PLATE.most * this.w + 20, y + 27]] : []), ...this.slope(q, u0, u0 + run)];
        const stands = others.some((o) => out.some((b) => hit(o, b, 2)));
        const cost = lane * 2 + open + (side < 0 ? 0.5 : 0) + (stands ? 3 : 0);
        if (!best || cost < best.cost) best = { cost, side, where, lane };
        if (!stands || lane > 9) break;
      }
    }
    const { side, where, lane } = best, plate = this.plateOf(h.agent), who = plate.who + (plate.does && !this.brief ? ' \u00b7 ' + plate.does : '');
    // (words that stand on its way out: it leaves behind them)
    for (let round = 0; round < 6; round++) {
      const way = { side, level: levelOf(lane), u0, u1: null, ph: 0, over: over ? over.q : null }, boxes = this.slope(way, u0, u0 + runOf(way));
      let more = 0;
      for (const o of this.taken[where]) if (!o.loop && o[2] < u0 + 260) for (const b of boxes) if (hit(o, b, 2)) more = Math.max(more, o[2] + 3 - b[0]);
      if (!more) break;
      u0 += more;
    }
    const q = { side, level: levelOf(lane), u0, u1: null, ph: new Rng(key).range(0, 6.28), over: over ? over.q : null };
    const L = { id: h.id, key, role: 'subagent', form: 'loop', side, where, lane, q, x: u0, over, r: 2.55, steps: [], marks: [], node: null, last: null, state: 'open', work: h.work, start: h.start, h, live: h.open, boxes: [],
      first: u0 + runOf(q) + 4, name: { text: who, w: this.measure(who, '400 ' + NAME * this.w + FACE) } };
    if (this.plates) {
      // (not where another branch passes on its way out or back)
      const near = PLATE.two * this.w / 2 + 14 * this.z, passes = (x) => this.limbs.some((o) => o.form === 'loop' && o.side === side && x > o.q.u0 && x < (o.q.u1 != null ? o.q.u1 : Infinity) && Math.abs(branchY(o.q, x) - branchY(q, x)) < near);
      let x = L.first;
      for (let i = 0; i < 40 && [x - 12, x + plate.w * 0.25, x + plate.w / 2, x + plate.w * 0.75, x + plate.w + 12].some(passes); i++) x += 8;
      L.plate = { ...plate, x0: x, x1: x + plate.w };
      L.first = x + PLATE.most * this.w + 17 + this.gap + this.rOf({ kind: 'activity' });
    }
    this.limbs.push(L);
    this.limbOf.set(h.id, L);
    this.room(L);
    return L;
  }

  // The words on a helper's plate, each cut where the plate ends, and its size.
  plateOf(agent) {
    const w = this.w, who = agent.startName || agent.name || 'Subagent', does = agent.name && agent.name !== who ? agent.name : '', room = (PLATE.most - 2 * PLATE.pad) * w;
    const size = (text, font) => this.measure(text, font.split(' ')[0] + ' ' + font.split(' ')[1] * w + FACE);
    const cut = (text, font) => { let t = text; while (t.length > 3 && size(t === text ? t : t + '\u2026', font) > room) t = t.slice(0, -1).trimEnd(); return t === text ? t : t + '\u2026'; };
    const lines = [cut(who, PLATE.who), ...(does ? [cut(does, PLATE.does)] : [])], wide = Math.max(size(lines[0], PLATE.who), does ? size(lines[1], PLATE.does) : 0);
    return { who, does, lines, w: Math.max(PLATE.least * w, Math.ceil(wide) + 2 * PLATE.pad * w), h: (does ? PLATE.two : PLATE.one) * w };
  }

  slope(q, a, b) {
    const out = [], half = 15 * this.z + 2;
    for (let u = a; u < b; u += 12) { const p = branchY(q, u + 6); if (Math.abs(p) > 34) out.push([u - 4, p - half, u + 16, p + half]); }
    return out;
  }

  // The place a branch takes, as it is now.
  room(L) {
    const { q } = L, run = runOf(q), half = 15 * this.z + 2, y = q.side * q.level, boxes = this.slope(q, q.u0, q.u0 + run);
    this.free(L.boxes, L.where);
    if (q.u1 == null) boxes.push([q.u0 + run, y - half, L.bare ? L.tip : Infinity, y + half]);
    else boxes.push([q.u0 + run, y - half, Math.max(q.u0 + run, q.u1 - run), y + half], ...this.slope(q, q.u1 - run, q.u1));
    if (L.plate) boxes.push([L.plate.x0 - 14, y - PLATE.two * this.w / 2 - 8, L.plate.x1 + 14, y + PLATE.two * this.w / 2 + 8]);
    for (const b of boxes) b.loop = true;
    L.boxes = boxes;
    this.take(boxes, L.where);
  }

  // The branches nearer to the trunk than this one that will come back later than it does: it changes places with them, one
  // after another, so that branches lie inside each other and do not cross. (Where the lane it leaves is taken by one that
  // was back earlier, it stays.)
  within(L) {
    const loops = this.limbs.filter((o) => o !== L && o.form === 'loop' && o.side === L.side), out = [];
    let lane = L.lane;
    for (;;) {
      const o = loops.filter((q) => q.over === L.over && q.q.u1 == null && !q.bare && q.lane < lane).sort((a, b) => b.lane - a.lane)[0];
      if (!o || o.q.u0 > L.q.u0 + 1 || loops.some((q) => q !== o && q.lane === lane && (q.q.u1 != null ? q.q.u1 : Infinity) > o.q.u0) || !this.clears(o, lane, L, o.lane) || !this.clears(L, o.lane, o, lane)) return out;
      out.push(o);
      lane = o.lane;
    }
  }

  // Whether the steps of a branch would stand clear of all others on another lane, when `but` goes to `its` lane for it.
  clears(L, lane, but, its) {
    const q = { ...L.q, level: levelOf(lane) }, p = { ...but.q, level: levelOf(its) };
    return L.marks.every((n) => { const y = branchY(q, n.x); return this.nodes.every((o) => o.limb === L.id || Math.hypot(o.x - n.x, (o.limb === but.id ? branchY(p, o.x) : o.y) - y) > o.r + n.r + this.gap); });
  }

  // The least x at which a branch can be back: its last step stands where it goes level still.
  backAt(L) {
    const inner = this.within(L), lane = (inner[inner.length - 1] || L).lane, q = { ...L.q, level: levelOf(lane) }, run = runOf(q);
    let x = Math.max(L.last ? L.last.x - 12 + (L.last.r - 12 * this.z) : 0, L.plate ? L.plate.x1 + 20 : L.q.u0 + run + Math.max(40, L.name.w - 60), this.x + ORDER - run) + run;
    // (its way back passes the words and the limbs that stand there, and the plates of the other branches)
    const others = [...this.taken[L.where].filter((o) => !o.loop), ...this.limbs.filter((o) => o !== L && o.plate && o.side === L.side).map((o) => this.plateBox(o))];
    for (let round = 0; round < 12; round++) {
      const boxes = this.slope({ ...q, u1: x }, x - run, x);
      let more = 0;
      for (const b of boxes) for (const o of others) if (o[2] < Infinity && hit(b, o, 4)) more = Math.max(more, o[2] + 4.5 - b[0]);
      if (!more) break;
      x += more;
    }
    return x;
  }

  // It is back at x: the coder takes the result there.
  join(L, x) {
    for (const o of this.within(L)) { const lane = o.lane; o.lane = L.lane; L.lane = lane; o.q.level = levelOf(o.lane); this.room(o); for (const n of o.marks) n.y = branchY(o.q, n.x); }
    L.q.level = levelOf(L.lane);
    L.q.u1 = x; L.live = false; L.state = 'back';
    for (const n of L.marks) n.y = branchY(L.q, n.x);
    this.room(L);
  }

  // A step of the helper, on its branch. (What it does after its result was taken is a branch of its own.)
  onHelper(s, h) {
    let L = this.limbOf.get(h.id);
    if (!L) return;
    if (L.q.u1 != null) L = this.branch(h, null);
    const r = this.rOf(s), back = this.resultsFor(s);
    let x = Math.max(this.after(s.t), L.last ? L.last.x + L.last.r + this.gap + r : L.first);
    for (const o of back) x = Math.max(x, this.backAt(o));
    // (not where another branch passes on its way out or back)
    const cross = this.limbs.filter((o) => o !== L && o.form === 'loop' && o.side === L.side && !(back.includes(o)));
    for (let i = 0; i < 40 && cross.some((o) => x > o.q.u0 && x < (o.q.u1 != null ? o.q.u1 : Infinity) && Math.abs(branchY(o.q, x) - branchY(L.q, x)) < r + 14 * this.z); i++) x += 6;
    const n = this.node(s, x, branchY(L.q, x), { limb: L.id, on: L.key });
    L.steps.push(s.id); L.marks.push(n); L.last = n;
    this.placed(x, s.t);
    for (const o of back) this.join(o, x);
  }

  // Where the helper is now, or how it ended when nobody took its result: it flows back when it was done, and it breaks
  // off when it failed or was stopped.
  rest({ h }) {
    const L = this.limbOf.get(h.id);
    if (!L || L.q.u1 != null) return;
    const last = L.last ? L.last.x + L.last.r : L.first;
    if (h.open || h.waits) {
      L.tip = Math.max(last + 30, h.open ? this.after(h.end) + 18 : 0, L.first + 26);
      if (h.open) this.placed(L.tip - 22, h.end);
    } else if (h.broken) {
      L.bare = true; L.live = false; L.state = 'bare'; L.tip = last + 60;
      if (L.last) L.last.bad = true;
      this.room(L);
      this.placed(last, h.end);
    } else {
      const x = Math.max(this.after(h.end), this.backAt(L));
      this.join(L, x);
      this.placed(x, h.end);
    }
  }

  // Where the plate of a branch stands.
  plateBox(L) { const { x0, x1, h } = L.plate, y = branchY(L.q, (x0 + x1) / 2); return [x0, y - h / 2, x1, y + h / 2]; }

  // The branches as they lie in the end: their lines, and their steps on them.
  settle() {
    const loops = this.limbs.filter((L) => L.form === 'loop');
    for (const L of loops) {
      const { q } = L;
      for (const n of L.marks) n.y = branchY(q, n.x);
      if (q.u1 == null && L.tip == null) L.tip = Math.max(L.last ? L.last.x + L.last.r : L.first, L.first) + 30;
      const a = q.u0 - INSIDE, b = q.u1 != null ? q.u1 + IN : L.tip;
      L.line = lineOver((u) => branchY(q, u), a, b);
      L.iEnd = L.line.length - 1;
      L.end = q.u1 != null ? [q.u1, branchY(q, q.u1)] : [L.tip, branchY(q, L.tip)];
      L.clumps = [];
    }
    for (const L of this.limbs) if (!L.clumps) L.clumps = [];
    if (this.words) for (const L of loops) this.placeName(L, loops);
  }

  // Where the plate of a branch is out of view, its name stands beside the level part of it, on the outer side; where
  // something is in its way it goes along the branch to the nearest free place, and if there is none, inside. (`nameFree`:
  // where else along the branch it may stand.)
  placeName(L, loops) {
    const { q } = L, run = runOf(q), w = L.name.w, h = 15 * this.w, a = L.plate ? L.plate.x1 + 20 : q.u0 + run * 0.8, b = (q.u1 != null ? q.u1 - run * 0.8 : Math.max(L.tip, a + w + 10));
    if (b - a < w) return;
    const mid = (a + b) / 2, words = [...this.captions.map((c) => [c.x0, c.y0, c.x1, c.y1]), ...loops.filter((o) => o.nameBox).map((o) => o.nameBox), ...loops.filter((o) => o.plate).map((o) => this.plateBox(o))];
    const nodes = this.nodes.filter((n) => Math.abs(n.y - q.side * q.level) < 80);
    const clear = (box, wood, step) => {
      if (words.some((o) => hit(box, o, 6)) || (box[1] < TRUNK.far + 6 && box[3] > -TRUNK.far - 6)) return false;
      for (const n of nodes) { const dx = Math.max(box[0] - n.x, 0, n.x - box[2]), dy = Math.max(box[1] - n.y, 0, n.y - box[3]); if (Math.hypot(dx, dy) < n.r + step) return false; }
      for (const o of loops) {
        const from = o.q.u0, to = o.q.u1 != null ? o.q.u1 : o.tip;
        for (let u = Math.max(box[0] - 4, from); u <= Math.min(box[2] + 4, to); u += 5) { const y = branchY(o.q, u); if (y > box[1] - wood && y < box[3] + wood) return false; }
      }
      for (const o of this.limbs) if (o.form !== 'loop') for (const p of o.boxes) if (hit(box, p, 2)) return false;
      return true;
    };
    for (const [side, wood, step] of [[q.side, 13, 7], [-q.side, 13, 7], [q.side, 10, 3], [-q.side, 10, 3]]) {
      const near = q.side * q.level + side * NAME_OFF, y0 = side < 0 ? near - h : near, reach = Math.max(8, (b - a) / 2 + run);
      for (let off = 0; off <= reach; off += 8) for (const s of off ? [1, -1] : [1]) {
        const x0 = mid + s * off - w / 2, box = [x0, y0, x0 + w, y0 + h];
        if (!clear(box, wood, step)) continue;
        L.nameBox = box;
        L.nameFree = [];
        for (let u = a, from = null; u <= b - w + 8; u += 8) {
          const ok = u + 8 <= b - w + 8 && clear([u, y0, u + w, y0 + h], wood, step);
          if (ok && from == null) from = u;
          if (!ok && from != null) { L.nameFree.push([from, u - 8]); from = null; }
        }
        L.nameSpan = [a, b];
        return;
      }
    }
  }

  // ---- the end --------------------------------------------------------------------------------------------------------------
  finish(s) {
    const T = this.trunk, r = this.rOf(s), good = s.color === 'ok';
    let x = Math.max(Math.max(T.x + T.r, this.foot) + this.gap + (good ? Math.max(r, CROWN_FOOT) : r), this.after(s.t, true));
    const c = this.words ? this.captionOf(s) : null;
    if (good) {
      // the crown's outline has to be free of the last limbs, their leaves and their words
      const boxes = crownBoxes(crownOf(0, this.v, c ? c.w : 0));
      const words = [r + 12, -46 * this.w, r + 18 + Math.max(140 * this.w, c ? c.w : 0) + 12, 48 * this.w];
      for (let round = 0; round < 12; round++) {
        const dx = Math.max(...['up', 'down'].map((side) => { const d = this.push([...boxes[side], words].map((b) => [b[0] + x, b[1], b[2] + x, b[3]]), side); return d < Infinity ? d : 0; }));
        if (!dx) break;
        x += dx;
      }
      this.crown = crownOf(x, this.v, c ? c.w : 0, T.x + T.r * 1.4 + 4);
    } else this.fray = { end: x + 118 };
    const n = this.node(s, x, axisAt(x));
    this.end = n;
    T.x = x; T.r = r; T.last = n;
    this.placed(x, s.t);
    if (c) {
      const y = axisAt(x), places = good ? [{ x0: x + r + 18, yc: y - 2 }] : [{ x0: x - 20, y1: y - 40 }, { x0: x - 20, y0: y + 46 }, { x0: x + 130, yc: y }];
      const seat = this.seat(c, places, 'up', { least: [0, 0], inside: true }) || { box: [x + r + 18, y - c.h / 2, x + r + 18 + c.w, y + c.h / 2], align: 'left', p: places[0], where: 'up' };
      this.putWords(c, seat);
    }
  }

  // ---- all of it ----------------------------------------------------------------------------------------------------------
  // The knots the steps sit in: where, and which way the wood goes there. In the trunk, and in each limb.
  knots() {
    // (a plate is a long knot; its size is part of its name, so the wood is parted anew when its words are)
    for (const L of this.limbs) if (L.plate) { const [x0, y0, x1, y1] = this.plateBox(L); L.knots = [{ id: `plate:${L.key}:${Math.round(x1 - x0)}x${Math.round(y1 - y0)}`, x: (x0 + x1) / 2, y: (y0 + y1) / 2, tx: 1, ty: 0, ...plateKnot(x1 - x0, y1 - y0) }]; }
    const at = (n, dx, dy) => { const L = Math.hypot(dx, dy) || 1; return { id: n.id, x: n.x, y: n.y, tx: dx / L, ty: dy / L, ...knotOf(n.r / this.z, this.z) }; }, trunk = [];
    for (const L of this.limbs) if (!L.plate) L.knots = [];
    for (const n of this.nodes) {
      const L = n.limb ? this.limbOf.get(n.limb) : null;
      if (!n.limb) { trunk.push(at(n, 2, axisAt(n.x + 1) - axisAt(n.x - 1))); continue; }
      if (!L) continue;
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
    const T = this.trunk, story = this.story;
    this.settle();
    // the strands of a limb come out of the trunk from within it, on its own side
    for (const L of this.limbs) {
      if (L.form === 'loop' || L.form === 'onward') continue;
      L.lane = { key: 'lane:' + L.key, n: L.form === 'low' ? 3 : FORMS[L.form].clumps.length || 2, r: L.r, side: L.side, off: (x) => coreAt(x) * 0.45, gap: 1.5, from: Math.max(0, L.x - 70), to: L.x + 60 };
    }
    // the trunk goes as far as the run has got (0: nothing of it is there before the first step)
    let tip = null;
    if (!this.end) tip = !this.nodes.length ? 0 : Math.max(T.x + T.r + TIP, this.x + 34, Math.max(this.base.up, this.base.down) + 60);
    const right = Math.max(tip || 0, this.fray ? this.fray.end : 0, ...this.nodes.map((n) => n.x + n.r), ...this.captions.map((c) => c.x1), ...[...this.taken.up, ...this.taken.down].map((b) => (b[2] < Infinity ? b[2] : 0)),
      ...(this.crown ? this.crown.limbs.flatMap((L) => L.clumps.map((q) => q.x + q.rx + 14)) : []));
    const acted = story.agents.filter((a) => a.acted && ROOT_ORDER.includes(a.role)).sort((a, b) => ROOT_ORDER.indexOf(a.role) - ROOT_ORDER.indexOf(b.role));
    return { nodes: this.nodes, byId: this.byId, knots: this.knots(), limbs: this.limbs, limbOf: this.limbOf, captions: this.words ? this.captions : [], joints: this.joints,
      crown: this.crown, fray: this.fray, end: this.end, tip, stopped: story.stopped, live: this.live, right: Math.ceil(right + 14), front: Math.max(this.x, tip || 0),
      names: this.limbs.filter((L) => L.nameBox).map((L) => ({ id: 'name:' + L.key, agent: L.id, limb: L.key, text: L.name.text, box: L.nameBox, free: L.nameFree, span: L.nameSpan, plate: L.plate ? (L.plate.x0 + L.plate.x1) / 2 : null })),
      plates: this.limbs.filter((L) => L.plate).map((L) => ({ id: 'plate:' + L.key, agent: L.id, limb: L.key, lines: L.plate.lines, box: this.plateBox(L) })), tipY: axisAt(tip || (this.end ? this.end.x : 0)),
      top: Math.min(-120, ...this.taken.up.map((b) => b[1])), bottom: Math.max(120, ...this.taken.down.map((b) => b[3])),
      acted, roles: this.expected(acted), z: this.z, w: this.w, v: this.v, up: this.up, down: this.down };
  }
}

// ---- the way back of what a check found ---------------------------------------------------------------------------------
// How far to the right of a check's last step the step stands that reads what it found: room for the long S between them.
function backRoom(L) { return BACK * clamp(Math.abs(L.node ? L.node.y : L.end[1]) / 154, 0.7, 1.12); }
function findsSomething(s) { return s.kind === 'intervene' || (s.kind === 'verdict' && (s.verdict === 'sent back' || (s.role === 'checker' && s.color === 'fail'))); }
function backBoxes(q) {
  const out = [];
  for (let u = q.u0 + 24; u < q.u1 - 30; u += 12) { const y = backY(q, u + 6); if (Math.abs(y) > 36) out.push([u - 2, y - 10, u + 14, y + 10]); }
  return out;
}

// ---- where words may stand ------------------------------------------------------------------------------------------------
function trunkPlaces(s, x, z) {
  // (the wood swells round the step: free of it)
  const W = coreAt(x), R = knotOf(sizeOf(s) / 2, z).R, above = axisAt(x) - Math.hypot(W, R) - 11, below = axisAt(x) + Math.hypot(W, R) + 13;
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
  if (form === 'checker' || form === 'onward') return [{ x0: end[0] - 12, y0: low + 4 }, { x0: right + 6, y0: end[1] + 14 }, { x0: right + 6, y0: end[1] - 40 }, { x0: end[0] + 50, y0: low - 6 }];
  // (left of the leaves, or between the trunk and the way on to the findings checker)
  return [{ x1: left - 5, y0: end[1] + 22 }, { x1: left - 5, y0: end[1] + 44 }, { x1: left - 26, y0: end[1] + 4 }, { x0: end[0] + 32, y1: end[1] - 24 }, { x0: right + 6, y0: end[1] + 40 }];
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
// The end of a run that completed: around the end step at x the trunk parts into eight limbs that carry one round crown.
// Each limb: where it leaves the trunk, its line, and the two clumps its strands end in: [how far along the line, x, y, half
// width, half height, depth, z]. The rest of the crown is filled with clumps close together (`dome`), up to its outline and
// round the clearing that the words of the end stand in.
const CROWN_FOOT = 76;      // how far to the left of the end the wood of the crown's first limbs reaches
const CROWN = [
  [-70, [[-70, -8, -6], [-37, -44, -10], [-8, -98, -14], [14, -152, -16], [30, -206, -18], [42, -252, -18]], [[0.98, 50, -262, 48, 42, 34, -14], [0.66, 24, -190, 40, 40, 30, -18]]],
  [-56, [[-56, -10, -2], [-14, -46, 0], [34, -98, 2], [80, -152, 2], [116, -202, 0], [140, -240, -4]], [[0.98, 146, -250, 52, 46, 36, -6], [0.70, 88, -204, 44, 42, 32, 10]]],
  [-42, [[-42, -11, 2], [2, -48, 6], [62, -90, 8], [128, -126, 8], [186, -152, 4], [226, -168, 0]], [[0.98, 232, -166, 50, 50, 36, 2], [0.64, 168, -164, 46, 40, 32, 14]]],
  [-28, [[-28, -12, 4], [14, -46, 8], [74, -68, 10], [142, -78, 8], [204, -72, 4], [250, -52, 0]], [[0.98, 256, -44, 44, 46, 34, 4], [0.68, 196, -96, 42, 32, 28, 14]]],
  [-28, [[-28, -10, 4], [14, 34, 8], [74, 60, 10], [142, 70, 8], [204, 64, 4], [250, 44, 0]], [[0.98, 256, 38, 44, 46, 34, 4], [0.68, 198, 88, 42, 32, 28, 14]]],
  [-42, [[-42, -9, 2], [2, 38, 6], [62, 82, 8], [126, 118, 8], [182, 142, 4], [220, 156, 0]], [[0.98, 226, 160, 50, 48, 36, 2], [0.64, 164, 152, 46, 40, 32, 14]]],
  [-56, [[-56, -8, -2], [-16, 36, 0], [30, 90, 2], [74, 142, 2], [108, 188, 0], [132, 222, -4]], [[0.98, 138, 232, 52, 44, 36, -6], [0.70, 82, 190, 44, 40, 32, 10]]],
  [-70, [[-70, -7, -6], [-40, 36, -10], [-14, 90, -14], [6, 142, -16], [22, 192, -18], [34, 234, -18]], [[0.98, 44, 242, 46, 40, 34, -14], [0.66, 14, 178, 40, 38, 30, -18]]],
];
// (the outline round the clumps' middles; the rows they lie in, and how far apart they lie in a row)
const DOME = { x: 98, y: -7, rx: 172, ry: 272, left: 14, foot: 96, rows: [-268, -227, -183, -138, -92, -46, 0, 46, 92, 137, 180, 216, 244], step: 52 };
const END_WORDS = 160;      // px the words of the end are wide, as a rule

// `words`: how wide the words of the end are. Longer ones push the leaves right of them out, without any the leaves close in.
// `free`: from where on the trunk is free of steps: there the crown's part of it begins.
export function crownOf(x, v, words = END_WORDS, free = 0) {
  const mid = axisAt(x), rng = new Rng('dome'), wide = Math.max(0, words - END_WORDS), out = (a, b) => x + a + wide * clamp((a - 140) / 110, 0, 1) * clamp(1.6 - Math.abs(b) / 110, 0, 1);
  const limbs = CROWN.map(([leave, line, clumps], i) => ({ leave: x + leave,
    line: wiggle(curve(line.map(([a, b, z]) => [out(a, b), a < 0 && Math.abs(b) < 14 ? axisAt(x + a) + b * 0.4 : mid + b * v, z])), new Rng('crown' + i), 3, 88, 0.25),
    clumps: clumps.map(([depart, a, b, rx, ry, rz, z]) => ({ depart, x: out(a, b), y: mid + b * v, z, rx, ry: ry * Math.max(0.72, v), rz })) }));
  const taken = limbs.flatMap((L) => L.clumps), ways = limbs.map((L) => L.line.slice(Math.floor(L.line.length * 0.4)));
  DOME.rows.forEach((at, row) => { for (let col = -1; col <= 6; col++) {
    const a = (col + (row & 1 ? 0.5 : 0)) * DOME.step + rng.range(-8, 8), b = at + rng.range(-4, 4), rx = rng.range(41, 49), ry = rng.range(36, 42), z = rng.range(-20, 20);
    if (a < DOME.left || Math.abs((a - DOME.x) / DOME.rx) ** 2.5 + Math.abs((b - DOME.y) / DOME.ry) ** 2.5 > 1.03 || (a < 40 && Math.abs(b) < DOME.foot + (40 - a) * 0.4)) continue;
    const q = { depart: null, x: out(a, b), y: mid + b * v, z, rx, ry: ry * Math.max(0.72, v), rz: 32 };
    if (q.x - x - rx < 46 + words && Math.abs(q.y - mid) - q.ry < 46) continue;               // (the clearing)
    if (taken.some((t) => Math.hypot(t.x - q.x, (t.y - q.y) / v) < DOME.step * 0.62)) continue;
    let near = 0, d = Infinity;
    ways.forEach((way, i) => { for (const p of way) { const e = Math.hypot(p[0] - q.x, p[1] - q.y); if (e < d) { d = e; near = i; } } });
    taken.push(q);
    limbs[near].clumps.push(q);
  } });
  return { key: 'crown', x, x0: clamp(free, x - 130, x - 98), leafColor: COLOR.crown, spacing: 9.4, leaf: { along: 3, size: [5.6, 10.2], bright: 1.32 }, limbs };
}

// The places the crown takes on each side of the trunk: its outline, band by band.
function crownBoxes(crown) {
  const mid = axisAt(crown.x), out = { up: [], down: [] }, band = 24;
  for (const side of [-1, 1]) for (let y = 0; ; y += band) {
    let x0 = Infinity, x1 = -Infinity;
    const lo = side < 0 ? -y - band : y, hi = lo + band, add = (a, b) => { x0 = Math.min(x0, a); x1 = Math.max(x1, b); };
    for (const L of crown.limbs) {
      L.line.forEach((p, i) => { if (i > 8 && p[1] - mid > lo - 9 && p[1] - mid < hi + 9) add(p[0] - 9, p[0] + 9); });
      for (const q of L.clumps) { const d = clamp(Math.max(lo - (q.y - mid), q.y - mid - hi, 0) / (q.ry * 1.08 + 2), 0, 1); if (d < 1) { const w = (q.rx * 1.08 + 2) * Math.sqrt(1 - d * d); add(q.x - w, q.x + w); } }
    }
    if (x1 < x0) { if (y > 100) break; continue; }
    out[side < 0 ? 'up' : 'down'].push([x0, mid + lo, x1, mid + hi]);
  }
  return out;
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

export function clockText(sec) {
  const s = Math.max(0, Math.round(sec)), h = Math.floor(s / 3600), two = (v) => String(v).padStart(2, '0');
  return (h ? h + ':' : '') + two(Math.floor((s % 3600) / 60)) + ':' + two(s % 60);
}

// ---- the limbs as wood -------------------------------------------------------------------------------------------------------
// What treewood.js needs to grow a limb.
export function woodSpec(L) {
  const color = COLOR[L.role] != null ? COLOR[L.role] : 0, sEnd = L.iEnd * STEP;
  if (L.form === 'loop') return { key: L.key, color, loop: true, line: L.line, r: L.r, n: 6, end: L.q.u1 != null ? 'back' : L.bare ? 'bare' : 'open' };
  // the strands from the limb's left side to its right, as their clumps lie; while the check runs, and on a bare twig, the
  // first ones close round the knot of its end step
  const n = L.form === 'twig' ? 3 : FORMS[L.form].clumps.length, end = L.form === 'twig' ? 7 : L.state === 'stub' ? 18 : 34, close = L.form === 'twig' || L.state === 'open' || L.state === 'stub';
  const list = Array.from({ length: n }, (_, i) => ({ clump: L.clumps[i] || null, leave: i < 3 && close ? end : FORMS[L.form].clumps[i][6] }));
  const a = L.line[Math.max(0, L.iEnd - 4)], b = L.line[L.iEnd], tx = b[0] - a[0], ty = b[1] - a[1], T = Math.max(Math.hypot(tx, ty), 1e-6);
  list.forEach((s, i) => { s.off = s.clump ? (-ty / T) * (s.clump.x - b[0]) + (tx / T) * (s.clump.y - b[1]) : i; });
  const rank = list.slice().sort((p, q) => p.off - q.off);
  const strands = list.map((s) => ({ order: rank.indexOf(s) - (list.length - 1) / 2, depart: clamp(sEnd + s.leave, 24, (L.line.length - 1) * STEP), clump: s.clump })), small = L.form === 'low' || L.form === 'under';
  return { key: L.key, color, r: L.r, line: L.line, sEnd, end: L.end, state: L.state === 'stub' ? 'open' : L.state, strands, lane: L.lane || null, taper: FORMS[L.form].taper, least: 0.36, spacing: small ? 9.6 : 11.6, from: L.before ? null : trunkPart(L.x, L.side), pull: [0.2, 0],
    leaf: small ? { along: 2, size: [4.4, 7.4] } : { along: 2 }, back: L.back ? { line: lineOver((u) => backY(L.back, u), L.back.u0, L.back.u1 + IN), color: COLOR[L.back.color] } : null };
}
// Where a limb's strands come from inside the trunk.
function trunkPart(x, side) { const out = []; for (let q = x - 60; q < x - 6; q += STEP) out.push([q, axisAt(q) + side * coreAt(q) * 0.5, -6]); return out; }
