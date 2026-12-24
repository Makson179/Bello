// The steps of the tree view, from the story's (story.js). The story shows a group of an agent's small actions as one mark
// with a count; on the tree the group is shown by what the agent did: stretches of one kind (it read, it wrote, it ran
// commands, its tests passed), each a small step. A helper and a check have a branch of their own, so all they did stands
// on it, also what the story leaves to the terminal because it is little. No DOM.
//
// A stretch keeps its place while the run goes on: the actions are taken in the order they came, a new stretch begins
// where the kind changes, and once a group has as many as it may have, what comes stays in its last one. So a group never
// makes the tree much longer; and on a tree that has got very long already, later groups stay whole.

const ACT = { read: 'read', search: 'read', list: 'read', web: 'read', write: 'write', plan: 'write', exec: 'run', tool: 'run' };
const WORD = { read: ['Read', 'reads'], write: ['Wrote', 'edits'], run: ['Ran', 'commands'], talk: ['Said', 'messages'], pass: ['Ran', 'test runs'], fail: ['Ran', 'test runs'] };
const MOST = 6, MOST_CHECK = 4;    // stretches of one group, on the trunk or a helper's branch and on a check's limb
const LONG = 120;                  // steps of a tree of about four screens: from then on a group stays whole
const QUIET = new Set(['phase', 'gap', 'nnfc', 'send', 'cleanup', 'transport', 'wcheck', 'spawned', 'recv']);   // rows that are no action

// What one action was: a test run by how it came out.
function actOf(x, model) {
  const row = x.kind === 'exec' && model ? model.byId.get(x.row) : null;
  for (const p of (row && row.p) || []) { const m = /^(\d+) of (\d+) pass/.exec(String(p[0] || '')); if (m) return m[1] === m[2] ? 'pass' : 'fail'; }
  return ACT[x.kind] || null;
}

const mostOf = (list, model) => {
  const n = new Map();
  for (const x of list) { const act = actOf(x, model); if (act) n.set(act, (n.get(act) || 0) + 1); }
  let best = 'talk', most = 0;
  for (const [act, count] of n) if (count > most) { best = act; most = count; }
  return best;
};

function stretches(list, most, model) {
  const out = [];
  let cur = null;
  for (const x of list) {
    const act = actOf(x, model) || (cur ? cur.act : 'talk');
    // (a third stretch and later ones begin only after a stretch that was worth a step of its own)
    if (!cur || (act !== cur.act && out.length < most && (cur.act === 'talk' || cur.list.length >= Math.max(1, out.length - 1)))) { cur = { act, list: [] }; out.push(cur); }
    cur.list.push(x);
    if (cur.mixed || act !== cur.act) { cur.mixed = true; cur.act = mostOf(cur.list, model); }
  }
  return out;
}

// What a stretch is called: a single action by its own title, more of them by what they were.
function named(act, list) {
  if (list.length === 1) return list[0].title;
  const kinds = new Set(list.map((x) => x.kind)), n = list.length, [did, things] = WORD[act];
  if (act === 'read' && kinds.size === 1 && kinds.has('read')) return `Read ${n} files`;
  if (act === 'write' && kinds.size === 1 && kinds.has('write')) return `Wrote ${n} files`;
  if (act === 'run' && kinds.size === 1 && kinds.has('exec')) return `Ran ${n} commands`;
  if (act === 'talk') return `${n} messages`;
  return [...kinds].every((k) => (ACT[k] || act) === act) ? `${did}: ${n} ${things}` : `${n} actions, mostly ${things}`;
}

// What the agents that have a branch of their own did and no step of the story stands for: groups of actions, cut where a
// step of the agent stands.
function untold(story) {
  const model = story.model, out = [], own = new Map();
  if (!model) return out;
  for (const a of story.agents) if (a.acted && (a.role === 'subagent' || a.kind === 'reviewer')) own.set(a.id, { agent: a, told: new Set(), cuts: [], list: [] });
  if (!own.size) return out;
  for (const s of story.steps) {
    const o = own.get(s.agent);
    if (!o) continue;
    if (s.list) for (const x of s.list) o.told.add(x.row);
    if (!s.hidden || s.kind === 'anchor') o.cuts.push(...(s.start != null ? [s.start, s.t] : [s.t]));
  }
  for (const r of model.rows) {
    const o = own.get(r.a);
    if (!o || r.t0 == null || r.bt || r.ans || r.h === 'ph' || r.h === 'gap' || QUIET.has(r.k) || (r.key && !r.rv) || o.told.has(r.id)) continue;
    const t = Math.max(0, r.t0 - story.start);
    if (t <= story.now + 0.05) o.list.push({ t, row: r.id, title: model.title(r), bello: r.t, kind: r.k, fail: r.st === 'fail' });
  }
  for (const { agent, cuts, list } of own.values()) {
    list.sort((p, q) => p.t - q.t);
    let group = null, last = 0;
    for (const x of list) {
      if (!group || cuts.some((c) => c > last + 0.02 && c <= x.t - 0.02)) { group = []; out.push({ agent, list: group }); }
      group.push(x);
      last = x.t;
    }
  }
  return out;
}

