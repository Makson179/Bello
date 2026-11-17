// Client copy of the map. The server builds the map; this module applies its
// operations and derives what the page shows: the map rows (key steps that the
// settings let through, plus phase headers, time gaps and restart dividers),
// their positions and lane segments, and the terminal lines (every row).
//
// The describer's texts (``narr`` operations: plain titles and summaries for key steps,
// names for subagents, a short task title) are kept apart from the rows. They are shown
// only while the "Model descriptions" setting is on; small actions keep Bello's titles.

import { isStopped } from './fmt.js';

export const HEADS_H = 32;        // the sticky lane heads above the first row
const DENSITY = {
  compact: { row: 28, thin: 22 },
  comfortable: { row: 36, thin: 26 },
};
export const MAX_VISIBLE_LANES = 8;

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
    this.show = { supervision: true, subagents: true, triage: false };
    this.density = 'compact';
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
    this._namesV = -1;  // the names cache belongs to the previous map
    this.freshUntil = new Map();
    this._dirtyView = true;
    this.version = (this.version || 0) + 1;
    this.rowsVersion = (this.rowsVersion || 0) + 1;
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
      if (kind === 'run') { Object.assign(this.run, op[1]); continue; }
      if (kind === 'agent') {
        const prev = this.agents.get(op[1].id);
        if (!prev || prev.lane !== op[1].lane) structural = true;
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
        // A small step that turns out to be a test run (or the other way round) changes the map.
        if ('key' in patch && !!patch.key !== !!node.key) {
          structural = true;
          if (patch.key) this.freshUntil.set(node.id, performance.now() + 1500);
        }
        if ('l' in patch || 'h' in patch) structural = true;
        Object.assign(node, patch);
        node._v = (node._v || 0) + 1;
        this.rowsVersion += 1;
        continue;
      }
      if (kind === 'edge') { this.edges.push(op[1]); structural = true; continue; }
      if (kind === 'now') { this.now = op[1]; continue; }
      if (kind === 'savings') { this.savings = op[1]; continue; }
      if (kind === 'narr') { this._applyNarr(op[1] || {}); narr = true; continue; }
    }
    if (structural) this._dirtyView = true;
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


  // ---- settings ---------------------------------------------------------------------------
  setShow(show) {
    const next = { supervision: !!show.supervision, subagents: !!show.subagents, triage: !!show.triage && !!show.supervision };
    if (JSON.stringify(next) === JSON.stringify(this.show)) return false;
    this.show = next;
    this._dirtyView = true;
    this.version += 1;
    return true;
  }

  setDensity(density) {
    const value = DENSITY[density] ? density : 'compact';
    if (value === this.density) return false;
    this.density = value;
    this._dirtyView = true;
    this.version += 1;
    return true;
  }

  rowH() { return DENSITY[this.density].row; }
  thinH() { return DENSITY[this.density].thin; }

  agentRole(id) { const agent = this.agents.get(id); return agent ? agent.role : ''; }

  // Whether a row is drawn on the map: key steps the settings let through, and the rows
  // that belong to the whole run (phase headers, time gaps, restart dividers).
  visible(node) {
    if (isThin(node) || node.h === 'div') return true;
    if (!node.key) return false;
    const role = this.agentRole(node.a);
    if (role === 'subagent') return this.show.subagents;
    if (role === 'triage') return this.show.triage;
    if (node.l === 0) return this.show.supervision;
    return true;
  }

  // Whether the settings show this agent's key steps on the map.
  agentShown(agentId) {
    const role = this.agentRole(agentId);
    if (role === 'subagent') return this.show.subagents;
    if (role === 'triage') return this.show.triage;
    if (['runtime', 'completion', 'adversary', 'checker'].includes(role)) return this.show.supervision;
    return true;
  }

  // Compact lanes for narrow screens: labels keep most of the row.
  setCompact(compact) {
    if (this.compact === compact) return false;
    this.compact = compact;
    return true;
  }

  watchShown() { return this.show.supervision || this.show.triage; }

  laneX(lane) {
    const shift = this.watchShown() ? 0 : (this.compact ? 22 : 52);
    if (this.compact) return (!lane ? 14 : 38 + (lane - 1) * 22) - shift;
    if (!lane) return 30;
    if (lane === 1) return 88 - shift;
    return 128 + (lane - 2) * 30 - shift;
  }

  textX() {
    const view = this.view();
    const lanes = Math.min(Math.max(view.maxLane, 1), MAX_VISIBLE_LANES + 1);
    if (this.compact) return Math.max(this.laneX(lanes) + 18, 64);
    return Math.max(this.laneX(lanes) + 28, 100);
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

  // Map rows with positions, the key step that stands for every row, lane segments and
  // edges; recomputed only when the structure or the settings changed.
  view() {
    if (!this._dirtyView && this._view) return this._view;
    const rowH = this.rowH();
    const thinH = this.thinH();
    const items = [];
    const indexOf = new Map();
    const tops = [];
    // owner: row id -> the latest key step of the same agent at or before it (its start if none yet).
    const owner = new Map();
    const lastKey = new Map();
    const lastCx = new Map();
    const rootId = this.rootId();
    let maxLane = 1;
    let y = HEADS_H + 4;
    let previousThin = false;
    for (const node of this.rows) {
      const thin = isThin(node);
      if (!thin) {
        if (node.key || node.h === 'div') { lastKey.set(node.a, node.id); owner.set(node.id, node.id); }
        else owner.set(node.id, lastKey.get(node.a) || rootId);
      }
      if (!this.visible(node)) {
        if (node.cx != null) lastCx.set(node.a, node.cx);
        continue;
      }
      if (thin && previousThin) {
        // Never two thin rows of a kind in a row: the later one wins, so an emptied phase gives way.
        const last = items[items.length - 1];
        if (last && last.n.h === node.h) { items.pop(); tops.pop(); indexOf.delete(last.n.id); y -= last.h; }
      }
      previousThin = thin;
      const h = thin ? thinH : rowH;
      indexOf.set(node.id, items.length);
      items.push({ n: node, y, h, cxBefore: lastCx.get(node.a) });
      tops.push(y);
      y += h;
      if (node.cx != null) lastCx.set(node.a, node.cx);
      if (!thin && node.h !== 'div') maxLane = Math.max(maxLane, node.l || 0);
    }
    const height = y + 16;
    // Lane segments: consecutive map rows of the same agent. The line carries the agent's
    // context as last measured before the lower row, so it thins after a compression.
    const lanes = [];
    const lastOfAgent = new Map();
    for (let i = 0; i < items.length; i++) {
      const node = items[i].n;
      if (isThin(node) || node.h === 'div' || !node.a || node.l === 0) continue;
      if (node.k === 'task' && node.a === 'task') { lastOfAgent.set('coder', i); continue; }
      const key = node.a === 'bello' ? 'coder' : node.a;
      const prev = lastOfAgent.get(key);
      if (prev != null) {
        const before = items[i].cxBefore != null ? items[i].cxBefore : items[prev].n.cx;
        lanes.push({ from: prev, to: i, agent: key, wait: !!items[prev].n.w, cx: node.k === 'nnfc' && before == null ? null : before });
      }
      lastOfAgent.set(key, i);
    }
    // Explicit edges, each end on the map row that stands for it. A hidden triage check
    // passes its signal on from the step that triggered it.
    const triggerOf = new Map();
    for (const edge of this.edges) if (edge.k === 'trigger') triggerOf.set(edge.to, edge.f);
    const onMap = (id, depth = 0) => {
      const at = indexOf.get(id);
      if (at != null) return at;
      const node = this.byId.get(id);
      if (!node || depth > 3) return null;
      if (node.key) {
        const source = this.agentRole(node.a) === 'triage' ? triggerOf.get(id) : null;
        return source ? onMap(source, depth + 1) : null;
      }
      const stand = owner.get(id);
      const index = stand != null ? indexOf.get(stand) : null;
      return index == null ? null : index;
    };
    const edges = [];
    const seen = new Set();
    for (const edge of this.edges) {
      const from = onMap(edge.f), to = onMap(edge.to);
      if (from == null || to == null || from === to) continue;
      const sig = edge.k + ':' + from + ':' + to;
      if (seen.has(sig)) continue;
      seen.add(sig);
      edges.push({ from, to, k: edge.k, c: edge.c, id: edge.id });
    }
    const all = lanes.map((e) => Object.assign({ k: e.wait ? 'wait' : 'lane' }, e)).concat(edges);
    // Bucket edges by row index so a frame only looks at edges near the viewport.
    const BUCKET = 64;
    const buckets = new Map();
    const long = [];
    for (const e of all) {
      const a = Math.min(e.from, e.to), b = Math.max(e.from, e.to);
      e.min = a; e.max = b;
      if (b - a > 256) { long.push(e); continue; }
      for (let k = Math.floor(a / BUCKET); k <= Math.floor(b / BUCKET); k++) {
        let list = buckets.get(k);
        if (!list) { list = []; buckets.set(k, list); }
        list.push(e);
      }
    }
    this._view = { items, indexOf, tops, height, buckets, long, BUCKET, owner, maxLane, rowH, triggerOf };
    this._dirtyView = false;
    return this._view;
  }

  edgesInRange(i0, i1) {
    const view = this.view();
    const seen = new Set();
    const out = [];
    for (let k = Math.floor(i0 / view.BUCKET); k <= Math.floor(i1 / view.BUCKET); k++) {
      for (const e of view.buckets.get(k) || []) {
        if (seen.has(e) || e.max < i0 || e.min > i1) continue;
        seen.add(e);
        out.push(e);
      }
    }
    for (const e of view.long) if (!(e.max < i0 || e.min > i1)) out.push(e);
    return out;
  }

  // Binary search: first visible item whose bottom is below y.
  indexAtY(y) {
    const { tops, items } = this.view();
    let lo = 0, hi = tops.length - 1, ans = tops.length;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (tops[mid] + items[mid].h > y) { ans = mid; hi = mid - 1; } else lo = mid + 1;
    }
    return ans;
  }

  isFresh(id) {
    const until = this.freshUntil.get(id);
    if (!until) return false;
    if (performance.now() > until) { this.freshUntil.delete(id); return false; }
    return true;
  }

  // The map row that stands for any row: itself when it is drawn, else the latest key step of
  // its agent at or before it; when a setting hides that one too, the nearest map row above.
  mapRowOf(id, depth = 0) {
    if (!id) return '';
    const view = this.view();
    if (view.indexOf.has(id) && !isThin(this.byId.get(id))) return id;
    const node = this.byId.get(id);
    // A hidden triage check stands where the step that triggered it stands.
    if (node && node.key && this.agentRole(node.a) === 'triage' && view.triggerOf.has(id) && depth < 3) {
      return this.mapRowOf(view.triggerOf.get(id), depth + 1);
    }
    const stand = view.owner.get(id);
    if (stand && view.indexOf.has(stand)) return stand;
    const start = this.rowIndex.get(stand || id);
    if (start == null) return '';
    for (let i = start; i >= 0; i--) {
      const row = this.rows[i];
      if (view.indexOf.has(row.id) && !isThin(row)) return row.id;
    }
    const first = view.items.find((item) => !isThin(item.n));
    return first ? first.n.id : '';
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

  // Agents whose now-marker is drawn on this map row.
  currentAgents(rowId) {
    const out = [];
    const markers = this.markers();
    for (const agentId of Object.keys(markers)) {
      const marker = markers[agentId];
      if (!marker || !marker.node || !this.agentShown(agentId)) continue;
      if (this.mapRowOf(marker.node) === rowId) out.push(agentId);
    }
    return out;
  }

  hasNode(id) { return this.byId.has(id); }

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
