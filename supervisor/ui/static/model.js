// Client copy of the map. The server builds the map; this module applies its operations:
// rows (every step, key or not), agents, edges, the agents' tracks over time (``segs``), their
// context (``ctx``), Bello's wake checks (``tick``), now-markers, savings and the describer's texts.
// The graph (scene.js, layout.js, graph.js) and the terminal draw from it.
//
// The describer's texts (``narr`` operations: plain titles and summaries for key steps,
// names for subagents, a short task title) are kept apart from the rows. They are shown
// only while the "Model descriptions" setting is on; small actions keep Bello's titles.

import { isStopped } from './fmt.js';

const isThin = (node) => node.h === 'ph' || node.h === 'gap';
// Bello's start-order names, also lowercased inside a sentence ("Send to subagent 1: …").
const SUBAGENT_NAME = /\b(Subagent|subagent) (\d+)\b/g;
const HAS_SUBAGENT_NAME = /\b[Ss]ubagent \d+\b/;

function emptyNarr() { return { rows: new Map(), agents: new Map(), task: null, by: [], info: {}, v: 0 }; }

function narrFrom(snapshot) {
  const narr = emptyNarr();
  if (!snapshot) return narr;
  for (const [id, entry] of Object.entries(snapshot.rows || {})) narr.rows.set(id, entry);
  for (const [id, entry] of Object.entries(snapshot.agents || {})) narr.agents.set(id, entry);
  narr.task = snapshot.task || null;
  narr.by = (snapshot.by || []).slice();
  narr.info = snapshot.info || {};
  return narr;
}

export class MapModel {
  constructor() {
    this.listeners = new Set();
    this.timeMode = 'elapsed';
    this.showNarr = true;
    this.reset({ epoch: '', cursor: -1, run: {}, agents: [], rows: [], edges: [], now: {}, savings: {} });
  }

  on(fn) { this.listeners.add(fn); return () => this.listeners.delete(fn); }
  emit(change) { for (const fn of this.listeners) fn(change); }

  reset(snapshot) {
    this.epoch = snapshot.epoch || '';
    this.cursor = snapshot.cursor == null ? -1 : snapshot.cursor;
    this.run = snapshot.run || {};
    this.agents = new Map();
    for (const agent of snapshot.agents || []) this.agents.set(agent.id, agent);
    this.rows = [];
    this.byId = new Map();
    this.rowIndex = new Map();
    for (const node of snapshot.rows || []) this._addRow(node, false);
    this.edges = (snapshot.edges || []).slice();
    this.now = snapshot.now || {};
    this.savings = snapshot.savings || {};
    this.narr = narrFrom(snapshot.narr);
    this.segs = new Map(Object.entries(snapshot.segs || {}));
    this.ctx = new Map(Object.entries(snapshot.ctx || {}));
    this.ticks = (snapshot.ticks || []).slice();
    this.tickById = new Map(this.ticks.map((tick) => [tick.id, tick]));
    this._namesV = -1;  // the names cache belongs to the previous map
    this.freshUntil = new Map();
    this.version = (this.version || 0) + 1;
    this.rowsVersion = (this.rowsVersion || 0) + 1;
    this.graphVersion = (this.graphVersion || 0) + 1;
  }

  _addRow(node, fresh) {
    node._v = 1;
    this.rowIndex.set(node.id, this.rows.length);
    this.rows.push(node);
    this.byId.set(node.id, node);
    if (fresh && node.key) this.freshUntil.set(node.id, performance.now() + 1500);
  }

