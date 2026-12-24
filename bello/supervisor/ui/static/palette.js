// The run graph's colours, each with one meaning, and the names the page gives agents.
//
// Blue: the coder and its subagents, the ones who work on the task. Grey: the reviewers (completion review,
// adversary, findings checker), neutral. Green: passed, accepted, finished well. Red: failed, sent back,
// defects found. Amber: Bello's supervision steps in (runtime supervisor, cheap triage), or something was
// skipped or left unreviewed.

import { COLORS, PILL } from './fmt.js';
import { inRows } from './view.js';

export const D = {
  worker: '#5EC8FF', reviewer: '#AEB6C1', ok: '#63DB98', fail: '#FF8E9C', warn: '#FFC266',
  muted: '#8C95A2', dim: '#69727E', caption: '#C9CED6', captionStrong: '#E8EBEF', link: '#7D8693', bg: '#0D0F12',
};

const WORKERS = new Set(['coder', 'revision', 'subagent']);
const REVIEWERS = new Set(['completion', 'adversary', 'checker']);

// On the tree each role has a colour of its own, the one of its roots and its branches (treepaint.js); Bello is white.
const OWN = inRows ? null : { coder: '#57c1ff', revision: '#57c1ff', subagent: '#8ed3ff', completion: '#59d499', adversary: '#ff6161', checker: '#ffc533', runtime: '#ff9d47', triage: '#ff9d47' };

export function roleColor(role) {
  if (OWN) return OWN[role] || '#dadbdf';
  if (WORKERS.has(role)) return D.worker;
  if (REVIEWERS.has(role)) return D.reviewer;
  if (role === 'runtime' || role === 'triage') return D.warn;
  return D.muted;
}

// The end of the run is green only when the run completed.
export function endedWell(model) { return !model.run.status || model.run.status === 'complete'; }

export function agentColor(model, agentId) {
  if (OWN && (agentId === 'task' || agentId === 'bello')) return '#ffffff';
  if (agentId === 'task') return COLORS.task;
  if (agentId === 'bello') {
    // Bello's own colour is the colour of the run's end (grey when it stopped, amber when escalated).
    const end = model.endRow();
    if (end && end.c) return PILL[end.c] || COLORS[end.c] || COLORS.bello;
    return endedWell(model) ? COLORS.bello : PILL.fail;
  }
  const agent = model.agents.get(agentId);
  return agent ? roleColor(agent.role) : COLORS.system;
}

const ROLE_NAMES = { coder: 'Coder', revision: 'Revision coder', runtime: 'Runtime supervisor', triage: 'Cheap triage',
  completion: 'Completion review', adversary: 'Adversary', checker: 'Findings checker' };

// An agent's name as the page shows it: the describer's name for a subagent (else Bello's "Subagent 2"),
// the role's full name for the others.
export function displayName(model, agent) {
  if (!agent) return '';
  if (agent.role === 'subagent') return model.agentLabel(agent);
  return ROLE_NAMES[agent.role] || model.agentLabel(agent);
}

export function agentName(model, id) {
  if (id === 'task') return 'Task';
  if (id === 'bello' || id === 'system') return 'Bello';
  const agent = model.agents.get(id);
  return agent ? displayName(model, agent) : String(id || '');
}

// "subagent of the coder", "subagent of Slug function": a subagent's place, said in words.
export function subagentOf(model, agent) {
  if (!agent || agent.role !== 'subagent') return '';
  const parent = agent.parent ? model.agents.get(agent.parent) : null;
  if (!parent || parent.role === 'coder') return 'subagent of the coder';
  if (parent.role === 'revision') return 'subagent of the revision coder';
  return 'subagent of ' + displayName(model, parent);
}

// How deep a subagent sits: 1 under the coder, 2 under a subagent of the coder, and so on.
export function depthOf(model, agent) {
  let depth = 0;
  const seen = new Set();
  let current = agent;
  while (current && current.role === 'subagent' && current.parent && !seen.has(current.id)) {
    seen.add(current.id);
    depth += 1;
    current = model.agents.get(current.parent);
  }
  return depth;
}

// "claude-code/claude-haiku-5-5" -> "Haiku 5.5"; other models keep their own name.
export function modelText(model, effort) {
  let name = String(model || '');
  if (name.includes('/')) name = name.slice(name.lastIndexOf('/') + 1);
  const claude = /^claude-(haiku|sonnet|opus|fable)-(\d+)-(\d+)/.exec(name);
  if (claude) name = claude[1][0].toUpperCase() + claude[1].slice(1) + ' ' + claude[2] + '.' + claude[3];
  return [name, effort].filter(Boolean).join(' · ');
}
