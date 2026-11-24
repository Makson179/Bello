// The run graph's story: what the graph draws, with which words, and why, from the map model at a moment.
//
// Captions only on the steps that tell the story (the task, the split into subagents, their results, the
// coder's test runs when their outcome changes, ready, every verdict, Bello stepping in, the end), in plain
// words: the describer's title when it is plain, else a fallback, never a command line or a path.
// Repetition becomes one mark: a series of compactions of one agent, a Smart Execution batch (one step that
// lists its commands), results of several subagents arriving one after another (one caption), and an
// agent's small actions between two of its steps when it worked a long stretch (an activity mark with a
// count). Triage checks and runtime checks that woke nobody are not drawn. A check that is still running at
// the moment shown says only that it checks.
//
// Times in the story are seconds since the run started.

import { isStopped } from './fmt.js';

const isThinRow = (row) => row.h === 'ph' || row.h === 'gap';
// Words that give a command, a path or a tool away: such a title never goes on the graph.
export const COMMANDISH = /\b(python3?|pytest|npm|npx|node|git|bash|zsh|sh|pip|make|cargo|go|unittest)\b|\/|\.(py|js|ts|md|json|txt)\b|\s-{1,2}[a-z]|`/i;
const NUMBER_WORDS = ['no', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten'];
const countWord = (n) => (n >= 0 && n < NUMBER_WORDS.length ? NUMBER_WORDS[n] : String(n));
const shorten = (text, n) => { text = String(text || ''); return text.length <= n ? text : text.slice(0, n - 1).replace(/\s+\S*$/, '') + '…'; };
const belloPlain = (text) => (text && !COMMANDISH.test(text) ? text : 'Step');
export const secs = (x) => (x >= 10 ? Math.round(x) + ' s' : (Math.round(x * 10) / 10) + ' s');
export const kTokShort = (n) => (n == null ? '' : n >= 1000 ? (Math.round(n / 100) / 10).toFixed(1) + 'k' : String(n));

function testPill(row) {
  for (const p of row.p || []) {
    const m = /^(\d+) of (\d+) pass/.exec(String(p[0] || ''));
    if (m) return { pass: +m[1], total: +m[2], ok: +m[1] === +m[2], text: p[0] };
  }
  return null;
}
const pillText = (row, re) => { const p = (row.p || []).find((x) => re.test(String(x[0] || ''))); return p ? String(p[0]) : null; };

export const ROLE_NAME = { coder: 'Coder', revision: 'Revision coder', runtime: 'Runtime supervisor', triage: 'Cheap triage',
  completion: 'Completion review', adversary: 'Adversary', checker: 'Findings checker', bello: 'Bello' };
const ROLE_KIND = { coder: 'worker', revision: 'worker', subagent: 'worker', runtime: 'bello', triage: 'bello',
  completion: 'reviewer', adversary: 'reviewer', checker: 'reviewer', bello: 'bello' };
const STAGE_ORDER = ['Coding', 'Review', 'Adversary', 'Follow-up', 'Done'];
// A check, as the builder names its row.
export const CHECK_KINDS = new Set(['review', 'attack', 'check', 'triage', 'alert']);

// One sentence each: what this step is, said for someone who has never seen Bello.
// The steps that tell the story, the only ones with a caption on the graph: the task, the split into helpers,
// the coder saying the work is ready, each check's verdict, each time Bello steps in, and the end.
// (not the task: the header shows it)
export const CAPTIONED = new Set(['split', 'ready', 'verdict', 'intervene', 'restart', 'end']);
// Steps whose caption is Bello's own record, never the describer's words: the end, Bello stepping in, a verdict.
const RECORDED = new Set(['end', 'intervene', 'restart', 'verdict']);
export const LABEL_WORDS = 4;
const ARTICLES = new Set(['the', 'a', 'an']);

// A text as a caption, when it says itself in at most four words once "the", "a" and "an" are left out.
export function fitLabel(text) {
  const words = String(text || '').replace(/[.…:;,!]+$/, '').split(/\s+/).filter((w) => w && !ARTICLES.has(w.toLowerCase()));
  if (!words.length || words.length > LABEL_WORDS) return null;
  const out = words.join(' ');
  return out.charAt(0).toUpperCase() + out.slice(1);
}

// A step's caption: the describer's label; else its title when that fits in four words; else Bello's own short
// words for the step (a check still running says only that it runs).
export function labelOf(s, taskTitle = '') {
  const role = s.role === 'completion' ? 'Review' : s.role === 'adversary' ? 'Adversary' : 'Checker';
  if (s.kind === 'verdict' && s.live) return s.role === 'adversary' ? 'Adversary attacking…' : role + ' checking…';
  if (!RECORDED.has(s.kind)) {
    if (s.narrLabel) return s.narrLabel;
    const fit = s.kind === 'task' ? fitLabel(taskTitle) : fitLabel(s.narrTitle);
    if (fit) return fit;
  }
  // Bello's own record: what its supervisor decided (its title says it), how the run ended
  const bello = String(s.belloTitle || '');
  if (s.kind === 'intervene') {
    return /^Runtime approves/.test(bello) ? 'Supervisor allows a request' : /^Runtime denies/.test(bello) ? 'Supervisor denies a request'
      : /^Runtime asks to restart/.test(bello) ? 'Supervisor restarts the coder' : /^Runtime pauses/.test(bello) ? 'Supervisor pauses the run'
        : /^Runtime marks the task complete/.test(bello) ? 'Supervisor marks it done' : /^Runtime steps in/.test(bello) ? 'Supervisor tells the coder'
          : 'Supervisor steps in';
  }
  if (s.kind === 'end' && s.color === 'ok' && /review budget used up|unreviewed/i.test(bello)) return 'Last change unreviewed';
  if (s.kind === 'task') return 'The task';
  if (s.kind === 'split') return s.count === 1 ? 'One helper starts' : 'Work split in ' + countWord(s.count || 0);
  if (s.kind === 'ready') return (s.nth || 1) > 1 ? 'Ready again' : 'Work is ready';
  if (s.kind === 'intervene') return 'Bello steps in';
  if (s.kind === 'restart') return s.icon === 'revision' ? 'Bello starts a revision' : 'Bello restarts the coder';
  if (s.kind === 'end') return s.color === 'ok' ? 'Run complete' : s.color === 'warn' ? 'Handed to a person' : s.color === 'fail' ? 'Run failed' : 'Run stopped';
  const v = String(s.verdict || '');
  if (s.role === 'completion') return v === 'accepted' ? 'Review accepts the work' : v === 'sent back' ? 'Review sends work back' : 'Review done';
  if (s.role === 'adversary') return /^no findings/.test(v) ? 'No defects found' : /possible/.test(v) ? 'Possible defects found' : /claimed/.test(v) ? 'Adversary claims defects' : 'Adversary reports';
  const kept = /^(\d+) kept/.exec(v);
  return /^no findings kept/.test(v) ? 'No findings kept' : kept ? kept[1] + (kept[1] === '1' ? ' finding kept' : ' findings kept') : 'Checker done';
}

export const EXPLAIN = {
  task: 'The task Bello was given. Everything on this graph happened to get it done.',
  split: (n) => (n === 'one'
    ? 'The coder gave part of the work to a helper (a subagent) that works on it with its own model and memory.'
    : `The coder split the work into ${n} parts and gave each to a helper (a subagent) that works at the same time.`),
  substart: 'A subagent: a helper with its own model and memory that works on one part of the task.',
  merge: 'A subagent handed its finished part back to the coder.',
  test: 'The tests were run here; green means they all pass, red means some fail.',
  command: 'A command the agent ran. The exact command is in the details and in the terminal.',
  batch: (n) => `Smart Execution: Bello ran these ${n} at the same time instead of one after another.`,
  distill: (a, b) => `Log distiller: Bello shortened this command's output from ${a} to ${b} before the agent read it.`,
  compress: 'No Need For Context: Bello compressed this agent\'s memory (its context) so it could keep working without losing the thread.',
  ready: 'The coder said the work is done. This wakes the reviewers.',
  review: 'The completion review checks the work against the task, then accepts it or sends it back.',
  attack: 'The adversary tries to break the finished work in a separate copy of the project.',
  check: 'The findings checker keeps only the adversary\'s findings it can confirm; only what it passes on reaches the coder.',
  checking: 'This check is still running: its outcome shows when it is recorded.',
  deliver: 'What the reviewers found reached the coder.',
  escalate: 'Cheap triage: a quick, cheap check decided that the full runtime supervisor had to wake up.',
  intervene: 'Bello\'s runtime supervisor stepped in to steer the coder.',
  decision: 'The runtime supervisor woke up, looked at the coder\'s work and decided that nothing needed to change.',
  skip: 'No review was left in the budget, so Bello finished without reviewing the last changes.',
  finish: 'Bello finished the run.',
  patch: 'Bello copied the finished changes from the workspace into the project.',
  end: 'The end of the run.',
  restart: 'Bello restarted the coder with a fresh context and a handoff note.',
  problem: 'Something went wrong here; the details say what.',
  user: 'A message you sent to the run.',
  step: 'A step of this agent; the details say more.',
};

