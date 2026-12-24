// Where the mascot may go on the tree (treejumper.js). Along the upper edge of the trunk and of the helpers' branches,
// which lie level, it runs; on the limbs of the checks it jumps from step to step, and where the next one is far, by the
// wood between them; from one part of the tree to another it is a jump. No DOM.
//
// A place is one of
//   { on: 'wood', way, x }   on the upper edge of the trunk (way '') or of a branch (its key), at x in the tree's px
//   { on: 'step', id }       on top of a step: on the limb of a check, and at the end of the run
//   { on: 'limb', key, i }   on the middle line of a check's limb
// and `spot` says where that is on the page.

import { clamp } from './treemath.js';
import { axisAt, coreAt } from './treeform.js';
import { Knots } from './treeknots.js';
import { branchY, runOf } from './treeloop.js';

const TRUNK_W = 34, BRANCH_W = 10;     // half the width of the wood the knots lie in (as treestage.js draws it)
const LEVEL = 0.78;                    // a branch lies flatter than about 30 degrees from this part of its way out on
const FAR = 80, HOP = 58;              // px: steps of a limb further apart than this have landings between them, so far apart
const DOOR = { up: [-22, 34], down: [-10, 26] };   // where it leaves the trunk for a limb: beside its foot, coming from the left or from the right
const BEFORE = 74;                     // px from the end of the run to where it jumps on to it

export class Ways {
  constructor(geo) {
    this.geo = geo; this.tree = geo.tree;
    this.nodes = new Map(geo.nodes.map((n) => [n.id, n]));
    this.limbs = new Map(this.tree.limbs.map((L) => [L.key, L]));
    this.woods = new Map(); this.at = new Map();
    this.height = null;                // (a branch, x) → its middle there, while it bends to another place (treestage.js)
    this.snow = null;                  // (a way, x, its edge there) → how high over it the snow is that it runs on (treewinter.js)
  }

  limbOf(n) { return n.limb ? this.tree.limbOf.get(n.limb) || null : null; }

  // The wood it runs on: where its middle is, how thick it is, how it swells around the steps, and from where to where it goes.
  wood(way) {
    let w = this.woods.get(way);
    if (w) return w;
    const { tree } = this, L = way ? this.limbs.get(way) : null, open = (list) => list.map((q) => ({ ...q, open: 1 }));
    if (!way) {
      const last = tree.nodes.reduce((x, n) => (n.limb || n.step.kind === 'end' ? x : Math.max(x, n.x)), 0);
      w = { y: axisAt, half: (x) => coreAt(x) - 1.5, knots: new Knots(open(tree.knots.filter((q) => !tree.end || q.id !== tree.end.id)), TRUNK_W), from: 16, to: tree.end ? Math.max(last, tree.end.x - BEFORE) : (tree.tip || last + 20) - 14 };
    } else if (L && L.form === 'loop') {
      const { q } = L, run = runOf(q), y = (x) => (this.height ? this.height(L, x) : branchY(q, x));
      w = { y, half: (x) => BRANCH_W * Math.hypot(1, (y(x + 2) - y(x - 2)) / 4) - 0.5, knots: new Knots(open(L.knots), BRANCH_W), from: q.u0 + run * LEVEL, to: q.u1 != null ? q.u1 - run * LEVEL : L.tip - 12 };
      if (w.to < w.from + 8) w.from = w.to = (w.from + w.to) / 2;
    } else return null;
    this.woods.set(way, w);
    return w;
  }
  // Its upper edge at x, around the steps; and that with the snow on it.
  top(way, x) { const y = this.edge(way, x); return this.snow ? y - this.snow(way, x, y) : y; }
  edge(way, x) {
    const w = this.wood(way) || this.wood(''), y = w.y(x) - w.half(x);
    w.knots.at(x, y);
    return w.knots.py;
  }

  spot(p) {
    const { k, y0 } = this.geo;
    if (p.on === 'wood') return [p.x * k, y0 + this.top(p.way, p.x) * k];
    if (p.on === 'step') { const n = this.nodes.get(p.id); return n ? [n.x, n.y - n.r] : null; }
    const L = this.limbs.get(p.key), q = L && L.line[Math.min(p.i, L.line.length - 1)];
    return q ? [q[0] * k, y0 + q[1] * k] : null;
  }
  holds(p) { return p.on === 'step' ? this.nodes.has(p.id) : p.on === 'limb' ? this.limbs.has(p.key) : !p.way || !!this.wood(p.way); }

  // Where it stands at a step: above it on the edge of the wood where that lies level, else on the step itself.
  stand(id) {
    const n = this.nodes.get(id), L = n && this.limbOf(n);
    if (!n) return null;
    if (n.step.kind === 'end' || (L && L.form !== 'loop')) return { on: 'step', id };
    return { on: 'wood', way: L ? L.key : '', x: n.x / this.geo.k };
  }

  // The part of the tree a place is on: '' the trunk, 'end', or the key of a limb or a branch.
  partOf(p) {
    if (p.on === 'wood') return p.way;
    if (p.on === 'limb') return p.key;
    const n = this.nodes.get(p.id), L = n && this.limbOf(n);
    return L ? L.key : 'end';
  }
  // How far along its limb a place is.
  along(p) {
    if (p.on === 'limb') return p.i;
    let i = this.at.get(p.id);
    if (i != null) return i;
    const n = this.nodes.get(p.id), L = this.limbOf(n), k = this.geo.k, x = n.x / k, y = (n.y - this.geo.y0) / k;
    let near = Infinity;
    L.line.forEach((q, j) => { const d = Math.hypot(q[0] - x, q[1] - y); if (d < near) { near = d; i = j; } });
    this.at.set(p.id, i);
    return i;
  }

