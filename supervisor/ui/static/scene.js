// What the run graph draws, from the map model: lanes in their order, one node per drawn step,
// edges, Smart Execution strands, wake checks, stage bands and what comes next. No geometry here
// (that is layout.js) and no DOM (graph.js).
//
// Where a step stands in time:
// - a check (completion review, adversary, findings checker, runtime) has a wake node where it
//   starts and its verdict where it ends; edges into it meet the wake, edges out leave the verdict;
// - a triage check is a tick where it decided; Bello's wake checks are ticks on the runtime lane;
// - a command of a batch runs on a strand rising from the batch node; its result is a dot at the
//   strand's end, or, for a test run, a key step on the lane after the strand comes back;
// - a single command that runs 1 s or longer (or whose log was distilled) is a strand of its own,
//   with its result after it;
// - everything else stands where it happened.

import { COLORS, PILL, kTok } from './fmt.js';

export const C = {
  coder: '#5EC8FF', sub: '#A99BFF', runtime: '#FFB547', triage: '#9AA3B2', completion: '#63DB98',
  adversary: '#FF7A8C', checker: '#F7A6B5', ok: '#7BE3AA', fail: '#FF8E9C', warn: '#FFD08A',
  distill: '#73D9CB', nnfc: '#5EC8FF', muted: '#8C95A2', bello: '#63DB98',
};

// Edge styles by the builder's graph kind (``g``).
export const EDGE = {
  spawn: { c: C.sub, w: 1.7 }, result: { c: C.sub, w: 1.7 }, ready: { c: C.completion, w: 1.7 },
  accept: { c: C.completion, w: 1.7 }, ret: { c: C.fail, w: 1.9 }, report: { c: C.adversary, w: 1.7 },
  deliver: { c: C.checker, w: 1.7 }, escalate: { c: C.runtime, w: 1.8 }, intervene: { c: C.runtime, w: 1.9, dash: '6 5' },
  finish: { c: C.completion, w: 1.7 }, skipped: { c: '#7D8693', w: 1.5, dash: '3 5' }, deny: { c: C.fail, w: 1.6, dash: '4 4' },
  fail: { c: C.fail, w: 1.8 }, trigger: { c: C.runtime, w: 1.3, dash: '2 4' }, signal: { c: '#8C95A2', w: 1.4 },
};

export const CORE = ['runtime', 'triage', 'completion', 'adversary', 'checker'];
const CORE_NAMES = { runtime: 'Runtime supervisor', triage: 'Cheap triage', completion: 'Completion review',
  adversary: 'Adversary', checker: 'Findings checker', coder: 'Coder', revision: 'Revision coder' };
const CORE_TAGS = { runtime: 'RUNTIME', triage: 'TRIAGE', completion: 'REVIEW', adversary: 'ADVERSARY', checker: 'CHECKER',
  coder: 'CODER', revision: 'REVISION' };
const CHECK_KINDS = new Set(['review', 'attack', 'check', 'alert']);
const TOOL_KINDS = new Set(['exec', 'read', 'search', 'list', 'web', 'write', 'tool']);
const LONG = 1.0;
const isThin = (row) => row.h === 'ph' || row.h === 'gap';

export function laneColor(role) {
  if (role === 'subagent') return C.sub;
  return C[role] || (role === 'revision' ? C.coder : COLORS[role] || C.muted);
}

// "claude-code/claude-haiku-5-5" -> "Haiku 5.5"; other models keep their own name.
export function modelText(model, effort) {
  let name = String(model || '');
  if (name.includes('/')) name = name.slice(name.lastIndexOf('/') + 1);
  const claude = /^claude-(haiku|sonnet|opus|fable)-(\d+)-(\d+)/.exec(name);
  if (claude) name = claude[1][0].toUpperCase() + claude[1].slice(1) + ' ' + claude[2] + '.' + claude[3];
  return [name, effort].filter(Boolean).join(' · ');
}

// The end of the run is green only when the run completed.
export function endedWell(model) { return !model.run.status || model.run.status === 'complete'; }

export function agentColor(model, agentId) {
  if (agentId === 'task') return COLORS.task;
  if (agentId === 'bello') {
    // Bello's own color is the color of the run's end (gray when it stopped or you stopped it, amber when escalated).
    const end = model.endRow();
    if (end && end.c) return PILL[end.c] || COLORS[end.c] || COLORS.bello;
    return endedWell(model) ? COLORS.bello : PILL.fail;
  }
  const agent = model.agents.get(agentId);
  return agent ? laneColor(agent.role) : COLORS.system;
}