  apply(ops) {
    let structural = false;
    let reset = false;
    let narr = false;
    for (const op of ops) {
      const kind = op[0];
      if (kind === 'reset') { this.reset(op[1]); structural = true; reset = true; continue; }
      if (kind === 'run') {
        const stopped = isStopped(this.run);
        Object.assign(this.run, op[1]);
        // A run that stops (its controller gone, its recording over) ends the graph: nothing comes next.
        if ('visits' in op[1] || 'roles' in op[1] || 'ended' in op[1] || 'started' in op[1] || isStopped(this.run) !== stopped) structural = true;
        continue;
      }
      if (kind === 'agent') {
        const prev = this.agents.get(op[1].id);
        if (!prev || prev.closed !== op[1].closed || prev.hidden !== op[1].hidden) structural = true;
        this.agents.set(op[1].id, prev ? Object.assign(prev, op[1]) : op[1]);
        continue;
      }
      if (kind === 'row') {
        this._addRow(op[1], true);
        this.rowsVersion += 1;
        structural = true;
        continue;
      }
      if (kind === 'upd') {
        const node = this.byId.get(op[1]);
        if (!node) continue;
        const patch = op[2];
        if ('key' in patch && !!patch.key !== !!node.key && patch.key) this.freshUntil.set(node.id, performance.now() + 1500);
        Object.assign(node, patch);
        node._v = (node._v || 0) + 1;
        this.rowsVersion += 1;
        structural = true;
        continue;
      }
      if (kind === 'edge') { this.edges.push(op[1]); structural = true; continue; }
      if (kind === 'segs') {
        // An agent's track from an index on.
        this.segs.set(op[1], (this.segs.get(op[1]) || []).slice(0, op[2]).concat(op[3]));
        structural = true;
        continue;
      }
      if (kind === 'ctx') {
        const start = op[2];
        this.ctx.set(op[1], (start == null ? [] : (this.ctx.get(op[1]) || []).slice(0, start)).concat(op[3]));
        structural = true;
        continue;
      }
      if (kind === 'tick') {
        if (!this.tickById.has(op[1].id)) { this.ticks.push(op[1]); this.tickById.set(op[1].id, op[1]); }
        structural = true;
        continue;
      }
      if (kind === 'now') { this.now = op[1]; continue; }
      if (kind === 'savings') { this.savings = op[1]; continue; }
      if (kind === 'narr') { this._applyNarr(op[1] || {}); narr = true; continue; }
    }
    if (structural) this.graphVersion += 1;
    this.version += 1;
    this.emit({ structural, reset, narr });
  }

  _applyNarr(update) {
    const narr = this.narr;
    if (update.by) narr.by = update.by.slice();
    for (const [id, entry] of Object.entries(update.rows || {})) narr.rows.set(id, entry);
    for (const [id, entry] of Object.entries(update.agents || {})) narr.agents.set(id, entry);
    if (update.task) narr.task = update.task;
    if (update.info) narr.info = update.info;
    narr.v += 1;
  }

  // ---- the describer's texts -----------------------------------------------------------------
  setShowNarr(on) {
    const value = !!on;
    if (value === this.showNarr) return false;
    this.showNarr = value;
    this.narr.v += 1;
    this.version += 1;
    return true;
  }

  // The description of a key step, when there is one and the setting shows it.
  narrOf(node) {
    if (!this.showNarr || !node || !node.key) return null;
    return this.narr.rows.get(node.id) || null;
  }

  // The title a row shows: the describer's for a described key step, else Bello's, with
  // the subagents' new names where Bello's title names one ("Result from Subagent 2").
  title(node) {
    if (!node) return '';
    const narr = this.narrOf(node);
    if (narr && narr.t) return narr.t;
    return node.ra || HAS_SUBAGENT_NAME.test(node.t || '') ? this.named(node.t || '') : (node.t || '');
  }

  // Bello's start-order names ("Subagent 2") replaced by the describer's names, in Bello's own texts.
  named(text) {
    if (!text || !this.showNarr || !this.narr.agents.size) return text || '';
    if (this._namesV !== this.narr.v) {
      this._names = new Map();  // start-order number -> the describer's name
      for (const [id, entry] of this.narr.agents) {
        const agent = this.agents.get(id);
        const number = agent && /^Subagent (\d+)$/.exec(agent.name || '');
        if (number && entry && entry.n) this._names.set(number[1], entry.n);
      }
      this._namesV = this.narr.v;
    }
    return String(text).replace(SUBAGENT_NAME, (whole, word, number) => this._names.get(number) || whole);
  }