  // ---- ways ---------------------------------------------------------------------------------------------------------------
  // From a place to another, as moves: { run: x, way } along the edge of a piece of wood, { jump: a place }. `direct`: with as
  // few landings as it can.
  route(from, to, direct = false) {
    const a = this.partOf(from), b = this.partOf(to), out = [], jump = (p, h) => out.push({ jump: p, h }), run = (way, x) => out.push({ run: x, way }), k = this.geo.k;
    const flat = (key) => !key || (this.limbs.has(key) && this.limbs.get(key).form === 'loop'), xOf = (p) => (p.on === 'wood' ? p.x : this.spot(p)[0] / k), trunk = this.wood('');
    if (a === b) {
      if (flat(a)) run(a, to.x);
      else { if (!direct) this.stairs(a, from, to).forEach((p) => jump(p)); jump(to); }
      return out;
    }
    const goal = xOf(to), start = xOf(from);
    if (direct && Math.hypot(...this.spot(from).map((v, i) => v - this.spot(to)[i])) < 430) { jump(to); return out; }
    if (a && b && flat(a) && flat(b) && a !== 'end' && b !== 'end' && this.limbs.get(a).side === this.limbs.get(b).side) {   // from a branch over to the one beside it
      const w = this.wood(b), x = clamp(start + clamp(goal - start, -70, 70), w.from, w.to);
      jump({ on: 'wood', way: b, x }); run(b, to.x);
      return out;
    }
    const A = this.limbs.get(a), B = this.limbs.get(b);
    if (A && B && B.before === A) {                             // from a limb on along the one that goes on from its last step
      if (!direct) [...this.stairs(a, from, { on: 'limb', key: a, i: A.iEnd }), ...this.stairs(b, null, to)].forEach((p) => jump(p));
      jump(to);
      return out;
    }
    // down to the trunk
    let x = start;
    if (a === 'end') { x = trunk.to; jump({ on: 'wood', way: '', x }); }
    else if (a && flat(a)) { x = clamp(start + clamp(goal - start, -60, 60), trunk.from, trunk.to); jump({ on: 'wood', way: '', x }); }
    else if (a) {
      if (!direct) this.stairs(a, from, null).forEach((p) => jump(p));
      x = clamp(this.door(a, goal - start), trunk.from, trunk.to);
      jump({ on: 'wood', way: '', x });
    }
    // along it, and up again
    const go = (u) => { u = clamp(u, trunk.from, trunk.to); if (Math.abs(u - x) > 2) run('', u); x = u; };
    if (!b) go(to.x);
    else if (b === 'end') { go(this.tree.end.x - BEFORE); jump(to, 26); }
    else if (flat(b)) {
      const w = this.wood(b), up = clamp(x, w.from - 44, w.to + 44);
      go(direct ? clamp(goal + (x < goal ? -90 : 90), Math.min(up, goal), Math.max(up, goal)) : up);
      const land = clamp(x + clamp(goal - x, -76, 76), w.from, w.to);
      jump({ on: 'wood', way: b, x: land });
      if (Math.abs(land - to.x) > 2) run(b, to.x);
    } else {
      go(this.door(b, x - goal));
      if (!direct) this.stairs(b, null, to).forEach((p) => jump(p));
      jump(to);
    }
    return out;
  }

  // Beside the foot of a limb, on the side it comes from or goes to (`way` < 0: the left). One that goes on from another limb
  // has no foot on the trunk: it is left at its end.
  door(key, way) { const L = this.limbs.get(key); return L.before && way >= 0 ? L.end[0] + 58 : L.x + (L.side < 0 ? DOOR.up : DOOR.down)[way < 0 ? 0 : 1]; }

  // The landings on a limb between two places on it (null: the trunk): its steps, and the wood where they are far apart.
  stairs(key, from, to) {
    const L = this.limbs.get(key), k = this.geo.k, at = (i) => L.line[Math.min(i, L.line.length - 1)], out = [];
    const foot = Math.max(1, L.line.findIndex((p) => Math.abs(p[1] - axisAt(p[0])) > coreAt(p[0]) + 2)), i0 = from ? this.along(from) : foot, i1 = to ? this.along(to) : L.before ? L.iEnd : foot, sign = i1 > i0 ? 1 : -1;
    const steps = [...L.marks, ...(L.node && !L.marks.includes(L.node) ? [L.node] : [])].filter((n) => this.nodes.has(n.id)).map((n) => ({ on: 'step', id: n.id })).map((p) => [this.along(p), p])
      .filter(([i, p]) => (i - i0) * sign > 0 && (i1 - i) * sign > 0 && !(to && p.id === to.id) && !(from && p.id === from.id)).sort((p, q) => (p[0] - q[0]) * sign);
    let last = i0;
    for (const [i, p] of [...steps, [i1, null]]) {
      const far = Math.hypot(at(i)[0] - at(last)[0], at(i)[1] - at(last)[1]) * k, n = far > FAR ? Math.ceil(far / HOP) - 1 : 0;
      for (let j = 1; j <= n; j++) out.push({ on: 'limb', key, i: Math.round(last + ((i - last) * j) / (n + 1)) });
      if (p) out.push(p);
      last = i;
    }
    return out;
  }
}