export function agentName(model, id) {
  if (id === 'task') return 'Task';
  if (id === 'bello' || id === 'system') return 'Bello';
  const agent = model.agents.get(id);
  return agent ? model.agentLabel(agent) : String(id || '');
}

// --- lanes ---------------------------------------------------------------------------------
function laneFor(model, agent, depth) {
  const role = agent.role;
  const sub = role === 'subagent';
  return {
    id: agent.id, agent, role, sub, depth,
    name: sub ? model.agentLabel(agent) : (CORE_NAMES[role] || agent.name),
    tag: sub ? (agent.tag || agent.short || 'SUB') : (CORE_TAGS[role] || agent.tag),
    model: modelText(agent.model, agent.effort),
    color: laneColor(role), off: false, top: 30, bottom: 34,
  };
}

export function buildLanes(model, { collapseClosed = false } = {}) {
  const agents = [...model.agents.values()].filter((a) => !a.hidden).sort((a, b) => (a.order || 0) - (b.order || 0));
  const roles = model.run.roles || {};
  const children = new Map();
  for (const agent of agents) {
    if (agent.role !== 'subagent') continue;
    const parent = agent.parent && model.agents.has(agent.parent) ? agent.parent : 'coder';
    if (!children.has(parent)) children.set(parent, []);
    children.get(parent).push(agent);
  }
  const lanes = [];
  const seen = new Set();
  const push = (agent, depth) => {
    if (seen.has(agent.id)) return;
    seen.add(agent.id);
    const lane = laneFor(model, agent, depth);
    if (collapseClosed && lane.sub && (agent.closed || agent.state === 'closed')) lane.collapsed = true;
    lanes.push(lane);
    for (const child of children.get(agent.id) || []) push(child, depth + 1);
  };
  for (const role of CORE) {
    const agent = model.agents.get(role);
    if (agent && !agent.hidden) push(agent, 0);
    else if (roles[role] === false) {
      lanes.push({ id: 'off:' + role, agent: null, role, sub: false, depth: 0, name: CORE_NAMES[role], tag: CORE_TAGS[role],
        model: '', color: laneColor(role), off: true, top: 18, bottom: 18 });
    }
  }
  for (const id of ['coder', 'revision']) {
    const agent = model.agents.get(id);
    if (agent && !agent.hidden && (id === 'coder' || (agent.threads !== 0 && agent.nodes))) push(agent, 0);
  }
  for (const agent of agents) push(agent, 0);  // anything left (older runs: unknown roles)
  return lanes;
}

// The lane a row stands on: Bello's own rows on the coder's (or the one the builder names).
export function laneOfRow(model, row, laneIds) {
  if (row.ga && laneIds.has(row.ga)) return row.ga;
  if (row.a && laneIds.has(row.a)) return row.a;
  if (row.a === 'system' && row.l === 0 && laneIds.has('runtime')) return 'runtime';
  if (row.a === 'triage' && laneIds.has('triage')) return 'triage';
  return laneIds.has('coder') ? 'coder' : null;
}

