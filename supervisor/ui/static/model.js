// Client copy of the map. The server builds the map; this module applies its
// operations and derives what the page shows: the visible rows (filters,
// expanded groups), their positions, and the lane segments between nodes.

import { isStopped } from './fmt.js';

export const ROW_H = 44;
export const THIN_H = 30;
export const TOP = 70;            // center of the first row (prototype TOP)
export const LANE_WATCH = 40;     // prototype LANE_X.sup
export const LANE_CODER = 96;     // prototype LANE_X.coder
export const LANE_PITCH = 56;     // prototype sub-lane pitch
export const MAX_VISIBLE_LANES = 8;

export function rowHeight(node) {
  return node.h === 'ph' || node.h === 'gap' ? THIN_H : ROW_H;
}

export class MapModel {
  constructor() {
    this.listeners = new Set();
    this.filters = { subagents: true, watch: true, triage: true };
    this.expanded = new Set();
    this.reset({ epoch: '', cursor: -1, run: {}, agents: [], rows: [], edges: [], now: {}, savings: {}, marks: [] });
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
    for (const node of snapshot.rows || []) this._addRow(node, false);
    this.edges = (snapshot.edges || []).slice();
    this.now = snapshot.now || {};
    this.savings = snapshot.savings || {};
    this.marks = (snapshot.marks || []).slice();
    this.maxLane = 1;
    for (const node of this.rows) this.maxLane = Math.max(this.maxLane, node.l || 0);
    this.freshUntil = new Map();
    this._dirtyView = true;
    this.version = (this.version || 0) + 1;
  }

  _addRow(node, fresh) {
    node._v = 1;
    this.rows.push(node);
    this.byId.set(node.id, node);
    if (node.g && node.g.m) node.g.m.forEach((m, i) => { m.id = m.id || node.id + '#' + i; m.a = m.a || node.a; m.l = node.l; });
    if (fresh) this.freshUntil.set(node.id, performance.now() + 1500);
  }

  apply(ops) {
    let structural = false;
    for (const op of ops) {
      const kind = op[0];
      if (kind === 'reset') { this.reset(op[1]); structural = true; continue; }
      if (kind === 'run') { Object.assign(this.run, op[1]); continue; }
      if (kind === 'agent') {
        const prev = this.agents.get(op[1].id);
        this.agents.set(op[1].id, prev ? Object.assign(prev, op[1]) : op[1]);
        continue;
      }
      if (kind === 'row') {
        this._addRow(op[1], true);
        this.maxLane = Math.max(this.maxLane, op[1].l || 0);
        structural = true;
        continue;
      }
      if (kind === 'upd') {
        const node = this.byId.get(op[1]);
        if (!node) continue;
        const patch = op[2];
        const groupChanged = 'g' in patch;
        Object.assign(node, patch);
        if (groupChanged && node.g && node.g.m) node.g.m.forEach((m, i) => { m.id = m.id || node.id + '#' + i; m.a = m.a || node.a; m.l = node.l; });
        node._v = (node._v || 0) + 1;
        if (groupChanged && this.expanded.has(node.id)) structural = true;
        if ('l' in patch) { this.maxLane = Math.max(this.maxLane, node.l || 0); structural = true; }
        continue;
      }
      if (kind === 'edge') { this.edges.push(op[1]); structural = true; continue; }
      if (kind === 'now') { this.now = op[1]; continue; }
      if (kind === 'savings') { this.savings = op[1]; continue; }
      if (kind === 'mark') { this.marks.push(op[1]); continue; }
    }
    if (structural) this._dirtyView = true;
    this.version += 1;
    this.emit({ structural });
  }

  setFilter(name, value) {
    this.filters[name] = value;
    this._dirtyView = true;
    this.version += 1;
    this.emit({ structural: true });
  }

  toggleGroup(id) {
    if (this.expanded.has(id)) this.expanded.delete(id); else this.expanded.add(id);
    this._dirtyView = true;
    this.version += 1;
    this.emit({ structural: true });
  }

  agentRole(id) { const agent = this.agents.get(id); return agent ? agent.role : ''; }

  visible(node) {
    // Dividers, phase headers and time gaps belong to the whole run, not to a lane.
    if (node.h === 'div' || node.h === 'ph' || node.h === 'gap') return true;
    const role = this.agentRole(node.a);
    if (!this.filters.subagents && role === 'subagent') return false;
    if (!this.filters.watch && node.l === 0) return false;
    if (!this.filters.triage && role === 'triage') return false;
    return true;
  }

  // Compact lanes for narrow screens: labels keep most of the row.
  setCompact(compact) {
    if (this.compact === compact) return false;
    this.compact = compact;
    return true;
  }