  // An agent's name as the page shows it: the describer's name for a subagent, else Bello's.
  agentLabel(agent) {
    if (!agent) return '';
    if (this.showNarr) {
      const entry = this.narr.agents.get(agent.id);
      if (entry && entry.n) return entry.n;
    }
    return agent.name || '';
  }

  agentNamed(agent) { return !!(agent && this.showNarr && this.narr.agents.get(agent.id)); }

  // The task as the header shows it: the describer's short title, else the task's first line.
  taskTitle() {
    const task = this.showNarr && this.narr.task;
    return (task && task.t) || this.run.task || '';
  }

  // Who wrote a description: the model, without its engine prefix ("claude-haiku-5-5").
  describedBy(entry) {
    const by = entry && entry.b != null ? this.narr.by[entry.b] : null;
    const model = by && by.model ? String(by.model) : '';
    return model.includes('/') ? model.slice(model.lastIndexOf('/') + 1) : model;
  }


  rootId() {
    const root = this.rows.find((node) => node.k === 'task');
    return root ? root.id : '';
  }

  // The run's end vertex, if it ended (the latest one: a resumed run ends again).
  endRow() {
    for (let i = this.rows.length - 1; i >= Math.max(0, this.rows.length - 400); i--) {
      if (this.rows[i].k === 'end') return this.rows[i];
    }
    return null;
  }

  isFresh(id) {
    const until = this.freshUntil.get(id);
    if (!until) return false;
    if (performance.now() > until) { this.freshUntil.delete(id); return false; }
    return true;
  }

  // Now-markers as drawn. With the controller gone and the run not ended, one marker
  // shows where the run stopped (the coder's last step) instead of agents that look active.
  markers() {
    if (!isStopped(this.run)) return this.now;
    const id = ['revision', 'coder'].find((a) => this.now[a] && this.now[a].node) ||
      Object.keys(this.now).filter((a) => this.now[a] && this.byId.has(this.now[a].node))
        .sort((a, b) => this.rowIndex.get(this.now[b].node) - this.rowIndex.get(this.now[a].node))[0];
    return id ? { [id]: { node: this.now[id].node, waiting: false, stopped: true } } : {};
  }

  hasNode(id) { return this.byId.has(id) || this.tickById.has(id); }

  // A row or a wake check by id (the panel and the terminal open both).
  node(id) { return this.byId.get(id) || this.tickById.get(id) || null; }

  // The pills worth a place on a row: not the ones whose words are already in the title,
  // and not the reviewers' step counts or compression counts (those are in the panel).
  shownPills(node) {
    // Against the title the row shows: a model title rarely repeats Bello's verdict words.
    const title = this.title(node).toLowerCase();
    return (node.p || []).filter((pill) => {
      const text = String(pill[0] || '').toLowerCase();
      if (!text || title.includes(text)) return false;
      if (/^\d+ steps?$/.test(text) || text.startsWith('nnfc ×')) return false;
      return true;
    });
  }

  // The agent's latest row (key step or not).
  lastNodeOf(agentId) {
    for (let i = this.rows.length - 1; i >= 0; i--) {
      const node = this.rows[i];
      if (node.a === agentId && !isThin(node)) return node.id;
    }
    return null;
  }

  // Text a search looks at: both titles, the description, subtitle, pills and the agent's names.
  searchText(node) {
    const stamp = node._v + ':' + this.narr.v;
    if (node._q && node._qv === stamp) return node._q;
    const agent = this.agents.get(node.a);
    const narr = this.narrOf(node);
    node._q = [node.t || '', narr ? narr.t || '' : '', narr ? narr.s || '' : '', node.sub || '', ...(node.p || []).map((p) => p[0]),
      agent ? agent.short || '' : '', agent ? agent.name : '', agent ? this.agentLabel(agent) : ''].join(' ').toLowerCase();
    node._qv = stamp;
    return node._q;
  }
}