// --- the scene -------------------------------------------------------------------------------
export function buildScene(model, { now, show, collapseClosed = false }) {
  const run = model.run;
  const start = run.started != null ? run.started : (model.rows.length ? model.rows[0].t0 : now);
  // A run that stopped without an outcome (its controller gone, or its recording over) ends at "now",
  // which is then its last record.
  const stopped = run.ended == null && (run.alive === false || !!(run.replay && run.replay.finished));
  const end = run.ended != null ? run.ended : (stopped ? now : null);
  const lanes = buildLanes(model, { collapseClosed });
  const laneIds = new Set(lanes.map((lane) => lane.id));
  const laneById = new Map(lanes.map((lane) => [lane.id, lane]));
  const nodes = [];
  const nodeOf = new Map();      // row id -> the scene node that stands for it
  const wakeOf = new Map();      // check row id -> its wake node
  const strands = [];
  const dividers = [];
  const byId = new Map();
  const rows = model.rows;
  const add = (n) => { nodes.push(n); byId.set(n.id, n); return n; };
  const ended = end != null;
  const tNow = end != null ? end : now;

  for (const row of rows) {
    if (isThin(row) || row.t0 == null) continue;
    if (row.h === 'div') {
      dividers.push({ id: row.id, t: row.t0, title: model.title(row), row });
      continue;
    }
    const lane = laneOfRow(model, row, laneIds);
    if (!lane) continue;
    const laneInfo = laneById.get(lane);
    const key = !!row.key;
    const base = { row, lane, key, label: key ? labelOf(model, row) : '', st: row.st, k: row.k };
    if (row.k === 'triage') {
      const esc = (row.p || []).some((p) => p[0] === 'escalate');
      const n = add(Object.assign(base, { id: row.id, t: row.t1 != null ? row.t1 : row.t0, tick: esc ? 'esc' : 'triage',
        r: esc ? 11 : 8, key: esc && key, label: esc && key ? labelOf(model, row) : '', shape: 'tick' }));
      nodeOf.set(row.id, n.id);
      continue;
    }
    if (CHECK_KINDS.has(row.k) && laneInfo && !laneInfo.off) {
      const selfTest = row.k === 'alert' && row.muted && !key;
      // A verdict that ran no check (Bello's accept gate): only its diamond.
      const instant = row.t1 == null && !!row.st && row.st !== 'run';
      if (!selfTest && !instant) {
        const wake = add({ id: 'w:' + row.id, row, lane, t: row.t0, key: false, r: 6, shape: 'wake', wakeOf: row.id, label: '', k: 'wake' });
        wakeOf.set(row.id, wake.id);
        nodeOf.set(row.id, wake.id);
      }
      if (row.t1 != null || selfTest || instant) {
        const shape = row.k === 'alert' ? 'circle' : (row.k === 'check' || instant ? 'diamond-sm' : 'diamond');
        const n = add(Object.assign(base, { id: row.id, t: row.t1 != null ? row.t1 : row.t0, r: selfTest ? 5 : (shape === 'circle' ? 13 : 14),
          shape: selfTest ? 'dot' : shape, muted: selfTest, key: key && !selfTest, after: selfTest || instant ? null : 'w:' + row.id,
          afterGap: 30 }));
        nodeOf.set(row.id, n.id);
      }
      continue;
    }
    const tool = TOOL_KINDS.has(row.k);
    if (tool && row.bt && model.byId.has(row.bt)) {
      // A command of a Smart Execution batch: its strand rises from the batch node.
      const batch = model.byId.get(row.bt);
      const level = Math.max(0, (batch.bm || []).indexOf(row.id));
      const queued = row.q ? row.q / 1000 : 0;
      const strand = { id: 's:' + row.id, row, lane, level, s: batch.t0, q: queued ? row.t0 - queued : null, t0: row.t0, t1: row.t1,
        batch: row.bt, to: null, taper: row.ds ? row.ds.slice(0, 2) : null, label: shortCommand(row), st: row.st, ...resultTime(row) };
      strands.push(strand);
      if (row.t1 != null) {
        if (key) {
          // The coder reads the result after the strand came back: an anchor of its own, right of the strand's end.
          const n = add(Object.assign(base, { id: row.id, t: strand.back, r: 13, shape: 'circle', result: true, afterT: row.t1,
            afterGap: row.ds ? 56 : 30 }));
          strand.to = n.id;
          nodeOf.set(row.id, n.id);
        } else {
          const n = add(Object.assign(base, { id: row.id, t: row.t1, r: 5, shape: 'free', free: true, level, label: '' }));
          nodeOf.set(row.id, n.id);
        }
      }
      continue;
    }
    // A command that runs (or ran) 1 s or longer, waited for a slot, or whose log was distilled: a strand of its own.
    const running = row.k === 'exec' && row.t1 == null && row.st === 'run';
    const long = tool && row.t0 != null && (running || (row.t1 != null && row.t1 - row.t0 >= LONG) || row.ds || row.q);
    if (long && (row.k === 'exec' || row.ds)) {
      const strand = { id: 's:' + row.id, row, lane, level: null, s: row.q ? row.t0 - row.q / 1000 : row.t0,
        q: row.q ? row.t0 - row.q / 1000 : null, t0: row.t0, t1: row.t1, batch: null,
        to: null, taper: row.ds ? row.ds.slice(0, 2) : null, label: shortCommand(row), st: row.st, ...resultTime(row) };
      strands.push(strand);
      if (row.t1 != null) {
        const n = add(Object.assign(base, { id: row.id, t: strand.back, r: key ? 13 : 5, shape: key ? 'circle' : 'dot', result: true, afterT: row.t1,
          afterGap: row.ds ? 56 : 30 }));
        strand.to = n.id;
        nodeOf.set(row.id, n.id);
      }
      continue;
    }
    let shape = key ? 'circle' : 'dot';
    let r = key ? 13 : 5;
    if (row.k === 'task') { shape = 'task'; r = 15; }
    else if (row.k === 'end') { shape = 'end'; r = 21; }
    else if (row.k === 'finish' && row.sk) { shape = 'skip'; r = 14; }
    else if (row.k === 'deny') { shape = 'diamond-sm'; r = 11; }
    else if (row.k === 'spawned' || row.k === 'recv' || row.k === 'think' || row.k === 'send') { if (!key) { shape = 'dot'; r = 5; } }
    const n = add(Object.assign(base, { id: row.id, t: row.t0, r, shape, gap: row.k === 'end' ? 24 : 17,
      // The skipped review's words above its lane; a batch's below, clear of its strands.
      side: row.k === 'finish' && row.sk ? 'above' : (row.k === 'batch' ? 'below' : null) }));
    nodeOf.set(row.id, n.id);
    // A batch's commands that wait for a Smart Execution slot and have not started (Bello's queue
    // record): a strand each, dotted from the batch until now, above the batch's other strands.
    if (row.k === 'batch' && Array.isArray(row.bq)) {
      const members = (row.bm || []).length;
      row.bq.forEach(([item, queued], j) => {
        strands.push({ id: 'q:' + item, row, lane, level: members + j, s: row.t0, q: Math.max(queued, row.t0), t0: null, t1: null,
          batch: row.id, to: null, taper: null, label: '', st: 'run', back: null, took: 0, waiting: true });
      });
    }
  }

  // Bello's wake checks: ticks on the runtime lane.
  if (laneIds.has('runtime')) {
    for (const tick of model.ticks || []) {
      if (tick.t0 == null) continue;
      const n = add({ id: tick.id, row: tick, lane: 'runtime', t: tick.t0, key: false, r: 5, tick: 'wcheck', shape: 'tick',
        label: '', k: 'wcheck' });
      nodeOf.set(tick.id, n.id);
    }
  }

  // Two steps of one lane at the same moment, or two key steps anywhere at the same moment, get anchors
  // a millisecond apart (in the order Bello recorded them): the spacing rules can then set them apart.
  separate(nodes, (id) => model.rowIndex.get(id));

  // Edges: from the verdict of a check, into its wake; only between drawn nodes.
  const edges = [];
  for (const edge of model.edges) {
    const kind = edge.g || ({ spawn: 'spawn', result: 'result', join: 'report', trigger: 'trigger' }[edge.k] || 'signal');
    if (kind === 'trigger') {
      const source = model.byId.get(edge.f);
      if (!source || source.k !== 'user') continue;  // a coder action triggering a check is drawn by the tick itself
    }
    const from = byId.has(edge.f) ? edge.f : null;
    const to = wakeOf.get(edge.to) || (byId.has(edge.to) ? edge.to : nodeOf.get(edge.to));
    if (!from || !to || from === to) continue;
    edges.push({ id: edge.id, from, to, kind });
  }
  // An edge's target stands right of its source.
  const time = (id) => (byId.get(id) || {}).t;
  for (const e of edges) {
    const target = byId.get(e.to);
    if (!target || target.free) continue;
    const prev = target.after && byId.has(target.after) ? time(target.after) : -Infinity;
    if ((time(e.from) || 0) >= prev && byId.get(e.from).lane !== target.lane) target.after = e.from;
  }

  // Which steps carry words on the graph.
  assignTiers(nodes, edges, lanes, run.visits || []);
  for (const n of nodes) {
    if (n.tier && !n.label && n.row) n.label = labelOf(model, n.row);
    // A compression of the coder or a subagent says only what it did.
    if (n.tier === 'i' && n.k === 'nnfc') n.words = compressionWords(n.row);
    // Minor steps take no time of their own on the axis: a supervision agent's compactions, the checks' ticks.
    if (!n.tier && ((n.k === 'nnfc' && SUPERVISION.has(n.lane)) || (n.tick && n.tick !== 'esc'))) n.minor = true;
    // A strand ends in a result dot (GRAPH-DESIGN.md); a result with words keeps its circle and icon.
    if (n.result && !n.tier) {
      n.shape = 'dot';
      n.r = 6;
      if (!(n.row || {}).ds) n.afterGap = 16;  // the strand's way back to a dot is short (a taper keeps its room)
    }
  }
  for (const k of strands) if (k.to && byId.has(k.to)) k.toR = byId.get(k.to).r;

  // Lane room: strands above a lane need levels; ticks-only lanes are low.
  const levels = new Map();
  for (const k of strands) {
    const batch = k.batch ? model.byId.get(k.batch) : null;
    const count = batch ? (batch.bm || []).length + (batch.bq || []).length : 1;
    levels.set(k.lane, Math.max(levels.get(k.lane) || 0, count));
  }
  for (const lane of lanes) {
    if (lane.off) continue;
    if (lane.collapsed) { lane.top = 12; lane.bottom = 12; continue; }
    const strandRoom = levels.has(lane.id) ? 24 + levels.get(lane.id) * 13 + 16 : 0;
    lane.top = Math.max(lane.top, strandRoom);
    if (model.ctx.has(lane.id)) { lane.gauge = true; lane.bottom = Math.max(lane.bottom, 44); lane.top = Math.max(lane.top, 34); }
    if (lane.role === 'triage') { lane.top = lane.gauge ? 30 : 26; lane.bottom = lane.gauge ? 44 : 30; }
    if (lane.role === 'runtime') lane.side = 'below';
  }

  // Stage bands and what comes next.
  const visits = (run.visits || []).map(([stage, a, b, result]) => ({ stage, a, b, result }));
  const ghosts = [];
  if (!ended && show.ghosts) {
    const started = (role) => rows.some((row) => row.a === role && !isThin(row));
    const roleOn = (role) => laneIds.has(role) && !(laneById.get(role) || {}).off;
    if (roleOn('completion') && !started('completion')) ghosts.push({ lane: 'completion', label: 'Review starts when the coder says ready' });
    if (roleOn('adversary') && !started('adversary')) ghosts.push({ lane: 'adversary', label: 'Adversary runs after the review accepts' });
    if (roleOn('checker') && !started('checker')) ghosts.push({ lane: 'checker', label: 'Checker reads the adversary\'s report' });
    if (laneIds.has('coder') && run.started != null) ghosts.push({ lane: 'coder', label: 'Finish', end: true });
  }

  // Anchors beyond the steps: the start, the stages, restarts, the end (a track's turns fall between anchors).
  const times = [start];
  for (const v of visits) { times.push(v.a); if (v.b != null) times.push(v.b); }
  for (const d of dividers) times.push(d.t);
  if (end != null) times.push(end);
  return { start, end, now: tNow, ended: !!ended, lanes, laneById, nodes, byId, nodeOf, wakeOf, edges, strands, dividers,
    visits, ghosts, times, segs: model.segs, ctx: model.ctx };
}