  laneX(lane) {
    if (this.compact) return !lane ? 18 : 46 + (lane - 1) * 26;
    if (!lane) return LANE_WATCH;
    return LANE_CODER + (lane - 1) * LANE_PITCH;
  }

  textX() {
    const lanes = Math.min(Math.max(this.maxLane, 1), MAX_VISIBLE_LANES + 1);
    if (this.compact) return Math.max(this.laneX(lanes) + 22, 84);
    return Math.max(this.laneX(lanes) + 40, 192);
  }

  // Visible rows with positions; recomputed only when the structure changed.
  view() {
    if (!this._dirtyView && this._view) return this._view;
    const items = [];
    const indexOf = new Map();
    const tops = [];
    let y = TOP - ROW_H / 2;
    let previousVisibleThin = false;
    for (const node of this.rows) {
      if (!this.visible(node)) continue;
      const thin = node.h === 'ph' || node.h === 'gap';
      if (thin && previousVisibleThin) {
        // Never show two thin rows of a kind in a row (filters can make them adjacent):
        // the later one wins, so an emptied phase gives way to the next phase.
        const last = items[items.length - 1];
        if (last && last.n.h === node.h) { items.pop(); tops.pop(); indexOf.delete(last.n.id); y -= last.h; }
      }
      previousVisibleThin = thin;
      const h = rowHeight(node);
      indexOf.set(node.id, items.length);
      items.push({ n: node, y, h, member: false });
      tops.push(y);
      y += h;
      if (node.g && node.g.m && this.expanded.has(node.id)) {
        for (const member of node.g.m) {
          indexOf.set(member.id, items.length);
          items.push({ n: member, y, h: ROW_H, member: true, parent: node });
          tops.push(y);
          y += ROW_H;
        }
      }
    }
    const height = y + 40;
    // Lane segments: consecutive visible nodes of the same agent.
    const lanes = [];
    const lastOfAgent = new Map();
    for (let i = 0; i < items.length; i++) {
      const node = items[i].n;
      if (node.h === 'ph' || node.h === 'gap' || node.h === 'div' || !node.a || node.l === 0) continue;
      if (node.k === 'task' && node.a === 'task') { lastOfAgent.set('coder', i); continue; }
      const key = node.a === 'bello' ? 'coder' : node.a;
      const prev = lastOfAgent.get(key);
      if (prev != null && items[prev].n.l === node.l) {
        // The line leaving a node carries that node's context, so it thins right after an NNFC compression.
        // Into an NNFC node without an earlier value, use the default width, not the after value.
        const cx = items[prev].n.cx != null ? items[prev].n.cx : (node.k === 'nnfc' ? null : node.cx);
        lanes.push({ from: prev, to: i, agent: key, wait: !!items[prev].n.w, cx });
      }
      lastOfAgent.set(key, i);
    }
    // Explicit edges mapped onto visible rows; members of collapsed groups map to the group.
    const edges = [];
    for (const edge of this.edges) {
      let from = indexOf.get(edge.f), to = indexOf.get(edge.to);
      if (from == null && edge.fg) from = indexOf.get(edge.fg);
      if (to == null && edge.tg) to = indexOf.get(edge.tg);
      if (from == null || to == null || from === to) continue;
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
    this._view = { items, indexOf, tops, height, buckets, long, BUCKET };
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

  // Now-markers as drawn. With the controller gone and the run not ended, one marker
  // shows where the run stopped (the coder's last step) instead of agents that look active.
  markers() {
    if (!isStopped(this.run)) return this.now;
    const id = ['revision', 'coder'].find((a) => this.now[a] && this.now[a].node) ||
      Object.keys(this.now).filter((a) => this.now[a] && this.byId.has(this.now[a].node))
        .sort((a, b) => this.rows.indexOf(this.byId.get(this.now[b].node)) - this.rows.indexOf(this.byId.get(this.now[a].node)))[0];
    return id ? { [id]: { node: this.now[id].node, waiting: false, stopped: true } } : {};
  }

  hasNode(id) {
    if (this.byId.has(id)) return true;
    const hash = id.indexOf('#');
    const parent = hash > 0 ? this.byId.get(id.slice(0, hash)) : null;
    return !!(parent && parent.g && parent.g.m && parent.g.m.some((m) => m.id === id));
  }

  // The agent's latest step in the tree (its group row when the step is grouped).
  lastNodeOf(agentId) {
    for (let i = this.rows.length - 1; i >= 0; i--) {
      const node = this.rows[i];
      if (node.a === agentId && node.h !== 'ph' && node.h !== 'gap') return node.id;
    }
    return null;
  }

  currentAgents(nodeId) {
    const out = [];
    const markers = this.markers();
    for (const agentId of Object.keys(markers)) if (markers[agentId] && markers[agentId].node === nodeId) out.push(agentId);
    return out;
  }
}