// The story with its groups shown so. The story itself stays as it is.
export function treeStory(story) {
  const steps = [], model = story.model;
  let drawn = 0;
  const put = (s, agent, list, whole) => {
    const parts = whole ? [{ act: mostOf(list, model), list }] : stretches(list, agent && agent.kind === 'reviewer' ? MOST_CHECK : MOST, model);
    parts.forEach(({ act, list: own }, i) => {
      const last = own[own.length - 1], one = own.length === 1;
      steps.push({ ...s, id: i ? s.id + '/' + own[0].row : s.id, act, list: own, count: own.length, t: own[0].t, t1: last.t, row: one ? own[0].row : null,
        title: named(act, own), color: (one && own[0].fail) || act === 'fail' ? 'fail' : 'node',
        explain: one ? 'One action of this agent, as the terminal lists it.' : `What ${s.agentName} did here, one after another. Click to see each action.` });
      drawn += 1;
    });
  };
  for (const s of story.steps) {
    if (s.hidden) { steps.push(s); continue; }
    if (s.kind === 'skip') { steps.push({ ...s, title: 'No review budget left' }); drawn += 1; continue; }
    if (s.kind === 'task') { steps.push({ ...s, explain: 'The task Bello was given. The whole tree grew out of it.' }); drawn += 1; continue; }
    // (that a helper starts is what the step says that splits the work)
    if (s.kind === 'substart') { steps.push({ ...s, hidden: true }); continue; }
    if (s.kind === 'batch') { const act = mostOf((s.members || []).map((m) => ({ row: m.row, kind: (model && (model.byId.get(m.row) || {}).k) || 'exec' })), null); steps.push({ ...s, act: act === 'talk' ? 'run' : act }); drawn += 1; continue; }
    if (s.kind !== 'activity' || !s.list) { steps.push(s); drawn += 1; continue; }
    put(s, story.agentById.get(s.agent), s.list, drawn > LONG);
  }
  for (const { agent, list } of untold(story)) {
    put({ id: `act:${agent.id}:${list[0].row}`, row: null, agent: agent.id, agentName: agent.name, kind: 'activity', mark: true, caption: null }, agent, list, drawn > 2 * LONG);
  }
  // (a stretch of a group may begin after a step of another agent that the group as a whole stood before)
  const order = new Map(steps.map((s, i) => [s, i]));
  steps.sort((p, q) => (p.t - q.t) || (order.get(p) - order.get(q)));
  // two stretches of the same kind right after each other on a branch of its own are one
  const before = new Map(), joined = new Set();
  for (const s of steps) {
    if (s.hidden) continue;
    const agent = story.agentById.get(s.agent), last = before.get(s.agent);
    if (agent && (agent.role === 'subagent' || agent.kind === 'reviewer') && last && last.kind === 'activity' && s.kind === 'activity' && last.act === s.act) {
      last.list = last.list.concat(s.list); last.count = last.list.length; last.t1 = s.t1; last.row = null;
      last.title = named(last.act, last.list);
      last.explain = `What ${last.agentName} did here, one after another. Click to see each action.`;
      joined.add(s);
    } else before.set(s.agent, s);
  }
  if (joined.size) steps.splice(0, steps.length, ...steps.filter((s) => !joined.has(s)));
  const byId = new Map(steps.map((s) => [s.id, s]));
  return {
    ...story, steps, stepById: byId,
    stepForRow(rowId) {
      const direct = steps.find((s) => s.row === rowId && !s.hidden);
      if (direct) return direct;
      const holds = steps.find((s) => (s.kind === 'activity' && s.list.some((x) => x.row === rowId)) || (s.members && s.members.some((x) => x.row === rowId)));
      if (holds) return holds;
      // a helper's start stands at the step that split the work, the result it sent where the coder took it
      const quiet = steps.find((s) => s.hidden && (s.row === rowId || s.ofRow === rowId)), link = quiet && story.links.find((l) => (quiet.kind === 'substart' ? l.to : l.from) === quiet.id);
      const other = link && byId.get(quiet.kind === 'substart' ? link.from : link.to);
      return other && !other.hidden ? other : null;
    },
  };
}