export function separate(nodes, order) {
  const ms = (t) => Math.round(t * 1000);
  const sorted = nodes.slice().sort((a, b) => (ms(a.t) - ms(b.t)) || ((order(a.row && a.row.id) ?? 0) - (order(b.row && b.row.id) ?? 0)));
  const laneAt = new Set();   // "lane|ms" taken
  const keyAt = new Set();    // "ms" taken by a key step
  for (const n of sorted) {
    if (n.free) continue;
    let at = ms(n.t);
    while (laneAt.has(n.lane + '|' + at) || (n.key && keyAt.has(at))) at += 1;
    if (at !== ms(n.t)) n.t = at / 1000;
    laneAt.add(n.lane + '|' + at);
    if (n.key) keyAt.add(at);
  }
}

// --- words on the graph ---------------------------------------------------------------------
// Only important steps carry words (M, 2026-11-17); every other step keeps its icon or dot, its
// tooltip, its panel and its terminal line. Two tiers:
//   'm' milestones, at every zoom: the task; the coder starting subagents (or the revision coder);
//       each subagent's outcome (its last test or check on its lane, else where its result reaches
//       the coder); the coder's ready signals; every verdict of the
//       review, the adversary and the checker; the runtime stepping in (and policy denials); a triage
//       escalation; Bello finishing without a review; errors; the end of the run.
//   'i' important, at 80 % and above: a command result of the coder that changes the picture (a
//       command's first failure, its first pass after failures) and the last one before a ready
//       signal; a Smart Execution batch of the coder; a compression of the coder or a subagent; the
//       coder receiving what a supervision agent sent it (problems, findings, the runtime's message);
//       a user's message.
// Not too few: a lane that did something, and every stage, keeps at least one word.
const SUPERVISION = new Set(['runtime', 'triage', 'completion', 'adversary', 'checker']);
const STEPPING_IN = new Set(['sent to the coder', 'restart', 'paused the run']);
const MILESTONE_KINDS = new Set(['task', 'spawn', 'revision', 'ready', 'review', 'attack', 'check', 'finish', 'deny', 'end']);
export const failedRow = (row) => row.st === 'fail' || (row.p || []).some((p) => p[1] === 'fail');