// Activity marks: where an agent worked a long stretch between two of its steps, its actions in between
// (reads, edits, commands, messages; the terminal lists each) are one quiet mark with a count.
const ACT_SECONDS = 45, ACT_MIN = 3, ACT_MANY = 8;
const SKIP_KINDS = new Set(['phase', 'gap', 'nnfc', 'send', 'cleanup', 'transport', 'wcheck', 'spawned', 'recv']);
const KIND_WORD = { read: ['read', 'reads'], search: ['search', 'searches'], list: ['listing', 'listings'], write: ['edit', 'edits'],
  exec: ['command', 'commands'], web: ['web request', 'web requests'], tool: ['tool call', 'tool calls'], think: ['message', 'messages'],
  plan: ['plan update', 'plan updates'], reasoning: ['thought', 'thoughts'] };

export function storyOf(model, nowAbs) {
  const run = model.run;
  const first = model.rows.find((r) => r.t0 != null);
  const start = run.started != null ? run.started : (first ? first.t0 : nowAbs);
  const rel = (ts) => (typeof ts === 'number' ? Math.max(0, ts - start) : null);
  const endRow = model.endRow();
  const ended = !!endRow;
  const stopped = !ended && isStopped(run);
  const t = Math.max(0, nowAbs - start);
  const now = ended ? Math.max(rel(endRow.t0) || 0, t) : t;

  // agents ---------------------------------------------------------------------------------------------
  const agents = new Map();
  const roleName = (a) => (a.role === 'subagent' ? model.agentLabel(a) : ROLE_NAME[a.role] || a.name);
  for (const a of model.agents.values()) {
    if (a.hidden) continue;
    const segs = (model.segs.get(a.id) || []).map((s) => ({ t0: rel(s[0]) ?? 0, t1: s[1] == null ? null : rel(s[1]), type: s[2], note: model.named(s[3] || '') }));
    agents.set(a.id, { id: a.id, role: a.role, kind: ROLE_KIND[a.role] || 'worker', name: roleName(a), tag: a.tag, startName: a.name,
      parent: a.parent || null, state: a.state, doing: model.named(a.doing || ''), closed: !!a.closed, segs, steps: [], acted: false, first: null, last: null });
  }
  agents.set('bello', { id: 'bello', role: 'bello', kind: 'bello', name: 'Bello', state: ended ? 'done' : 'watching',
    doing: '', segs: [], steps: [], acted: false, first: null, last: null });

  // steps ----------------------------------------------------------------------------------------------
  const steps = [];
  const byRow = new Map();
  const add = (step) => {
    step.id = step.id || step.row;
    step.t1 = step.t1 === undefined ? null : step.t1;
    step.agentName = (agents.get(step.agent) || {}).name || step.agent;
    steps.push(step);
    if (step.row && !byRow.has(step.row)) byRow.set(step.row, step);
    return step;
  };
  const rows = model.rows.filter((r) => !isThinRow(r));
  const order = new Map(rows.map((r, i) => [r.id, i]));
  const subResultTests = new Map();
  let coderTestState = null;
  let readyCount = 0;

  for (const r of rows) {
    if (r.rv) continue;  // a reviewer's own action: the terminal and its activity mark show it
    const a = r.a;
    const t0 = rel(r.t0);
    // Nothing after "now" is drawn, and a span that ends after "now" is still running at this moment.
    if (t0 != null && t0 > now + 0.05) continue;
    const t1 = r.t1 == null || (!ended && rel(r.t1) > now + 0.05) ? null : rel(r.t1);
    const live = t1 == null && !ended && !stopped && ['nnfc', 'batch', 'review', 'attack', 'check', 'triage', 'exec'].includes(r.k);
    const title = model.title(r);
    const narr = model.narrOf(r);
    const narrT = (narr || {}).t || null;
    const plain = (fallback) => (narrT && !COMMANDISH.test(narrT) ? narrT : fallback);
    const base = { row: r.id, agent: a, t: t0, t1, title, belloTitle: r.t, live, narrTitle: narrT, narrLabel: (narr && narr.p && narr.p.label) || null };
    if (r.k === 'task') {
      add({ ...base, agent: 'coder', kind: 'task', milestone: true, icon: 'task', color: 'worker',
        caption: shorten(model.taskTitle() || title.replace(/^Task: /, ''), 64), explain: EXPLAIN.task });
    } else if (r.k === 'spawn') {
      const n = model.edges.filter((e) => e.f === r.id && e.g === 'spawn').length || +((/(\d+)/.exec(r.t || '') || [])[1] || 0);
      add({ ...base, kind: 'split', milestone: true, icon: 'spawn', color: 'worker', caption: plain(n === 1 ? 'The coder hands part of the work to a subagent' : `The coder splits the work into ${countWord(n)} subagents`),
        count: n, explain: EXPLAIN.split(countWord(n)) });
    } else if (r.k === 'spawned') {
      const sub = agents.get(a);
      add({ ...base, kind: 'substart', icon: 'spawned', color: 'worker', caption: sub ? sub.name : title, explain: EXPLAIN.substart });
    } else if (r.k === 'recv' && r.ra) {
      add({ ...base, kind: 'merge', icon: 'recv', color: 'worker', caption: plain(`${(agents.get(r.ra) || {}).name || 'A subagent'} reports back`),
        from: r.ra, explain: EXPLAIN.merge });
    } else if (r.k === 'recv' && r.key) {
      add({ ...base, kind: 'deliver', icon: 'recv', color: 'worker', caption: plain('The coder gets what the reviewers found'), explain: EXPLAIN.deliver });
    } else if (r.k === 'exec' && r.key && !r.bt) {
      const tp = testPill(r);
      const distill = pillText(r, /^log /);
      let caption = null;
      if (tp && (a === 'coder' || a === 'revision')) {
        const state = tp.ok ? 'pass' : 'fail';
        if (state !== coderTestState) caption = plain(tp.ok ? `All ${tp.total} tests pass` : `${tp.total - tp.pass} of ${tp.total} tests fail`);
        coderTestState = state;
      }
      if (tp && agents.get(a) && agents.get(a).role === 'subagent') subResultTests.set(a, tp);
      add({ ...base, kind: tp ? 'test' : 'command', icon: 'exec', color: tp ? (tp.ok ? 'ok' : 'fail') : (r.st === 'fail' ? 'fail' : 'node'), caption,
        result: tp ? tp.text : null, distill,  // the log distiller's saving: in the step's details, not on the graph
        explain: tp ? EXPLAIN.test : EXPLAIN.command });
    } else if (r.k === 'batch') {
      const members = (r.bm || []).map((id) => model.byId.get(id)).filter(Boolean);
      const n = members.length;
      const reads = n > 0 && members.every((x) => x.k === 'read');
      const execs = n > 0 && members.every((x) => x.k === 'exec');
      const noun = reads ? 'files read' : execs ? 'commands' : 'actions';
      const running = members.filter((x) => x.t1 == null || (!ended && rel(x.t1) > now + 0.05)).length;
      const failed = members.filter((x) => x.st === 'fail' || (testPill(x) && !testPill(x).ok)).length;
      const waited = members.filter((x) => x.q).map((x) => x.q / 1000);
      const short = reads ? `${n} files read at once` : `${n} ${noun} in parallel`;
      const parts = [];
      // a command that has no result when the run is over (stopped, or the recording ends) is said so, never "passed"
      const unfinished = members.filter((x) => x.t1 == null).length;
      if (running && !ended && !stopped) parts.push(`${running} running`);
      else if (unfinished) parts.push(...(failed ? [`${failed} failed`] : []), `${unfinished} without a result`);
      else if (!reads) parts.push(failed ? `${failed} failed` : 'all passed');
      if (waited.length) parts.push(waited.length === 1 ? `one waited ${secs(waited[0])}` : `${waited.length} waited up to ${secs(Math.max(...waited))}`);
      add({ ...base, kind: 'batch', icon: 'batch', color: failed ? 'fail' : 'node', caption: [short].concat(parts).join(' · '), short, minor: reads,
        members: members.map((x) => ({ row: x.id, title: model.title(x), bello: x.t, t: rel(x.t0), t1: x.t1 == null ? null : rel(x.t1),
          waited: x.q ? x.q / 1000 : 0, result: (testPill(x) || {}).text || null, ok: x.st !== 'fail' })),
        explain: EXPLAIN.batch(reads ? `${countWord(n)} reads` : `${countWord(n)} ${noun}`), live: !!running && !ended && !stopped });
    } else if (r.k === 'nnfc') {
      const skipped = !live && (r.key === 0 || /skipped/.test(String(((r.p || [])[0] || [])[0] || '')));
      add({ ...base, kind: 'compress1', icon: 'nnfc', color: 'node', before: r.nb || null, after: live ? null : (r.na || null), skipped, explain: EXPLAIN.compress });
    } else if (r.k === 'ready') {
      readyCount += 1;
      add({ ...base, kind: 'ready', milestone: true, icon: 'ready', color: 'worker', nth: readyCount,
        caption: plain(readyCount > 1 ? 'The coder says it is ready again' : 'The coder says the work is ready'), explain: EXPLAIN.ready });
    } else if (r.k === 'review' || r.k === 'attack' || r.k === 'check') {
      const role = r.k === 'review' ? 'completion' : r.k === 'attack' ? 'adversary' : 'checker';
      const ag = agents.get(r.a) ? r.a : role;
      let color = 'node';
      let verdict = '';
      let checkWords = null;
      if (r.k === 'review') {
        const send = pillText(r, /^send back|^return/);
        verdict = live ? 'checking' : pillText(r, /^accept/) ? 'accepted' : send ? 'sent back' : 'done';
        color = verdict === 'accepted' ? 'ok' : verdict === 'sent back' ? 'fail' : 'node';
      } else if (r.k === 'attack') {
        const claim = pillText(r, /findings? claimed|possible findings/);
        verdict = live ? 'attacking' : claim || 'report written';
        // unconfirmed claims stay neutral: the checker's verdict says what is real
        color = /^no findings/.test(claim || '') ? 'ok' : claim && !/possible/.test(claim) ? 'fail' : 'node';
      } else {
        const nothing = /nothing for the coder/.test(r.t || '') || !!pillText(r, /^nothing sent/);
        const kept = /no findings kept/.test(r.t || '') || nothing ? 'none' : (/(\d+) findings? kept/.exec(r.t || '') || [])[1];
        verdict = live ? 'checking' : kept === 'none' ? 'no findings kept' : kept ? `${kept} kept` : 'done';
        const obs = (r.p || []).map((p) => /^(\d+) observations?/.exec(String(p[0] || ''))).find(Boolean);
        const observations = obs ? `${countWord(+obs[1])} observation${+obs[1] === 1 ? '' : 's'}` : '';
        if (!live && obs) verdict += `, ${observations} passed on`;
        checkWords = kept === 'none' ? (obs ? `The checker keeps no findings, passes ${observations} on`
          : nothing ? 'The checker passes nothing on to the coder' : 'The checker keeps no findings')
          : kept ? `The checker confirms ${kept} finding${kept === '1' ? '' : 's'}` : null;
        color = kept === 'none' ? 'ok' : kept ? 'fail' : 'node';
      }
      if (live) color = 'node';
      const who = r.k === 'review' ? 'The completion review' : r.k === 'attack' ? 'The adversary' : 'The checker';
      add({ id: r.id + ':wake', row: null, ofRow: r.id, agent: ag, t: t0, kind: 'wake', hidden: true, color: 'node', title: `${ROLE_NAME[role]} wakes`, live });
      // Every verdict says its outcome: the describer's title when it names one, else Bello's verdict in words.
      const composed = r.k === 'review' ? (verdict === 'accepted' ? 'The completion review accepts the work'
        : verdict === 'sent back' ? 'The completion review sends the work back' : `${who}: ${verdict}`)
        : r.k === 'attack' ? (/^no findings/.test(verdict) ? 'The adversary finds no defects' : /^possible findings/.test(verdict) ? 'The adversary reports possible findings'
          : /claimed/.test(verdict) ? `The adversary claims ${verdict.replace(/ claimed$/, '').replace(/findings?/, (w) => (w === 'finding' ? 'defect' : 'defects'))}` : `${who}: ${verdict}`)
          : (checkWords || `${who}: ${verdict}`);
      const named = narrT && !COMMANDISH.test(narrT) && (r.k === 'attack' ? /no (findings|defects)|finds|found|claims?|defect/i
        : /accept|send|return|finding|defect|observation|keep|kept|pass/i).test(narrT);
      const caption = live ? (r.k === 'attack' ? 'The adversary is attacking a copy…' : `${who} is checking…`) : (named ? narrT : composed);
      // A check still running at this moment shows nothing of its outcome: no title or pills from its record.
      const liveFields = live ? { title: caption, belloTitle: null } : {};
      add({ ...base, ...liveFields, agent: ag, t: t1 == null ? now : t1, t1: null, start: t0, kind: 'verdict', role, milestone: true, verdict,
        icon: r.k === 'review' ? 'review' : r.k === 'attack' ? 'attack' : 'funnel', color, caption, explain: live ? EXPLAIN.checking : EXPLAIN[r.k] });
    } else if (r.k === 'triage') {
      // a check that woke nobody is not drawn (the builder marks every triage check muted; an escalation says so)
      if (!pillText(r, /^escalate|wake the runtime/) && !/wake the runtime/.test(r.t || '')) continue;
      add({ ...base, kind: 'escalate', icon: 'triage', color: 'warn', caption: live ? 'Triage is checking…' : plain(belloPlain(r.t)),
        explain: live ? EXPLAIN.checking : EXPLAIN.escalate, title: live ? 'Triage is checking…' : title });
    } else if (r.k === 'alert' && r.muted) {
      // The runtime's self-test is not drawn. A wake that ended with "no action needed" (after triage woke it)
      // is a quiet node at the end of its work, so its line has an end; it is not a milestone.
      if (/self-test/i.test(r.t || '') || (!(t1 != null && t0 != null && t1 - t0 > 1) && !model.edges.some((e) => e.to === r.id))) continue;
      add({ ...base, t: t1 != null ? t1 : now, start: t0, kind: 'decision', icon: 'watch', color: 'node', caption: null,
        title: live ? 'The runtime supervisor is looking…' : title, explain: live ? EXPLAIN.checking : EXPLAIN.decision });
    } else if (r.k === 'alert') {
      // drawn where the runtime decided (the end of its wake), like a reviewer's verdict
      add({ ...base, t: t1 != null && t0 != null && t1 > t0 + 1 ? t1 : t0, start: t0, kind: 'intervene', milestone: true, icon: 'bolt', color: 'warn',
        caption: plain(belloPlain(r.t)), explain: EXPLAIN.intervene });
    } else if (r.k === 'finish') {
      const skipped = !!r.sk;
      add({ ...base, agent: 'bello', lane: r.ga || null, kind: skipped ? 'skip' : 'finish', milestone: skipped, icon: skipped ? 'skip' : 'done',
        color: skipped ? 'warn' : 'ok', caption: plain(skipped ? 'Review budget used up: no more reviews' : belloPlain(r.t)),
        explain: skipped ? EXPLAIN.skip : EXPLAIN.finish });
    } else if (r.k === 'patch') {
      add({ ...base, agent: 'bello', kind: 'patch', icon: 'done', color: 'ok', caption: null, explain: EXPLAIN.patch });
    } else if (r.k === 'end') {
      // The end as Bello's builder judged it: green when the run completed, amber when it was escalated to a
      // person, red when it got stuck or the provider failed, grey when it stopped before an outcome. The words
      // are Bello's own end title then ("Bello stopped: the run did not finish").
      const status = String(run.status || '');
      const good = status === 'complete';
      const tone = { completion: 'ok', warn: 'warn', fail: 'fail', muted: 'muted' }[r.c] || (good ? 'ok' : 'muted');
      add({ ...base, agent: 'bello', kind: 'end', milestone: true, icon: !r.i || r.i === 'done' ? 'ok' : r.i, color: tone,
        caption: plain(good ? 'The run is complete' : (r.t || `The run ended: ${status || 'stopped'}`)),
        explain: EXPLAIN.end });
    } else if (r.k === 'restart' || r.k === 'revision') {
      add({ ...base, kind: 'restart', milestone: true, icon: r.k, color: 'warn', caption: plain(belloPlain(r.t)), explain: EXPLAIN.restart });
    } else if (r.k === 'deny' || r.k === 'error') {
      add({ ...base, kind: 'problem', icon: 'error', color: 'fail', caption: plain(belloPlain(r.t)), explain: EXPLAIN.problem });
    } else if (r.k === 'user') {
      add({ ...base, kind: 'user', icon: 'think', color: 'node', caption: plain(belloPlain(r.t)), explain: EXPLAIN.user });
    } else if (r.key && !r.bt && !['send', 'phase'].includes(r.k)) {
      add({ ...base, kind: 'step', icon: r.i || 'unknown', color: 'node', caption: null, explain: EXPLAIN.step });
    }
  }

  // The graph's captions: one short line on the steps that tell the story, and on no other step.
  const taskTitle = model.taskTitle ? model.taskTitle() : '';
  for (const s of steps) if (CAPTIONED.has(s.kind)) s.label = labelOf(s, taskTitle);
  // an adversary that found nothing and a checker that kept nothing: one caption for the two
  for (const a of steps) {
    if (a.kind !== 'verdict' || a.role !== 'adversary' || a.live || !/^no findings/.test(String(a.verdict || ''))) continue;
    const c = steps.find((x) => x.kind === 'verdict' && x.role === 'checker' && !x.live && x.t >= a.t && /^no findings kept/.test(String(x.verdict || '')));
    if (c) { a.label = 'No defects found'; c.label = null; }
  }
  // a "ready" that no review followed (the review budget was used up and the run ended) hands nothing over:
  // the end's caption says how the run ended
  if (ended || stopped) {
    for (const s of steps) {
      if (s.kind === 'ready' && !steps.some((x) => x.kind === 'verdict' && x.role === 'completion' && (x.start ?? x.t) >= s.t)) s.label = null;
    }
  }

  // anchors for edges whose ends are not drawn (a subagent's message out)
  for (const e of model.edges) {
    for (const id of [e.f, e.to]) {
      if (byRow.has(id)) continue;
      const r = model.byId.get(id);
      if (!r || isThinRow(r) || r.t0 == null || rel(r.t0) > now + 0.05) continue;
      add({ id: id + ':anchor', row: null, ofRow: id, agent: r.a, t: rel(r.t0), kind: 'anchor', hidden: true, title: model.title(r), color: 'node' });
      byRow.set(id, steps[steps.length - 1]);
    }
  }

  // repeated compactions of one agent in a row -> one mark with a count
  const rowOrder = (s) => order.get(s.row || s.ofRow) ?? 0;
  steps.sort((x, y) => (x.t - y.t) || (rowOrder(x) - rowOrder(y)));
  const out = [];
  const openGroup = new Map();
  for (const s of steps) {
    if (s.kind === 'compress1') {
      let g = openGroup.get(s.agent);
      if (!g) {
        g = { id: s.row + ':nnfc', row: s.row, agent: s.agent, agentName: s.agentName, t: s.t, t1: s.t1, kind: 'compress', icon: 'nnfc',
          color: 'node', mark: true, members: [], explain: EXPLAIN.compress, title: 'Context compressed' };
        openGroup.set(s.agent, g);
        out.push(g);
      }
      g.members.push({ row: s.row, t: s.t, t1: s.t1, before: s.before, after: s.after, skipped: s.skipped, live: s.live, title: s.title });
      g.t1 = s.t1;
      g.live = s.live;
      continue;
    }
    if (!s.hidden || s.kind === 'wake') openGroup.delete(s.agent);
    out.push(s);
  }
  for (const s of out) {
    if (s.kind !== 'compress') continue;
    const done = s.members.filter((x) => !x.skipped && x.after != null);
    const n = done.length;
    s.count = n;
    s.skippedCount = s.members.filter((x) => x.skipped).length;
    s.caption = s.live && !n ? 'compressing context…' : n > 1 ? `context compressed ×${n}` : n === 1 ? 'context compressed' : 'compression skipped';
    s.title = n > 1 ? `Context compressed ${n} times` : s.caption[0].toUpperCase() + s.caption.slice(1);
    if (s.live) s.caption = n ? `context compressed ×${n} · compressing…` : 'compressing context…';
  }

  // consecutive results from subagents: one caption on the last of them
  const grouped = new Set();
  for (let i = 0; i < out.length; i++) {
    const s = out[i];
    if (s.kind !== 'merge' || grouped.has(s.id)) continue;
    const group = [s];
    for (let j = i + 1; j < out.length; j++) {
      const n = out[j];
      if (n.agent !== s.agent || n.hidden) continue;
      if (n.kind === 'merge') group.push(n); else break;
    }
    for (const x of group) {
      grouped.add(x.id);
      const tp = subResultTests.get(x.from);
      x.result = tp ? tp.text : null;
    }
    if (group.length > 1) {
      for (const x of group) x.caption = null;
      const last = group[group.length - 1];
      const tests = group.map((x) => subResultTests.get(x.from)).filter(Boolean);
      const allOk = tests.length === group.length && tests.every((x) => x.ok);
      last.caption = (group.length === 2 ? 'Both subagents report back' : `All ${countWord(group.length)} subagents report back`) + (allOk ? ', their tests pass' : '');
      last.group = group.map((x) => x.id);
    }
  }

  // links -------------------------------------------------------------------------------------------
  const stepOfRow = (rowId) => {
    const s = byRow.get(rowId);
    if (!s) return null;
    if (s.kind === 'compress1') return out.find((g) => g.kind === 'compress' && g.members.some((x) => x.row === rowId)) || null;
    return s;
  };
  const links = [];
  for (const e of model.edges) {
    const from = stepOfRow(e.f);
    let to = stepOfRow(e.to);
    if (!from || !to) continue;
    // a check's row is drawn twice: it wakes (where links come in) and answers (where links leave)
    if (to.kind === 'verdict') to = out.find((x) => x.id === to.row + ':wake') || to;
    const kind = e.g === 'spawn' ? 'spawn' : e.g === 'result' ? 'result' : e.g === 'ready' ? 'ready' : e.g === 'accept' || e.g === 'report' ? 'handoff'
      : e.g === 'deliver' ? 'deliver' : e.g === 'skipped' ? 'skipped' : e.g === 'trigger' ? 'trigger' : (e.g || e.k || 'link');
    // what set off a quick check that woke Bello: the coder's step (a failure) up to the check; a check that woke
    // nobody is not drawn at all
    if (kind === 'trigger' && to.kind !== 'escalate') continue;
    links.push({ id: e.id, from: from.id, to: to.id, kind, dashed: kind === 'skipped' });
  }

  // which agents acted -----------------------------------------------------------------------------------
  for (const s of out) {
    const ag = agents.get(s.agent);
    if (!ag) continue;
    ag.steps.push(s.id);
    if (!s.hidden || s.kind === 'wake') ag.acted = true;
    ag.first = ag.first == null ? s.t : Math.min(ag.first, s.t);
    ag.last = Math.max(ag.last ?? 0, s.t1 ?? s.t);
  }
  for (const ag of agents.values()) {
    if (ag.kind === 'worker' && ag.segs.some((x) => x.type === 'work' && x.t0 <= now)) ag.acted = true;
    if (ag.role === 'runtime' || ag.role === 'triage') ag.acted = ag.steps.some((id) => { const s = out.find((x) => x.id === id); return s && !s.hidden; });
    if (ag.role === 'completion' || ag.role === 'adversary' || ag.role === 'checker') ag.acted = ag.steps.length > 0;
  }

  // what each agent does now -----------------------------------------------------------------------------
  for (const ag of agents.values()) {
    const seg = ag.segs.find((x) => x.t0 <= now + 1e-6 && (x.t1 == null || x.t1 > now));
    ag.nowSeg = seg || null;
    ag.nowType = ended || stopped ? 'done' : seg ? seg.type : (ag.state || 'idle');
  }

  // activity marks ----------------------------------------------------------------------------------------
  const activity = [];
  const actions = new Map();
  for (const r of rows) {
    if (r.key || r.bt || r.ans || !r.a || r.t0 == null || SKIP_KINDS.has(r.k) || !agents.has(r.a)) continue;
    const at = rel(r.t0);
    if (at > now + 0.05) continue;
    if (!actions.has(r.a)) actions.set(r.a, []);
    actions.get(r.a).push({ t: at, row: r.id, title: model.title(r), bello: r.t, kind: r.k, fail: r.st === 'fail' });
  }
  // each agent's steps so far, in order (its own and the ones Bello put in its row)
  const stepsOf = new Map();
  const stepFor = (id, x) => { if (!stepsOf.has(id)) stepsOf.set(id, []); stepsOf.get(id).push(x); };
  for (const x of out) {
    if (!(x.t <= now + 0.05)) continue;
    stepFor(x.agent, x);
    if (x.lane != null && x.lane !== x.agent) stepFor(x.lane, x);
  }
  for (const ag of agents.values()) {
    const list = actions.get(ag.id);
    if (!list || !ag.acted) continue;
    const stops = (stepsOf.get(ag.id) || []).flatMap((x) => (x.start != null ? [x.start, x.t] : [x.t]));
    const cuts = [-Infinity, ...[...new Set(stops)].sort((p, q) => p - q), Infinity];
    // The actions between two cuts. They are in time order as a rule: then one pass over them is enough.
    let inOrder = true;
    for (let i = 0; i < list.length && inOrder; i++) if (typeof list[i].t !== 'number' || (i && !(list[i].t >= list[i - 1].t))) inOrder = false;
    let at = 0;
    for (let e = 0; e + 1 < cuts.length; e++) {
      let group;
      if (inOrder) {
        while (at < list.length && !(list[at].t > cuts[e] + 0.05)) at++;
        let to = at;
        while (to < list.length && list[to].t < cuts[e + 1] - 0.05) to++;
        group = list.slice(at, to);
        at = to;
      } else {
        group = list.filter((x) => x.t > cuts[e] + 0.05 && x.t < cuts[e + 1] - 0.05);
      }
      if (!group.length) continue;
      const span = group[group.length - 1].t - group[0].t;
      if (!((span >= ACT_SECONDS && group.length >= ACT_MIN) || group.length >= ACT_MANY)) continue;
      const counts = {};
      for (const x of group) counts[x.kind] = (counts[x.kind] || 0) + 1;
      const parts = Object.entries(counts).sort((p, q) => q[1] - p[1]).map(([kind, c]) => `${c} ${(KIND_WORD[kind] || ['step', 'steps'])[c === 1 ? 0 : 1]}`);
      const failed = group.filter((x) => x.fail).length;
      const id = `act:${ag.id}:${group[0].row}`;
      const mark = { id, row: null, agent: ag.id, agentName: ag.name, t: group[0].t, t1: group[group.length - 1].t, kind: 'activity', color: 'node',
        count: group.length, list: group, mark: true, title: `${group.length} actions`, caption: null,
        explain: `${ag.name} worked here: ${parts.join(', ')}${failed ? ` (${failed} failed)` : ''}. Click to see each one.` };
      activity.push(mark);
      ag.steps.push(id);
    }
  }
  const all = out.concat(activity).sort((x, y) => (x.t - y.t) || (rowOrder(x) - rowOrder(y)));

  // the stage still to come (for "next: …") --------------------------------------------------------------
  const roles = run.roles || {};
  const visited = new Set((run.visits || []).filter((v) => rel(v[1]) <= now + 1e-6).map((v) => v[0]));
  const lastVisit = (run.visits || []).filter((v) => rel(v[1]) <= now + 1e-6).map((v) => v[0]).pop();
  const enabled = { Coding: true, Review: roles.completion !== false, Adversary: roles.adversary !== false, 'Follow-up': roles.adversary !== false, Done: true };
  let next = null;
  if (!ended && !stopped) {
    for (let i = Math.max(0, STAGE_ORDER.indexOf(lastVisit || 'Coding') + 1); i < STAGE_ORDER.length; i++) {
      const name = STAGE_ORDER[i];
      if (enabled[name] && !visited.has(name) && name !== 'Done') { next = name; break; }
    }
  }

  return {
    start, t, now, ended, stopped, agents: [...agents.values()], agentById: agents, steps: all,
    stepById: new Map(all.map((s) => [s.id, s])), links, next, model,
    // The step that stands for a row: itself, its batch, its compaction series, the activity mark that holds
    // it, or (a check) its verdict.
    stepForRow(rowId) {
      const direct = all.find((s) => s.row === rowId && !s.hidden);
      if (direct) return direct;
      for (const s of all) {
        if (s.kind === 'batch' && s.members.some((x) => x.row === rowId)) return s;
        if (s.kind === 'compress' && s.members.some((x) => x.row === rowId)) return s;
        if (s.kind === 'activity' && s.list.some((x) => x.row === rowId)) return s;
      }
      return null;
    },
  };
}
