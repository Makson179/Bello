// The steps of the tree view, from the story's (story.js). The story shows a group of an agent's small actions as one mark
// with a count; on the tree the group is shown by what the agent did: stretches of one kind (it read, it wrote, it ran
// commands), each a small step. No DOM.
//
// A stretch keeps its place while the run goes on: the actions are taken in the order they came, a new stretch begins
// where the kind changes, and once a group has as many as it may have, what comes stays in its last one. So a group never
// makes the tree much longer; and on a tree that has got very long already, later groups stay whole.

const ACT = { read: 'read', search: 'read', list: 'read', web: 'read', write: 'write', plan: 'write', exec: 'run', tool: 'run' };
const WORD = { read: ['Read', 'reads'], write: ['Wrote', 'edits'], run: ['Ran', 'commands'], talk: ['Said', 'messages'] };
const MOST = 6, MOST_CHECK = 4;    // stretches of one group, on the trunk and on a check's limb
const LONG = 120;                  // steps of a tree of about four screens: from then on a group stays whole

const mostOf = (list) => {
  const n = new Map();
  for (const x of list) { const act = ACT[x.kind]; if (act) n.set(act, (n.get(act) || 0) + 1); }
  let best = 'talk', most = 0;
  for (const [act, count] of n) if (count > most) { best = act; most = count; }
  return best;
};

function stretches(list, most) {
  const out = [];
  let cur = null;
  for (const x of list) {
    const act = ACT[x.kind] || (cur ? cur.act : 'talk');
    // (a third stretch and later ones begin only after a stretch that was worth a step of its own)
    if (!cur || (act !== cur.act && out.length < most && (cur.act === 'talk' || cur.list.length >= Math.max(1, out.length - 1)))) { cur = { act, list: [] }; out.push(cur); }
    cur.list.push(x);
    if (cur.mixed || act !== cur.act) { cur.mixed = true; cur.act = mostOf(cur.list); }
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

// The story with its groups shown so. The story itself stays as it is.
export function treeStory(story) {
  const steps = [];
  let drawn = 0;
  for (const s of story.steps) {
    if (s.hidden) { steps.push(s); continue; }
    if (s.kind === 'batch') { const act = mostOf((s.members || []).map((m) => ({ kind: (story.model && (story.model.byId.get(m.row) || {}).k) || 'exec' }))); steps.push({ ...s, act: act === 'talk' ? 'run' : act }); drawn += 1; continue; }
    if (s.kind !== 'activity' || !s.list) { steps.push(s); drawn += 1; continue; }
    const agent = story.agentById.get(s.agent), check = agent && agent.kind === 'reviewer';
    const parts = drawn > LONG ? [{ act: mostOf(s.list), list: s.list }] : stretches(s.list, check ? MOST_CHECK : MOST);
    parts.forEach(({ act, list }, i) => {
      const last = list[list.length - 1];
      steps.push({ ...s, id: i ? s.id + '/' + list[0].row : s.id, act, list, count: list.length, t: list[0].t, t1: last.t, row: list.length === 1 ? list[0].row : null, group: s.id,
        title: named(act, list), color: list.length === 1 && list[0].fail ? 'fail' : 'node',
        explain: list.length === 1 ? 'One action of this agent, as the terminal lists it.' : `What ${s.agentName} did here, one after another. Click to see each action.` });
      drawn += 1;
    });
  }
  // (a stretch of a group may begin after a step of another agent that the group as a whole stood before)
  const order = new Map(steps.map((s, i) => [s, i]));
  steps.sort((p, q) => (p.t - q.t) || (order.get(p) - order.get(q)));
  const byId = new Map(steps.map((s) => [s.id, s]));
  return {
    ...story, steps, stepById: byId,
    stepForRow(rowId) {
      const direct = steps.find((s) => s.row === rowId && !s.hidden);
      if (direct) return direct;
      return steps.find((s) => (s.kind === 'activity' && s.list.some((x) => x.row === rowId)) || (s.members && s.members.some((x) => x.row === rowId))) || null;
    },
  };
}