export function assignTiers(nodes, edges, lanes, visits) {
  const laneById = new Map(lanes.map((lane) => [lane.id, lane]));
  const coderLane = (id) => id === 'coder' || id === 'revision';
  const step = (n) => n.key && !n.free && !n.tick && n.shape !== 'wake';
  const byLane = new Map();
  for (const n of nodes) {
    n.tier = null;
    if (!byLane.has(n.lane)) byLane.set(n.lane, []);
    byLane.get(n.lane).push(n);
  }
  for (const list of byLane.values()) list.sort((a, b) => a.t - b.t);
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const fromSupervision = new Set();
  for (const e of edges) {
    const from = byId.get(e.from);
    if (from && SUPERVISION.has(from.lane)) fromSupervision.add(e.to);
  }
  for (const n of nodes) {
    const row = n.row || {};
    if (n.tick === 'esc' && n.key) { n.tier = 'm'; continue; }  // triage wakes the runtime
    if (!step(n)) continue;
    if (MILESTONE_KINDS.has(row.k)) n.tier = 'm';
    else if (row.k === 'alert') { if ((row.p || []).some((p) => STEPPING_IN.has(p[0]))) n.tier = 'm'; }
    else if ((row.k === 'error' || row.k === 'report') && row.st === 'fail') n.tier = 'm';
    else if (row.k === 'batch') { if (coderLane(n.lane)) n.tier = 'i'; }
    else if (row.k === 'nnfc') { if ((coderLane(n.lane) || (laneById.get(n.lane) || {}).sub) && !row.muted) n.tier = 'i'; }
    else if (row.k === 'recv') { if (coderLane(n.lane) && fromSupervision.has(n.id)) n.tier = 'i'; }
    else if (row.k === 'user') n.tier = 'i';
  }
  // A command whose result the graph shows: a test or check (a key step), or one long enough for a strand.
  const command = (n) => (n.row || {}).k === 'exec' && !n.free && !n.tick && (n.key || n.result);
  // Each subagent's outcome: its last test or check on its lane; a subagent without one has it where its
  // result reaches the coder.
  for (const lane of lanes) {
    if (!lane.sub) continue;
    const done = (byLane.get(lane.id) || []).filter((n) => command(n) && n.key);
    if (done.length) { done[done.length - 1].tier = 'm'; continue; }
    const delivered = edges.map((e) => [byId.get(e.from), byId.get(e.to)])
      .filter(([from, to]) => from && to && from.lane === lane.id && (to.row || {}).k === 'recv' && step(to))
      .map(([, to]) => to).sort((a, b) => a.t - b.t);
    if (delivered.length) delivered[delivered.length - 1].tier = 'm';
  }
  // The coder's commands (the revision coder goes on with the same history): a command's first failure, its
  // first pass after failures, the last one before a ready signal. A run that did not end (stopped, denied)
  // changes nothing.
  const last = new Map();
  let previous = null;
  const coderSteps = [...(byLane.get('coder') || []), ...(byLane.get('revision') || [])].sort((a, b) => a.t - b.t);
  for (const n of coderSteps) {
    const row = n.row || {};
    if (row.k === 'ready' && step(n)) {
      if (previous && !previous.tier) previous.tier = 'i';
      previous = null;
      continue;
    }
    if (!command(n)) continue;
    previous = n;
    const outcome = failedRow(row) ? 'fail' : (row.st === 'ok' ? 'pass' : null);
    if (!outcome) continue;
    const name = shortCommand(row);
    const before = last.get(name);
    if ((outcome === 'fail' && before !== 'fail') || (outcome === 'pass' && before === 'fail')) n.tier = n.tier || 'i';
    last.set(name, outcome);
  }
  // Not too few: a lane that did something keeps a word, and so does every stage. A subagent that only
  // started has done nothing yet; a supervision agent's compactions stay without words.
  const candidate = (n) => step(n) && (n.row || {}).k !== 'spawned' && !(n.k === 'nnfc' && SUPERVISION.has(n.lane));
  const latest = (list) => list.reduce((best, n) => (!best || n.t >= best.t ? n : best), null);
  for (const list of byLane.values()) {
    const steps = list.filter(candidate);
    if (steps.length && !steps.some((n) => n.tier)) latest(steps).tier = 'i';
  }
  for (const visit of visits) {
    const [a, b] = [visit[1], visit[2]];
    const inside = nodes.filter((n) => candidate(n) && n.t >= a - 1e-6 && (b == null || n.t <= b + 1e-6));
    if (inside.length && !inside.some((n) => n.tier)) latest(inside).tier = 'i';
  }
}

// The words of a compression on the graph: what it did (the panel and the tooltip have the rest).
export function compressionWords(row) {
  if (row.st === 'run' && row.t1 == null) return row.nb != null ? 'compressing ' + kTok(row.nb) : 'compressing';
  if (row.nb != null && row.na != null) return kTok(row.nb) + ' → ' + kTok(row.na);
  return 'compressed';
}

// When the agent got a command's result: right after it ended, or when the log distiller was done
// with its output (``back``); ``took``: how long the distiller took.
function resultTime(row) {
  if (row.t1 == null) return { back: null, took: 0 };
  const done = row.ds && row.ds[2] != null ? row.ds[2] : null;
  const back = Math.max(row.t1 + 0.001, done != null ? done : 0);
  return { back, took: done != null ? Math.max(0, done - row.t1) : 0 };
}

// The words on a key step: the describer's title, else Bello's; a compression says what it did.
export function labelOf(model, row) {
  const narr = model.narrOf(row);
  if (narr && narr.t) {
    // A compression says what it did, also in the describer's words.
    if (row.k === 'nnfc' && row.nb != null && row.na != null && !/→/.test(narr.t)) return narr.t + ', ' + kTok(row.nb) + ' → ' + kTok(row.na);
    return narr.t;
  }
  if (row.k === 'nnfc' && !row.muted) {
    if (row.st === 'run') return 'Compressing the context' + (row.nb ? ', ' + kTok(row.nb) : '');
    if (row.nb != null && row.na != null) {
      const own = /^(Claude Code|Codex) compacts/.exec(row.t || '');
      return (own ? own[1] + ' compacted, ' : 'Context compressed, ') + kTok(row.nb) + ' → ' + kTok(row.na);
    }
  }
  return model.title(row);
}

// A command as a strand's tiny label: the program and its first argument.
export function shortCommand(row) {
  const title = String(row.t || '');
  const text = title.replace(/^(Rerun|Run) /, '');
  return text.length > 34 ? text.slice(0, 33) + '…' : text;
}

// What an agent is doing at a time, from its track: the lane head's line.
export function segmentAt(segs, t) {
  if (!segs) return null;
  let lo = 0, hi = segs.length - 1, found = null;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (segs[mid][0] <= t) { found = segs[mid]; lo = mid + 1; } else hi = mid - 1;
  }
  if (found && found[1] != null && found[1] < t) return null;
  return found;
}

// How each node is tied to others: hovering one keeps these bright.
export function relations(scene) {
  const rel = new Map();
  const link = (a, b) => {
    if (!rel.has(a)) rel.set(a, new Set([a]));
    if (!rel.has(b)) rel.set(b, new Set([b]));
    rel.get(a).add(b);
    rel.get(b).add(a);
  };
  for (const e of scene.edges) link(e.from, e.to);
  for (const k of scene.strands) {
    const node = scene.byId.get(k.row.id);
    if (k.batch && scene.byId.has(k.batch)) {
      link(k.batch, k.id);
      if (node) link(k.batch, node.id);
    }
    if (node) link(k.id, node.id);
  }
  for (const n of scene.nodes) if (n.wakeOf && scene.byId.has(n.wakeOf)) link(n.id, n.wakeOf);
  return rel;
}
