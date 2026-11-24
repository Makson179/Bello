// The mascot: a tiny Bello, the pixel brain of the intro, lives on the graph. It is the supervisor: it goes to the
// step Bello deals with (the task, a ready-for-review step, each review's verdict, the findings handed to the coder,
// a wake-up, a decision, the end), walking along the rows' lines, climbing the connectors to rows above and sliding
// down them to rows below. There it hops onto the step and sits: it looks or reads, then naps. With nothing to do
// for a while in a run that goes on, it takes a few short walks to either side of its step, looks at a step, and
// goes back to nap.
//
// Its place is tied to the graph: the piece of line it is on (between two places named by the row's agent and a
// step) and how far along it, each place read from the graph's own offsets every frame, so when the layout changes
// it goes along in the same glide. A trip starts only when the graph is at rest, and only to the newest step;
// what comes meanwhile is taken at the next corner, never by turning round mid-way.
//
// Cost: it moves only inside motion.js's one frame loop, and only while it walks; sitting, pausing and napping are
// still poses that ask for no frame (one timeout at a time changes the pose). A hidden page, the system's
// reduce-motion setting or the tests' switch put it where it is going at once. Hidden with the "Show the mascot"
// setting, it does nothing at all.

import { el } from './fmt.js';
import { run, still, stop } from './motion.js';

const SVGNS = 'http://www.w3.org/2000/svg';

// ---- the sprite: a pixel map in units, the feet's bottom at row 13 ------------------------------------------
const COLORS = { a: '#D2FAFD', b: '#86E6EF', c: '#3EC2D2', e: '#0A2328', o: '#06191D', w: '#A9EEF4', l: '#CFF6FA', p: '#EEF7F8', q: '#7A9197', z: '#9FDDE6', g: '#E8FDFF',
  r: '#E5483F', s: '#B5302B', h: '#F6F8F9' };

// The New Year's hat: worn from November 15 to January 15 by the viewer's own date, both days included.
export const HAT_SEASON = Object.freeze({ from: [11, 15], to: [1, 15] });
export function hatSeason(date = new Date()) {
  const v = (date.getMonth() + 1) * 100 + date.getDate();
  const a = HAT_SEASON.from[0] * 100 + HAT_SEASON.from[1], b = HAT_SEASON.to[0] * 100 + HAT_SEASON.to[1];
  return a <= b ? v >= a && v <= b : v >= a || v <= b;
}
// red with a white brim and a white pompom, its tip bent to one side; it sits on the head's top (row dy - 1 up)
const HAT = [
  ...[2, 3, 4, 5, 6, 7, 8, 9, 10].map((x) => [x, -1, 'h']),
  ...[3, 4, 5, 6, 7, 8].map((x) => [x, -2, 'r']), [9, -2, 's'],
  ...[4, 5, 6, 7].map((x) => [x, -3, 'r']), [8, -3, 's'],
  ...[5, 6, 7].map((x) => [x, -4, 'r']), [8, -4, 's'],
  [7, -5, 'r'], [8, -5, 's'],
  [9, -6, 'h'], [10, -6, 'h'], [9, -5, 'h'], [10, -5, 'h'],
];
const HAT_ROWS = 6;
const MASK = ['...xxx.xxx...', '.xxxxx.xxxxx.', '.xxxxxxxxxxx.', 'xxxxxxxxxxxxx', 'xxxxxxxxxxxxx', 'xxxxxxxxxxxxx', 'xxxxxxxxxxxxx', 'xxxxxxxxxxxxx', 'xxxxxxxxxxxxx', '.xxxxxxxxxxx.'];

function body(px, dy, eyes) {
  for (let y = 0; y < MASK.length; y++) {
    for (let x = 0; x < 13; x++) {
      if (MASK[y][x] !== 'x') continue;
      const top = y === 0 || MASK[y - 1][x] !== 'x', left = x === 0 || MASK[y][x - 1] !== 'x';
      const bottom = y === MASK.length - 1 || MASK[y + 1][x] !== 'x', right = x === 12 || MASK[y][x + 1] !== 'x';
      let c = top || left ? 'a' : bottom || right ? 'c' : 'b';
      if (x === 6 && y <= 3) c = 'c';   // the crease between the two halves
      px.push([x, y + dy, c, 1]);
    }
  }
  for (const [x, y] of eyes) px.push([x, y + dy, 'e', 1]);
  if (hatOn) for (const [x, y, c] of HAT) px.push([x, y + dy, c, 1]);  // before the arms: hands go in front of it
}
let hatOn = false;  // whether the frame being built wears the hat

const box = (x0, y0) => [[x0, y0], [x0 + 1, y0], [x0 + 2, y0], [x0, y0 + 1], [x0 + 2, y0 + 1], [x0, y0 + 2], [x0 + 1, y0 + 2], [x0 + 2, y0 + 2]];
const rect = (x0, y0, w, h) => { const out = []; for (let y = y0; y < y0 + h; y++) for (let x = x0; x < x0 + w; x++) out.push([x, y]); return out; };
const EYES = {
  open: rect(2, 4, 3, 3).concat(rect(8, 4, 3, 3)),
  side: rect(3, 4, 3, 3).concat(rect(9, 4, 3, 3)),
  down: rect(2, 5, 3, 3).concat(rect(8, 5, 3, 3)),
  up: rect(2, 3, 3, 3).concat(rect(8, 3, 3, 3)),
  shut: rect(2, 6, 3, 1).concat(rect(8, 6, 3, 1)),
  joy: [[2, 6], [3, 5], [4, 6], [8, 6], [9, 5], [10, 6]],
};
const add = (px, list, c, dy = 0, solid = 1) => { for (const [x, y] of list) px.push([x, y + dy, c, solid]); };
const mirror = (list) => list.map(([x, y]) => [12 - x, y]);

// An arm: the wire from the body's side and the hand, a small hollow square; the right one is the left mirrored.
const ARM = {
  down: { wire: [[-1, 5], [-2, 6]], hand: box(-4, 7) },
  fwd: { wire: [[-1, 5], [-2, 5]], hand: box(-5, 4) },
  back: { wire: [[-1, 6]], hand: box(-3, 7) },
  up: { wire: [[-1, 3], [-2, 2]], hand: box(-4, -1) },
  rest: { wire: [[-1, 6]], hand: box(-3, 7) },
};
function arms(px, left, right, dy = 0) {
  const L = ARM[left], R = ARM[right];
  if (L) { add(px, L.wire, 'w', dy, 0); add(px, L.hand, 'w', dy, 1); }
  if (R) { add(px, mirror(R.wire), 'w', dy, 0); add(px, mirror(R.hand), 'w', dy, 1); }
}
const LEG_L = rect(3, 10, 2, 3), LEG_R = rect(8, 10, 2, 3);
const legs = (px, l = LEG_L, r = LEG_R) => { add(px, l, 'c'); add(px, r, 'c'); };

const FRAME_FNS = {};
const FRAMES = new Map();  // 'name|hat' -> pixels
function frame(name, fn) { FRAME_FNS[name] = fn; }
function framePixels(name, hat) {
  const key = name + '|' + (hat ? 1 : 0);
  if (!FRAMES.has(key)) { const px = []; hatOn = !!hat; try { FRAME_FNS[name](px); } finally { hatOn = false; } FRAMES.set(key, px); }
  return FRAMES.get(key);
}
// walking: the legs patter, the arms swing
frame('walk0', (px) => { body(px, 0, EYES.side); legs(px, LEG_L, rect(8, 10, 2, 2)); arms(px, 'fwd', 'back'); });
frame('walk1', (px) => { body(px, 0, EYES.side); legs(px); arms(px, 'down', 'down'); });
frame('walk2', (px) => { body(px, 0, EYES.side); legs(px, rect(3, 10, 2, 2), LEG_R); arms(px, 'back', 'fwd'); });
frame('walk3', (px) => { body(px, 0, EYES.side); legs(px); arms(px, 'down', 'down'); });
// standing still, facing out: a pause, a turn
frame('stand', (px) => { body(px, 0, EYES.open); legs(px); arms(px, 'down', 'down'); });
// climbing up a pole: both hands on the pole above the head, one over the other, a knee pulled up
frame('climb0', (px) => {
  body(px, 0, EYES.up); legs(px, rect(4, 10, 2, 2), LEG_R);
  add(px, [[2, 0], [2, -1], [3, -2]], 'w', 0, 0); add(px, box(3, -5), 'w'); add(px, [[10, 0], [9, -1]], 'w', 0, 0); add(px, box(7, -3), 'w');
});
frame('climb1', (px) => {
  body(px, 0, EYES.up); legs(px, LEG_L, rect(7, 10, 2, 2));
  add(px, [[2, 0], [3, -1]], 'w', 0, 0); add(px, box(3, -3), 'w'); add(px, [[10, 0], [10, -1], [9, -2]], 'w', 0, 0); add(px, box(7, -5), 'w');
});
// sliding down: hugging the pole (hands together above), legs wrapped round it, eyes shut with joy
frame('slide', (px) => {
  body(px, 0, EYES.joy);
  add(px, [[4, 10], [5, 11], [6, 12], [8, 10], [7, 11]], 'c');
  add(px, [[2, 0], [3, -1], [4, -2], [10, 0], [9, -1], [8, -2]], 'w', 0, 0); add(px, box(5, -4), 'w');
  add(px, [[0, -4], [0, -3], [12, -4], [12, -3], [1, -6], [11, -6]], 'z', 0, 0);
});
// sitting: the body lower, the feet sticking out in front, the hands resting
const SIT = 2;
const sitLegs = (px) => add(px, rect(2, 10, 3, 1).concat(rect(8, 10, 3, 1)), 'c', SIT);
frame('sit', (px) => { body(px, SIT, EYES.open); sitLegs(px); arms(px, 'rest', 'rest', SIT); });
frame('nap', (px) => { body(px, SIT, EYES.shut); sitLegs(px); arms(px, 'rest', 'rest', SIT); });
// looking at something through a magnifier
frame('look', (px) => {
  body(px, SIT, EYES.side); sitLegs(px); arms(px, 'rest', null, SIT);
  add(px, [[13, 6], [14, 5], [14, 4]], 'w', SIT, 0);
  add(px, [[15, 0], [16, 0], [14, 1], [17, 1], [14, 2], [17, 2], [15, 3], [16, 3]], 'g', SIT, 1);
  add(px, [[15, 1], [16, 1], [15, 2], [16, 2]], 'q', SIT, 0);
});
// reading a sheet held in front
frame('read', (px) => {
  body(px, SIT, EYES.down); sitLegs(px);
  add(px, rect(3, 7, 7, 4), 'p', SIT);
  add(px, [[4, 8], [5, 8], [6, 8], [7, 8], [8, 8], [4, 9], [5, 9], [6, 9]], 'q', SIT, 0);
  add(px, box(1, 7), 'w', SIT); add(px, box(9, 7), 'w', SIT);
});
// happy: arms up and the three short lines above the head
frame('happy', (px) => {
  body(px, 0, EYES.open); legs(px); arms(px, 'up', 'up');
  // the three lines, round the hat when it wears one
  add(px, hatOn ? [[0, -3], [1, -2], [12, -3], [11, -2], [4, -8], [4, -7]] : [[2, -4], [3, -3], [6, -5], [6, -4], [10, -4], [9, -3]], 'l', 0, 0);
});
export const POSES = Object.keys(FRAME_FNS);
// The nap's z's: drawn apart from the sprite, on the side with room for them (or not at all).
const ZZ = [[13, -2], [14, -2], [15, -2], [16, -2], [17, -2], [16, -1], [15, 0], [14, 1], [13, 2], [14, 2], [15, 2], [16, 2], [17, 2],
  [19, -7], [20, -7], [21, -7], [22, -7], [21, -6], [20, -5], [19, -4], [20, -4], [21, -4], [22, -4]];

// The outline: a dark unit round every solid pixel (wires and marks stay thin), so it reads on any line.
function pixels(name, hat = false) {
  const px = framePixels(name, hat);
  const solid = new Set(px.filter((p) => p[3]).map((p) => p[0] + ',' + p[1]));
  const all = new Set(px.map((p) => p[0] + ',' + p[1]));
  const ring = new Set();
  for (const key of solid) {
    const [x, y] = key.split(',').map(Number);
    for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      const k = (x + dx) + ',' + (y + dy);
      if (!all.has(k)) ring.add(k);
    }
  }
  return [...[...ring].map((k) => { const [x, y] = k.split(',').map(Number); return [x, y, 'o', 0]; }), ...px];
}

// Pixels as SVG paths, one per color, in units (1 unit = 1 user unit).
function group(px) {
  const byColor = new Map();
  for (const [x, y, c] of px) {
    if (!byColor.has(c)) byColor.set(c, []);
    byColor.get(c).push(`M${x} ${y}h1v1h-1z`);
  }
  const g = document.createElementNS(SVGNS, 'g');
  for (const [c, parts] of byColor) {
    const path = document.createElementNS(SVGNS, 'path');
    path.setAttribute('d', parts.join(''));
    path.setAttribute('fill', COLORS[c]);
    if (c === 'o') path.setAttribute('fill-opacity', '0.85');
    g.appendChild(path);
  }
  return g;
}

// A standalone sprite (the panel): `unit` CSS pixels per pixel of the map.
export function spriteSvg(name, unit = 2, pad = 1, hat = hatSeason()) {
  const px = pixels(name, hat);
  const xs = px.map((p) => p[0]), ys = px.map((p) => p[1]);
  const x0 = Math.min(...xs) - pad, y0 = Math.min(...ys) - pad, w = Math.max(...xs) + 1 + pad - x0, h = Math.max(...ys) + 1 + pad - y0;
  const svg = document.createElementNS(SVGNS, 'svg');
  svg.setAttribute('viewBox', `${x0} ${y0} ${w} ${h}`);
  svg.setAttribute('width', String(w * unit));
  svg.setAttribute('height', String(h * unit));
  svg.setAttribute('shape-rendering', 'crispEdges');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', 'mascotSprite');
  svg.appendChild(group(px));
  return svg;
}

// ---- where it may go: the rows' lines and the connectors, a network of straight pieces tied to the graph -------
// A place is a row (its agent) and a step whose x it goes with (plus a fixed distance): wherever the graph draws
// that row and that step just now, there it is.
const q4 = (v) => Math.round(v * 4) / 4;

function network(geo) {
  const pts = new Map(), adj = new Map(), edges = new Map();
  const byId = new Map(geo.nodes.map((n) => [n.id, n]));
  const rowNodes = geo.rows.map(() => []);
  for (const n of geo.nodes) if (rowNodes[n.row]) rowNodes[n.row].push(n);
  const rowAt = (y) => geo.rows.findIndex((r) => Math.abs(r.y - y) < 0.5);
  // the step a place on a row goes with: the given one when it is drawn, else the nearest of the row (or of all)
  const refOf = (row, x, id) => {
    if (id && byId.has(id) && Math.abs(byId.get(id).x - x) < 0.5) return byId.get(id);
    let best = null;
    for (const n of rowNodes[row].length ? rowNodes[row] : geo.nodes) if (!best || Math.abs(n.x - x) < Math.abs(best.x - x)) best = n;
    return best;
  };
  const place = (row, x, id) => {
    const ref = refOf(row, x, id);
    if (!ref) return null;
    const agent = geo.rows[row].agent.id, delta = q4(x - ref.x);
    const key = agent + '|' + ref.id + '|' + delta;
    if (!pts.has(key)) { pts.set(key, { key, agent, row, ref: ref.id, delta, x: ref.x + delta, y: geo.rows[row].y }); adj.set(key, []); }
    return key;
  };
  const link = (a, b, kind, conn) => {
    if (!a || !b || a === b) return;
    const id = a < b ? a + '~' + b : b + '~' + a;
    if (edges.has(id)) return;
    const e = { id, a, b, kind, conn };
    edges.set(id, e);
    adj.get(a).push(e); adj.get(b).push(e);
  };
  const rowKeys = geo.rows.map(() => []);
  const put = (row, x, id) => { const k = place(row, x, id); if (k) rowKeys[row].push(k); return k; };
  for (const s of geo.lineSegs) { const r = rowAt(s.y); if (r >= 0) { put(r, s.x1); put(r, s.x2); } }
  const nodePt = new Map();
  for (const n of geo.nodes) if (geo.rows[n.row]) nodePt.set(n.id, put(n.row, n.x, n.id));
  const verticals = [];
  for (const c of geo.connectors) {
    if (c.vx == null) continue;
    const r0 = rowAt(c.vy0), r1 = rowAt(c.vy1);
    if (r0 < 0 || r1 < 0) continue;
    const by = c.atSource ? c.from : c.to;
    const k0 = put(r0, c.vx, by), k1 = put(r1, c.vx, by);
    const hr = rowAt(c.hy);
    if (hr >= 0) { put(hr, c.hx0, c.xf <= c.xt ? c.from : c.to); put(hr, c.hx1, c.xf <= c.xt ? c.to : c.from); }
    verticals.push([k0, k1, c.id != null ? 'c' + c.id : c.from + '>' + c.to]);
  }
  // Along a row only where a line is drawn there: the row's own pieces and the level parts of connectors. A row
  // drawn in pieces (the supervisor's, between two wake-ups) has gaps it never crosses through the air.
  const drawn = geo.rows.map(() => []);
  for (const sg of geo.lineSegs) { const r = rowAt(sg.y); if (r >= 0) drawn[r].push([Math.min(sg.x1, sg.x2), Math.max(sg.x1, sg.x2)]); }
  for (const c of geo.connectors) {
    if (c.vx == null) { const r = rowAt(c.yf); if (r >= 0) drawn[r].push([Math.min(c.xf, c.xt), Math.max(c.xf, c.xt)]); continue; }
    const hr = rowAt(c.hy);
    if (hr >= 0 && c.hx1 - c.hx0 > 0.5) drawn[hr].push([c.hx0, c.hx1]);
  }
  const spans = drawn.map((list) => {
    const out = [];
    for (const [a, b] of list.sort((p, q) => p[0] - q[0])) {
      if (out.length && a <= out[out.length - 1][1] + 1) out[out.length - 1][1] = Math.max(out[out.length - 1][1], b);
      else out.push([a, b]);
    }
    return out;
  });
  const walkable = (r, x0, x1) => spans[r].some(([a, b]) => a <= x0 + 1 && b >= x1 - 1);
  rowKeys.forEach((keys, r) => {
    const list = [...new Set(keys)].sort((p, q) => pts.get(p).x - pts.get(q).x);
    for (let i = 1; i < list.length; i++) if (walkable(r, pts.get(list[i - 1]).x, pts.get(list[i]).x)) link(list[i - 1], list[i], 'h', null);
  });
  for (const [a, b, conn] of verticals) link(a, b, 'v', conn);
  return { pts, adj, edges, nodePt, byId, spans };
}

// A small binary heap for the shortest ways.
function heap() {
  const items = [];
  return {
    get size() { return items.length; },
    push(d, k) {
      items.push([d, k]);
      for (let i = items.length - 1; i > 0;) { const p = (i - 1) >> 1; if (items[p][0] <= items[i][0]) break; [items[p], items[i]] = [items[i], items[p]]; i = p; }
    },
    pop() {
      const top = items[0], last = items.pop();
      if (items.length) {
        items[0] = last;
        for (let i = 0; ;) {
          const l = 2 * i + 1, r = l + 1;
          let m = i;
          if (l < items.length && items[l][0] < items[m][0]) m = l;
          if (r < items.length && items[r][0] < items[m][0]) m = r;
          if (m === i) break;
          [items[m], items[i]] = [items[i], items[m]]; i = m;
        }
      }
      return top;
    },
  };
}

// ---- what Bello deals with ----------------------------------------------------------------------------------
const BELLO_KINDS = new Set(['task', 'ready', 'verdict', 'escalate', 'decision', 'intervene', 'deliver', 'skip', 'finish', 'patch', 'end', 'restart', 'problem', 'user']);

// What it does on a step: its pose there and its line in the step's panel.
function activity(step, agentName) {
  const k = step.kind;
  if (k === 'verdict') {
    if (step.role === 'attack' || step.icon === 'attack') return { pose: 'read', text: 'Bello is reading the adversary’s report' };
    if (step.icon === 'funnel') return { pose: 'read', text: 'Bello is going over the checker’s findings' };
    return { pose: 'read', text: 'Bello is reading this review' };
  }
  if (k === 'end') return step.color === 'ok' ? { pose: 'happy', text: 'Bello is happy: the run is complete' } : { pose: 'look', text: 'Bello is looking at how the run ended' };
  if (k === 'ready') return { pose: 'look', text: 'Bello is checking whether the work is ready' };
  if (k === 'deliver') return { pose: 'read', text: 'Bello is handing the findings to the coder' };
  if (k === 'finish' || k === 'patch') return { pose: 'happy', text: 'Bello is wrapping up the run' };
  if (k === 'skip') return { pose: 'look', text: 'Bello is counting the reviews left' };
  if (k === 'user') return { pose: 'read', text: 'Bello is reading what you wrote' };
  if (['escalate', 'decision', 'intervene', 'restart', 'problem'].includes(k)) return { pose: 'look', text: 'Bello is looking into this' };
  if (k === 'task') return { pose: 'read', text: 'Bello is reading the task' };
  return { pose: 'look', text: agentName ? `Bello is checking on ${agentName}` : 'Bello is checking on the coder' };
}

// ---- timing and speeds (CSS px at the normal size, ms) ----------------------------------------------------------
const WALK = 62, STROLL = 34, CLIMB = 36, SLIDE = 210;   // px/s
const ACCEL = 330, BRAKE = 300, SLIDE_ACCEL = 420;         // px/s²: ~0.19 s to walking speed and back to a stop
const HOP_MS = 260, TURN_MS = 220, FADE_MS = 160, TURN_GAP = 2000;
const WANDER_AFTER = 5000, NAP_AFTER = 180000, NAP_DONE = 5000, NAP_ENDED = 6000;
const STROLL_STEPS = 4, STROLL_MIN = 40, STROLL_MAX = 170, VISIT_REACH = 340;  // px at the normal size
const STROLLS = 40;                                         // walks around one step in a quiet spell (the nap ends them anyway)
const STRIDE = 4;                                           // units of walking per frame of the walk cycle

const ease = (p) => (p <= 0 ? 0 : p >= 1 ? 1 : p * p * (3 - 2 * p));
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

class Mascot {
  constructor(graph) {
    this.graph = graph;
    this.show = true;
    this.hat = hatSeason(new Date());
    this.root = null; this.mover = null; this.zz = null; this.frames = {}; this.pose = ''; this.face = 1;
    this.geo = null; this.net = null; this.capList = [];
    this.mode = '';            // '' (not yet placed), 'sit', 'walk', 'hop', 'pause', 'fade'
    this.home = '';            // the step it sits on (or last sat on)
    this.goal = '';            // the step it goes to
    this.main = '';            // the newest step Bello deals with
    this.pending = false;      // a trip waits for the graph to come to rest
    this.pos = null;           // on a piece: {e, f, dir}
    this.v = 0; this.walked = 0; this.after = 0; this.boost = 1; this.speedOf = WALK;
    this.x = 0; this.y = 0; this.anchor = 'sit'; this.op = 1;
    this.seatAt = null;        // where on its step it sits: {dx, dy, z}
    this.hop = null; this.fade = null; this.wander = null;
    this.lastTurn = -1e9; this.lastEvent = performance.now();
    this.timer = 0; this.panel = null; this.openStep = '';
    this.last = 0; this.running = false;
    // how long it sits before a stroll, and when it naps (after the last news; on a step of a run that stands still;
    // on the end): a switch for tests, as motion.off is
    this.times = { wander: WANDER_AFTER, nap: NAP_AFTER, done: NAP_DONE, ended: NAP_ENDED };
    this.tickFn = (now) => this.tick(now);
    document.addEventListener('visibilitychange', () => { if (document.hidden) this.arrive(); });
  }

  // ---- drawing --------------------------------------------------------------------------------------------------
  // Its own small SVG over the graph's, in the graph's coordinates (it scrolls with it, under the names' column),
  // moved by a CSS transform: a step of a trip repaints only the sprite. Never in a pointer's way.
  ensure() {
    const svg = this.graph.svg;
    if (!svg || !svg.parentNode) return false;
    if (!this.root) {
      this.root = document.createElementNS(SVGNS, 'svg');
      this.root.setAttribute('class', 'mascot');
      this.root.setAttribute('id', 'mascot');
      this.root.setAttribute('aria-hidden', 'true');
      this.root.setAttribute('width', '1');
      this.root.setAttribute('height', '1');
      this.root.setAttribute('shape-rendering', 'crispEdges');
      this.mover = document.createElementNS(SVGNS, 'g');
      this.zz = group(ZZ.map(([x, y]) => [x, y, 'z', 0]));
      this.zz.setAttribute('display', 'none');
      this.mover.appendChild(this.zz);
      this.root.appendChild(this.mover);
    }
    if (this.root.previousSibling !== svg) svg.after(this.root);
    this.root.style.display = this.show ? '' : 'none';
    return true;
  }

  setPose(name, z = false) {
    if (!this.mover) return;
    if (name !== this.pose) {
      if (!this.frames[name]) { this.frames[name] = group(pixels(name, this.hat)); this.mover.insertBefore(this.frames[name], this.zz); }
      for (const [key, g] of Object.entries(this.frames)) g.setAttribute('display', key === name ? 'inline' : 'none');
      this.pose = name;
    }
    const zs = z ? 'inline' : 'none';
    if (this.zz.getAttribute('display') !== zs) this.zz.setAttribute('display', zs);
  }

  unit() { return 1.35 * clamp(this.geo ? this.geo.k : 1, 0.85, 1.25); }

  // The anchor (the feet, a hand on the pole, the seat) at the place, facing left or right.
  place() {
    if (!this.mover) return;
    const u = this.unit();
    const ay = this.anchor === 'pole' ? 8 : 13;
    const x = Math.round(this.x * 4) / 4, y = Math.round(this.y * 4) / 4;
    const flip = this.face < 0 && this.anchor !== 'pole' ? -1 : 1;
    const inner = `scale(${(u * flip).toFixed(3)} ${u.toFixed(3)}) translate(-6.5 ${-ay})`;
    if (inner !== this.inner) { this.mover.setAttribute('transform', inner); this.inner = inner; }
    const tf = `translate(${x}px, ${y}px)`;
    if (tf !== this.tf) { this.root.style.transform = tf; this.tf = tf; }
    const op = this.fade ? this.fade.op : this.mode === 'walk' || this.mode === 'hop' ? this.clearOf(this.x, this.y) : 1;
    const ops = op >= 0.995 ? '' : String(Math.round(op * 100) / 100);
    if (ops !== this.ops) { this.root.style.opacity = ops; this.ops = ops; }
  }

  // ---- the graph as drawn just now ---------------------------------------------------------------------------
  nodeX(id, now) {
    const rec = this.graph.nodeRecs.get(id);
    if (rec) return rec.n.x + (rec.dx ? rec.dx.at(now) : 0);
    const n = this.net && this.net.byId.get(id);
    return n ? n.x : 0;
  }

  rowY(pt, now) {
    const track = this.graph.tracks.get(pt.agent);
    return pt.y + (track && track.off ? track.off.at(now) : 0);
  }

  pt(key, now) { const p = this.net.pts.get(key); return { x: this.nodeX(p.ref, now) + p.delta, y: this.rowY(p, now) }; }

  nodeAt(id, now) {
    const n = this.net && this.net.byId.get(id);
    if (!n) return null;
    const key = this.net.nodePt.get(id);
    return { n, x: this.nodeX(id, now), y: key ? this.rowY(this.net.pts.get(key), now) : n.y };
  }

  // The seat on a step, where the step is drawn now.
  seat(id, now) {
    const at = this.nodeAt(id, now);
    if (!at) return null;
    if (!this.seatAt || this.seatAt.id !== id) this.seatAt = this.chooseSeat(at.n);
    return { x: at.x + this.seatAt.dx, y: at.y + this.seatAt.dy };
  }

  // ---- what it must not cover: the words, the times, the other steps -----------------------------------------
  obstacles() {
    const geo = this.geo;
    if (this.obsGeo === geo) return this.obs;
    const out = [];
    for (const c of geo.captions) out.push([c.x0 - 2, c.y0 - 2, c.x1 + 2, c.y1 + 2, c.id]);
    for (const m of geo.ruler) out.push([m.x - 24, m.y - 11, m.x + 24, m.y + 3, '']);
    if (geo.now) out.push([geo.now.x - 26, geo.now.ya - 18, geo.now.x + 26, geo.now.ya, '']);
    this.obs = out; this.obsGeo = geo;
    return out;
  }

  // How visible it may be at a place on its way: it passes behind words (fading out over a few pixels) rather
  // than over them.
  clearOf(x, y) {
    // the body below its ears against the words' own box (the obstacles' 2 px margin given back): the line under
    // words written above a step passes close under their times, and that alone does not hide it
    // on a pole its arms reach out to the sides: they count too, so no hand touches a letter
    const u = this.unit(), hw = (this.anchor === 'pole' ? 8.5 : 6) * u;
    const bx0 = x - hw + 2, bx1 = x + hw - 2, by0 = y - 11 * u + 2, by1 = y + 2;
    let op = 1;
    for (const c of this.capList) {
      if (c[0] > bx1 || c[2] < bx0 || c[1] > by1 || c[3] < by0) continue;
      // how deep it is in the words' box: gone 4 px in
      const depth = Math.min(bx1 - c[0], c[2] - bx0, by1 - c[1], c[3] - by0);
      op = Math.min(op, clamp(1 - depth / 4, 0, 1));
    }
    return op;
  }

  // A seat with room: on top of the step, else on the line just before or after it, so its words stay readable;
  // the nap's z's go to the side with room, or are left out.
  chooseSeat(n) {
    const u = this.unit(), obs = this.obstacles();
    const free = (x0, y0, x1, y1) => {
      for (const o of obs) if (o[0] < x1 && o[2] > x0 && o[1] < y1 && o[3] > y0) return false;
      for (const m of this.geo.nodes) {
        if (m.id === n.id) continue;
        if (m.x - m.r < x1 && m.x + m.r > x0 && m.y - m.r < y1 && m.y + m.r > y0) return false;
      }
      return y0 > 0;
    };
    // always on top of its step: words above the step make room for it (graph.js setLift), it never sits beside
    const pick = { dx: 0, dy: -n.r + 1 };
    const x = n.x + pick.dx, y = n.y + pick.dy;
    // the z's: up and to the side it faces (x +6.5..+16.5 units, y -20..-10 units from the seat)
    const zr = free(x + 6 * u, y - 21 * u, x + 17 * u, y - 9 * u), zl = free(x - 17 * u, y - 21 * u, x - 6 * u, y - 9 * u);
    const z = pick.dx < 0 ? (zl ? -1 : zr ? 1 : 0) : (zr ? 1 : zl ? -1 : 0);
    return { id: n.id, dx: pick.dx, dy: pick.dy, z };
  }

  // ---- the run's moments --------------------------------------------------------------------------------------
  // The step Bello deals with now: the newest of its own steps; at the end, the end mark.
  target(geo) {
    const story = this.graph.story;
    let best = null;
    for (const n of geo.nodes) {
      const s = n.step;
      if (!BELLO_KINDS.has(s.kind)) continue;
      if (!best || s.t >= best.step.t) best = n;
    }
    const end = geo.nodes.find((n) => n.step.kind === 'end');
    if (end && story && (story.ended || story.stopped)) return end.id;
    return best ? best.id : (geo.nodes[0] ? geo.nodes[0].id : '');
  }

  moving() { return !!(this.graph.handlers && this.graph.handlers.moving && this.graph.handlers.moving()); }

  ended() { const s = this.graph.story; return !!(s && (s.ended || s.stopped)); }

  // A new layout (graph.js, before its frame): the network again, the same place on it, and where to go.
  sync(now) {
    const geo = this.graph.geo;
    if (!geo || !this.ensure()) return;
    if (geo !== this.geo) {
      const had = !!this.net;
      this.geo = geo;
      this.net = network(geo);
      this.capList = this.obstacles();
      if (this.seatAt && this.net.byId.has(this.seatAt.id)) {
        const was = this.seatAt;
        this.seatAt = this.chooseSeat(this.net.byId.get(was.id));
        // words came where it sits: it hops over to the free seat rather than jumping there
        const moved = Math.abs(was.dx - this.seatAt.dx) + Math.abs(was.dy - this.seatAt.dy) > 2;
        if (moved && this.mode === 'sit' && was.id === this.home && this.show && !still() && this.x != null) {
          this.hop = { t0: performance.now(), from: null, fromXY: { x: this.x, y: this.y }, to: this.home, down: false };
          this.mode = 'hop';
          this.start();
        }
      }
      if (this.pos && had) this.remap(now);
    }
    if (!this.show) return;
    const main = this.target(geo);
    if (!main) return;
    if (!this.mode || (this.mode === 'sit' && !this.net.byId.has(this.home))) { this.main = main; this.settle(main, true); return; }
    if (main !== this.main) {
      this.main = main;
      this.lastEvent = performance.now();
      this.wake(main, now);
    } else if (this.goal && !this.net.byId.has(this.goal)) this.wake(main, now);
    // a replay paused (or a run that stopped): no more strolling, it is back on its step at once
    if (this.wander && !this.moving()) { const home = this.wander.home; this.halt(); this.settle(home, true); }
  }

  halt() {
    if (this.running) { stop(this.tickFn); this.running = false; }
    this.hop = null; this.fade = null; this.wander = null; this.pending = false;
  }

  // Something new to deal with: a stroll stops at once and it goes there when the graph has come to rest (the
  // graph's next frame says so); on its way it takes the new goal at the next corner.
  wake(id, now) {
    this.goal = id;
    this.wandered = '';
    const strolling = !!this.wander;
    this.wander = null;
    this.clearTimer();
    if (still()) { this.halt(); this.settle(id, true); return; }
    if (this.mode === 'walk') { if (strolling) this.boost = 1; this.replanAhead(now); return; }
    if (this.mode === 'pause' && this.pos) {
      // stopped at a corner to turn: plan again from the corner (a turn waits for the last one's gap)
      this.plan(now, this.pos.f === 0 ? this.pos.e.a : this.pos.e.b);
      return;
    }
    if (this.mode === 'hop' || this.mode === 'fade') return;
    this.pending = true;
    this.start();
  }

  // The graph's frame (graph.js step): what sits or stands goes along with the graph; a trip that waits starts
  // when nothing of the graph moves any more.
  graphFrame(now) {
    if (!this.mover || this.geo !== this.graph.geo || !this.show) return;
    if (!this.running) this.follow(now);
    if (this.pending && this.layoutAtRest()) { this.pending = false; this.start(); }
  }

  // No row and no step of the graph on its way, and no drawing waiting (what else moves, a fade, the now line's
  // creep, the view's scroll, takes nothing from under its feet).
  layoutAtRest() {
    const g = this.graph;
    return !g.frame && !(g.live && (g.live.rows.size || g.live.nodes.size)) && !(g.kOff && g.kOff.on);
  }

  follow(now) {
    if (this.mode === 'sit') {
      const p = this.seat(this.home, now);
      if (!p) return;
      this.x = p.x; this.y = p.y; this.anchor = 'sit';
    } else if ((this.mode === 'pause' || this.mode === 'idle') && this.pos) {
      const p = this.posAt(now); this.x = p.x; this.y = p.y;
    } else return;
    this.place();
  }

  // ---- trips --------------------------------------------------------------------------------------------------
  start() {
    if (!this.show || still()) { this.halt(); if (this.goal || this.home) this.settle(this.goal || this.home, true); return; }
    if (this.running) return;
    this.running = true; this.last = 0;
    run(this.tickFn);
  }

  posAt(now) {
    const e = this.pos.e, A = this.pt(e.a, now), B = this.pt(e.b, now), f = this.pos.f;
    return { x: A.x + (B.x - A.x) * f, y: A.y + (B.y - A.y) * f, A, B };
  }

  // The layout changed under it: the same piece, or the piece of the same row (or connector) where it stands now.
  remap(now) {
    const old = this.pos;
    const e = this.net.edges.get(old.e.id);
    if (e) {
      if (e.a !== old.e.a) { old.f = 1 - old.f; old.dir = -old.dir; }
      old.e = e;
    } else {
      const agent = old.e.a.split('|')[0];
      let best = null;
      for (const c of this.net.edges.values()) {
        if (old.e.kind === 'v' ? c.conn !== old.e.conn : c.kind !== 'h' || this.net.pts.get(c.a).agent !== agent) continue;
        const A = this.pt(c.a, now), B = this.pt(c.b, now);
        const L2 = (B.x - A.x) ** 2 + (B.y - A.y) ** 2 || 1;
        const f = clamp(((this.x - A.x) * (B.x - A.x) + (this.y - A.y) * (B.y - A.y)) / L2, 0, 1);
        const d = Math.hypot(A.x + (B.x - A.x) * f - this.x, A.y + (B.y - A.y) * f - this.y);
        if (!best || d < best.d) best = { d, e: c, f, A, B };
      }
      if (!best || best.d > 6) {
        this.pos = null;
        if (this.mode !== 'sit' && this.mode !== 'hop' && this.mode !== 'fade') this.jumpTo(this.goal || this.home || this.main);
        return;
      }
      // the same way along the row as before
      let dir = old.dir;
      if (old.e.kind === 'h') dir = Math.sign(best.B.x - best.A.x) === this.face ? 1 : -1;
      this.pos = { e: best.e, f: best.f, dir };
      if (this.wander && this.wander.e === old.e.id) { this.wander.e = best.e.id; }
    }
    if (this.mode === 'walk') this.replanAhead(now);
  }

  // The shortest way from a place to another, climbing a little dearer than walking: the list of places.
  route(from, goalKey, now) {
    if (from === goalKey) return [from];
    const net = this.net, dist = new Map([[from, 0]]), prev = new Map(), h = heap();
    h.push(0, from);
    while (h.size) {
      const [d, k] = h.pop();
      if (d > dist.get(k)) continue;
      if (k === goalKey) break;
      const P = this.pt(k, now);
      for (const e of net.adj.get(k) || []) {
        const to = e.a === k ? e.b : e.a, Q = this.pt(to, now);
        const len = Math.hypot(Q.x - P.x, Q.y - P.y);
        const w = len * (e.kind === 'v' ? (Q.y < P.y ? 1.6 : 0.8) : 1) + 0.01;
        if (d + w < (dist.has(to) ? dist.get(to) : Infinity)) { dist.set(to, d + w); prev.set(to, k); h.push(d + w, to); }
      }
    }
    if (!dist.has(goalKey)) return null;
    const way = [];
    for (let k = goalKey; k != null; k = prev.get(k)) { way.unshift(k); if (k === from) break; }
    return way[0] === from ? way : null;
  }

  // How far a way goes until it stops: its end, or (unless `full`) the first corner where it has to turn round.
  wayAfter(way, now, face, full) {
    let len = 0, sign = face;
    for (let i = 1; i < way.length; i++) {
      const P = this.pt(way[i - 1], now), Q = this.pt(way[i], now);
      const s = Math.abs(Q.x - P.x) > 0.5 && Math.abs(Q.y - P.y) < 0.5 ? Math.sign(Q.x - P.x) : 0;
      if (!full && s && sign && s !== sign) return { len, turn: true };
      if (s) sign = s;
      len += Math.hypot(Q.x - P.x, Q.y - P.y);
    }
    return { len, turn: false };
  }

  goalKey() {
    if (this.wander) return this.wander.key;
    return (this.net && this.net.nodePt.get(this.goal)) || '';
  }

  // Mid-piece, with a new goal or a new layout: how far it goes on past this piece (it never turns round on it).
  replanAhead(now) {
    if (this.mode !== 'walk' || !this.pos) return;
    const end = this.pos.dir > 0 ? this.pos.e.b : this.pos.e.a, key = this.goalKey();
    const way = key ? this.route(end, key, now) : null;
    if (!way) { this.after = 0; return; }
    const P = this.posAt(now), E = this.pt(end, now);
    const s = this.pos.e.kind === 'h' ? Math.sign(E.x - P.x) || this.face : this.face;
    const w = this.wayAfter(way, now, s);
    this.after = w.turn ? 0 : w.len;
    // a new goal far away: the trip's speed is set again for the whole way from here
    if (!this.wander) this.speedFor(now, end, key);
  }

  // Stops to turn first when the next piece leads back; never two turns within TURN_GAP.
  turnOrGo(now, s) {
    if (s && s !== this.face) {
      this.turnTo = s;
      this.mode = 'pause';
      this.pauseUntil = Math.max(now + TURN_MS, this.lastTurn + TURN_GAP);
      this.v = 0;
      const P = this.posAt(now);
      this.x = P.x; this.y = P.y; this.anchor = 'walk';
      this.setPose('stand');
      this.place();
      return;
    }
    this.mode = 'walk';
  }

  // At a place (a corner, or the foot of a step): the next piece toward the goal.
  plan(now, key) {
    const goal = this.goalKey();
    if (!goal) { this.jumpTo(this.goal || this.main); return; }
    if (key === goal) { this.arriveAt(now, key); return; }
    // the goal moved far away (or out of view) while it walked: at this corner it fades over instead
    if (!this.wander && this.tooFar(now, goal)) { this.jumpTo(this.goal); return; }
    const way = this.route(key, goal, now);
    if (!way || way.length < 2) { this.jumpTo(this.goal || this.main); return; }
    const e = this.net.edges.get(way[0] < way[1] ? way[0] + '~' + way[1] : way[1] + '~' + way[0]);
    if (!e) { this.jumpTo(this.goal || this.main); return; }
    const P = this.pt(way[0], now), Q = this.pt(way[1], now);
    const s = e.kind === 'h' ? Math.sign(Q.x - P.x) : 0;
    this.pos = { e, f: e.a === way[0] ? 0 : 1, dir: e.a === way[0] ? 1 : -1 };
    const w = this.wayAfter(way.slice(1), now, s || this.face);
    this.after = w.turn ? 0 : w.len;
    this.turnOrGo(now, s);
  }

  // At the goal's place on the line: a small hop onto the step; on a stroll, the last bit of line to its spot.
  arriveAt(now, key) {
    const w = this.wander;
    if (w) {
      const e = this.net.edges.get(w.e);
      if (!e || (e.a !== key && e.b !== key)) { this.stand(now); return; }
      this.pos = { e, f: e.a === key ? 0 : 1, dir: e.a === key ? 1 : -1 };
      this.after = 0;
      const P = this.pt(key, now), Q = this.pt(e.a === key ? e.b : e.a, now);
      this.turnOrGo(now, Math.sign(Q.x - P.x));
      return;
    }
    const id = this.goal, at = this.net.nodePt.get(id);
    if (!at) { this.jumpTo(id); return; }
    this.lift(id);
    this.hop = { t0: now, from: at, to: id, down: false };
    this.mode = 'hop';
  }

  // A trip begins: down from its seat with a small hop, or on from where it stands, the shorter way.
  setOff(now) {
    const key = this.goalKey();
    if (!key) { this.halt(); if (this.home) this.settle(this.home, true); return; }
    this.clearTimer();
    if (!this.wander && this.tooFar(now, key)) { this.jumpTo(this.goal); return; }
    if (this.mode === 'sit') {
      const from = this.net.nodePt.get(this.home);
      if (!from) { this.jumpTo(this.goal); return; }
      this.speedFor(now, from, key);
      this.hop = { t0: now, from: { x: this.x, y: this.y }, to: from, down: true };
      this.mode = 'hop';
      this.home = '';
      // a stroll comes back: the words stay where they made room; a trip elsewhere lets them back down
      if (!this.wander) this.lift('');
      this.refreshPanel();
      return;
    }
    if (!this.pos) { this.jumpTo(this.goal || this.main); return; }
    const pos = this.pos, P = this.posAt(now), L = Math.hypot(P.B.x - P.A.x, P.B.y - P.A.y);
    if (this.wander && this.wander.e === pos.e.id) {
      pos.dir = this.wander.f > pos.f ? 1 : -1;
    } else {
      const toB = this.route(pos.e.b, key, now), toA = this.route(pos.e.a, key, now);
      const lenOf = (way) => (way ? this.wayAfter(way, now, 0, true).len : Infinity);
      pos.dir = (1 - pos.f) * L + lenOf(toB) <= pos.f * L + lenOf(toA) ? 1 : -1;
    }
    this.speedFor(now, pos.dir > 0 ? pos.e.b : pos.e.a, key);
    this.mode = 'walk';
    this.v = 0;
    this.replanAhead(now);
    if (this.wander && this.wander.e === pos.e.id) this.after = 0;
    const E = pos.dir > 0 ? P.B : P.A;
    this.turnOrGo(now, pos.e.kind === 'h' ? Math.sign(E.x - P.x) : 0);
  }

  // The speed for this trip: walking, sped up so that a long way takes a few seconds (fewer in a fast replay).
  speedFor(now, from, key) {
    const way = this.route(from, key, now);
    const len = way ? this.wayAfter(way, now, 0, true).len : 0;
    const speed = Math.max(1, this.graph.speed ? this.graph.speed() : 1);
    const cap = Math.max(1.4, Math.min(5, 6 / Math.sqrt(speed)));
    this.boost = this.wander ? 1 : clamp(len / WALK / cap, 1, 5);
  }

  // Off screen, or a very long way: a short fade out and in instead of a walk.
  tooFar(now, key) {
    const box = this.graph.scroll, headW = this.graph.headWidth ? this.graph.headWidth() : 0;
    const x0 = box.scrollLeft - 40, x1 = box.scrollLeft + box.clientWidth - headW + 40;
    const y0 = box.scrollTop - 40, y1 = box.scrollTop + box.clientHeight + 40;
    const G = this.pt(key, now);
    const inView = (x, y) => x > x0 && x < x1 && y > y0 && y < y1;
    if (!inView(this.x, this.y) || !inView(G.x, G.y)) return true;
    return Math.hypot(G.x - this.x, G.y - this.y) > Math.max(900, 1.6 * box.clientWidth);
  }

  jumpTo(id) {
    if (!id) return;
    if (still() || !this.root) { this.halt(); this.settle(id, true); return; }
    this.fade = { t0: performance.now(), id, op: 1, half: false };
    this.hop = null; this.wander = null;
    this.mode = 'fade';
    if (!this.running) this.start();
  }

  // The motion loop's frame: one step of whatever it is doing.
  tick(now) {
    if (still() || !this.show) { this.running = false; this.arrive(); return false; }
    const dt = this.last ? Math.min(50, now - this.last) / 1000 : 1 / 60;
    this.last = now;
    if (this.mode === 'sit' || this.mode === 'idle') {
      const off = this.wander ? !!this.wander.key : this.goal && this.goal !== this.home;
      if (!off) { this.running = false; return false; }
      // a trip starts only when the graph is at rest
      if (!this.wander && !this.layoutAtRest()) { this.pending = true; this.follow(now); return true; }
      this.pending = false;
      this.setOff(now);
      if (this.mode === 'fade' || this.mode === 'hop' || this.mode === 'pause') return true;
    }
    if (this.mode === 'fade') return this.fadeStep(now);
    if (this.mode === 'pause') {
      if (now < this.pauseUntil) { this.follow(now); return true; }
      if (this.turnTo) { this.face = this.turnTo; this.lastTurn = now; this.turnTo = 0; }
      this.mode = 'walk'; this.v = 0;
    }
    if (this.mode === 'hop') return this.hopStep(now);
    if (this.mode === 'walk') return this.walkStep(now, dt);
    this.running = false;
    return false;
  }

  fadeStep(now) {
    const f = this.fade, p = (now - f.t0) / FADE_MS;
    if (!f.half) {
      if (p < 1) f.op = 1 - ease(p);
      else {
        f.half = true; f.t0 = now; f.op = 0;
        this.pos = null; this.home = f.id; this.goal = f.id;
        const n = this.net.byId.get(f.id);
        if (n) { this.seatAt = this.chooseSeat(n); this.setPose(activity(n.step).pose); }
        this.anchor = 'sit';
      }
    } else if (p < 1) f.op = ease(p);
    else { this.fade = null; this.running = false; this.settle(f.id, false); return false; }
    if (f.half) { const s = this.seat(f.id, now); if (s) { this.x = s.x; this.y = s.y; } }
    this.place();
    return true;
  }

  hopStep(now) {
    const h = this.hop, u = this.unit(), p = clamp((now - h.t0) / HOP_MS, 0, 1), e = ease(p);
    let A, B;
    if (h.down) { A = h.from; B = this.pt(h.to, now); } else { A = h.fromXY || this.pt(h.from, now); B = this.seat(h.to, now) || A; }
    this.x = A.x + (B.x - A.x) * e;
    this.y = A.y + (B.y - A.y) * e - Math.sin(Math.PI * p) * 5 * u;
    this.anchor = 'walk';
    if (Math.abs(B.x - A.x) > 1.5) this.face = B.x > A.x ? 1 : -1;
    this.setPose(p < 0.5 ? 'walk1' : 'stand');
    this.place();
    if (p < 1) return true;
    this.hop = null;
    if (h.down) {
      this.mode = 'walk'; this.v = 0;
      this.plan(now, h.to);
      return this.mode !== 'sit' && this.mode !== 'idle';
    }
    // on the step: what came meanwhile is the next trip
    const next = this.goal;
    this.settle(h.to, false);
    if (next && next !== h.to && this.net.byId.has(next)) { this.goal = next; this.clearTimer(); return true; }
    this.running = false;
    return false;
  }

  walkStep(now, dt) {
    const u = this.unit() / 1.35;
    let left = dt;
    for (let guard = 0; left > 0 && guard < 12 && this.mode === 'walk'; guard++) {
      const pos = this.pos;
      if (!pos) { this.jumpTo(this.goal || this.main); return true; }
      const P = this.posAt(now), A = P.A, B = P.B, len = Math.hypot(B.x - A.x, B.y - A.y) || 0.001;
      const onGoal = !!this.wander && this.wander.e === pos.e.id && !this.wander.key2;
      const endF = onGoal ? this.wander.f : pos.dir > 0 ? 1 : 0;
      const here = Math.abs(endF - pos.f) * len;
      const vertical = pos.e.kind === 'v', up = vertical && (pos.dir > 0 ? B.y < A.y : A.y < B.y);
      const kind = vertical ? (up ? CLIMB : SLIDE) : this.wander ? STROLL : WALK;
      const vmax = kind * u * (vertical && !up ? Math.sqrt(this.boost) : this.boost);
      const rem = here + (onGoal ? 0 : this.after);
      const vt = Math.min(vmax, Math.sqrt(2 * BRAKE * u * this.boost * Math.max(0, rem)) + 4 * u);
      const acc = (vertical && !up ? SLIDE_ACCEL : ACCEL) * u * Math.sqrt(this.boost);
      this.v = this.v < vt ? Math.min(vt, this.v + acc * left) : Math.max(vt, this.v - 4 * acc * left);
      const go = this.v * left;
      if (go < here) {
        pos.f += Math.sign(endF - pos.f) * go / len;
        this.walked += go;
        left = 0;
      } else {
        this.walked += here;
        left -= this.v > 0 ? here / this.v : left;
        pos.f = endF;
        if (onGoal) { this.stand(now); break; }
        this.plan(now, pos.dir > 0 ? pos.e.b : pos.e.a);
        if (this.mode !== 'walk') break;
        continue;
      }
      const Q = this.posAt(now);
      this.x = Q.x; this.y = Q.y;
      if (vertical) {
        this.anchor = 'pole';
        this.setPose(up ? (Math.floor(this.walked / (5 * this.unit())) % 2 ? 'climb1' : 'climb0') : 'slide');
      } else {
        this.anchor = 'walk';
        const s = Math.sign(Q.B.x - Q.A.x) * (pos.dir > 0 ? 1 : -1);
        if (s) this.face = s;
        this.setPose('walk' + (Math.floor(this.walked / (STRIDE * this.unit())) % 4));
      }
    }
    if (this.mode === 'walk') this.place();
    if (this.mode === 'sit' || this.mode === 'idle') { this.running = false; return false; }
    return true;
  }

  // Everything at once where it is going (a hidden page, less motion, the switch).
  arrive() {
    const id = this.goal || this.home || this.main;
    this.halt();
    if (id && this.net && this.net.byId.has(id)) this.settle(id, true);
  }

  // Sitting on a step: what it does there; in a run that goes on, later a few short walks, then a nap.
  // Its step's words make room above it while it is there (or on its way onto it); none when it is away.
  lift(id, instant = false) {
    if (this.graph.setLift) this.graph.setLift(this.show ? id : '', id ? this.height() : 0, instant);
  }

  // How tall it stands on a step, hat and all.
  height() { return (13 + (this.hat ? HAT_ROWS : 0)) * this.unit(); }

  settle(id, instant) {
    const first = !this.placed;
    this.placed = true;
    this.mode = 'sit'; this.home = id; this.goal = id; this.pos = null; this.hop = null; this.fade = null; this.v = 0;
    this.lift(id, first || instant);  // placed at once (first, after a fade, on a still page): its room is made at once too
    const n = this.net ? this.net.byId.get(id) : null;
    if (n) this.seatAt = this.chooseSeat(n);
    const p = this.seat(id, performance.now());
    if (p) { this.x = p.x; this.y = p.y; }
    if (this.seatAt && this.seatAt.dx) this.face = this.seatAt.dx < 0 ? 1 : -1;
    this.anchor = 'sit';
    const ended = this.ended();
    const asleep = instant && ended && !(n && n.step.kind === 'end');
    if (this.mover) { if (asleep) this.nap(); else { this.setPose(n ? activity(n.step).pose : 'sit'); this.place(); } }
    this.clearTimer();
    if (!asleep) this.later(ended ? this.times.ended : this.moving() ? this.times.wander : this.times.done);
    this.refreshPanel();
  }

  // One timeout at a time: the next still pose, or the next short walk.
  later(ms) {
    this.clearTimer();
    this.timer = window.setTimeout(() => {
      this.timer = 0;
      if (!this.show || (this.mode !== 'sit' && this.mode !== 'idle')) return;
      if (this.mode === 'sit' && this.openStep && this.openStep === this.home) { this.later(4000); return; }
      if (this.wander) { this.strollOn(); return; }
      const quiet = performance.now() - this.lastEvent;
      if (this.mode === 'sit' && this.moving() && (this.wandered !== this.home || this.strolls < STROLLS) && quiet < this.times.nap * 0.85 && !still()) { this.stroll(); return; }
      if (this.mode === 'sit' && this.moving() && quiet < this.times.nap - 500) { this.later(this.times.nap - quiet); return; }
      this.nap();
    }, ms);
  }

  nap() {
    if (!this.mover || this.mode !== 'sit') return;
    const z = this.seatAt ? this.seatAt.z : 1;
    if (z) this.face = z;
    this.setPose('nap', !!z);
    this.place();
  }

  clearTimer() { if (this.timer) { window.clearTimeout(this.timer); this.timer = 0; } }

  // ---- strolling: a few short walks to either side of its step along its row, a look, back, a nap ------------
  stroll() {
    if (!this.net.nodePt.get(this.home)) { this.nap(); return; }
    const first = Math.random() < 0.5 ? -1 : 1;
    this.strolls = this.wandered === this.home ? (this.strolls || 0) + 1 : 1;
    this.wandered = this.home;
    // along its row to both sides (back into the graph a little more often), or now and then over to a nearby row
    // by the connectors, a look there, and back
    const back = Math.random() < 0.6 ? -1 : 1;
    const legs = Math.random() < 0.35 ? ['visit'] : Math.random() < 0.5 ? [back, -back] : [back, -back, back];
    this.wander = { legs, i: 0, home: this.home, key: '', e: '', f: 0 };
    this.strollOn();
  }

  // A spot on another row near its step, reached along the lines (up or down a connector): the middle of a piece
  // of that row's line no farther than VISIT_REACH along the way.
  visitSpot(id) {
    const now = performance.now(), net = this.net, from = net.nodePt.get(id);
    if (!from) return null;
    const reach = VISIT_REACH * this.unit() / 1.35, agent = net.pts.get(from).agent;
    const dist = new Map([[from, 0]]), h = heap(), found = [];
    h.push(0, from);
    while (h.size) {
      const [d, k] = h.pop();
      if (d > dist.get(k)) continue;
      const P = this.pt(k, now);
      for (const e of net.adj.get(k) || []) {
        const to = e.a === k ? e.b : e.a, Q = this.pt(to, now);
        const nd = d + Math.hypot(Q.x - P.x, Q.y - P.y);
        if (nd > reach) continue;
        if (e.kind === 'h' && net.pts.get(k).agent !== agent && Math.abs(Q.x - P.x) > 16 && d > 20) found.push({ e: e.id, key: k, f: e.a === k ? 0.5 : 0.5 });
        if (nd < (dist.has(to) ? dist.get(to) : Infinity)) { dist.set(to, nd); h.push(nd, to); }
      }
    }
    return found.length ? found[Math.floor(Math.random() * found.length)] : null;
  }

  // The next walk: to a spot on the row a short way off (before the second step that way), or back home.
  strollOn() {
    const w = this.wander;
    if (!w || !this.net) return;
    for (;;) {
      const dir = w.legs[w.i++];
      if (dir == null) break;
      const spot = dir === 'visit' ? this.visitSpot(w.home)
        : this.spot(w.home, dir, (STROLL_MIN + Math.random() * (STROLL_MAX - STROLL_MIN)) * this.unit() / 1.35);
      if (!spot) continue;
      w.e = spot.e; w.f = spot.f; w.key = spot.key;
      this.start();
      return;
    }
    // back to its step, and a nap there a while after the last news; a stroll that found nowhere to go never left
    // its seat: the next one is tried after the usual pause
    this.wander = null;
    this.goal = w.home;
    this.boost = 1;
    if (this.mode === 'sit' && this.home === w.home) { this.later(this.times.wander); return; }
    this.start();
  }

  // A spot `dist` along the row from a step's place, to one side, before the (STROLL_STEPS + 1)th step that way.
  spot(id, dir, dist) {
    const now = performance.now(), net = this.net;
    let key = net.nodePt.get(id), left = dist, steps = 0;
    if (!key) return null;
    const agent = net.pts.get(key).agent;
    for (let guard = 0; guard < 40; guard++) {
      const P = this.pt(key, now);
      let next = null;
      for (const e of net.adj.get(key) || []) {
        if (e.kind !== 'h') continue;
        const to = e.a === key ? e.b : e.a;
        if (net.pts.get(to).agent !== agent) continue;
        const Q = this.pt(to, now);
        if (Math.sign(Q.x - P.x) === dir) next = { e, to, Q };
      }
      if (!next) return null;
      const len = Math.abs(next.Q.x - P.x), tp = net.pts.get(next.to);
      const isStep = tp.delta === 0 && net.nodePt.get(tp.ref) === next.to;
      if (len >= left || (isStep && steps >= STROLL_STEPS)) {
        const go = Math.min(left, len * 0.6);
        if (go < 6) return null;
        return { e: next.e.id, f: next.e.a === key ? go / len : 1 - go / len, key };
      }
      if (isStep) steps += 1;
      left -= len;
      key = next.to;
    }
    return null;
  }

  // At the end of a short walk: it stands still and looks round for a moment (no frames), then walks on.
  stand(now) {
    this.mode = 'idle';
    this.v = 0;
    // (a stroll whose spot went away in a new layout ends where it stands, also before it was on a line)
    const P = this.pos ? this.posAt(now) : { x: this.x, y: this.y };
    this.x = P.x; this.y = P.y; this.anchor = 'walk';
    this.setPose('stand');
    this.place();
    if (this.wander) this.wander.key = '';
    this.later(1300 + Math.random() * 1500);
  }

  setShow(on) {
    on = !!on;
    if (on === this.show) return;
    this.show = on;
    if (this.root) this.root.style.display = on ? '' : 'none';
    if (!on) { this.halt(); this.clearTimer(); this.lift(""); }
    else if (this.geo) { this.mode = ''; this.sync(performance.now()); }
    this.refreshPanel();
  }

  // Nothing on its way: sitting, napping, or strolling (a stroll is no news, so nothing waits for it).
  settled() { return !this.show || !!this.wander || (!this.running && !this.pending); }

  // ---- the panel: the open step shows it when it sits there -------------------------------------------------
  panelHook(root, mode, target) {
    this.panel = root;
    this.openStep = mode === 'node' && target ? (this.graph.nodeForRow ? this.graph.nodeForRow(target) : target) || target : '';
    if (this.openStep && this.openStep === this.home && this.mode === 'sit' && this.mover) {
      const n = this.net && this.net.byId.get(this.home);
      if (n) { this.setPose(activity(n.step).pose); this.place(); }
    }
    this.refreshPanel();
  }

  refreshPanel() {
    const root = this.panel;
    if (!root) return;
    const old = root.querySelector('.mascotNote');
    const open = !root.hidden && this.openStep;
    const n = this.show && open && this.openStep === this.home && this.mode === 'sit' && this.net ? this.net.byId.get(this.home) : null;
    if (!n) { if (old) old.remove(); return; }
    const story = this.graph.story;
    const agent = story && story.agentById.get(n.step.agent);
    const act = activity(n.step, agent && agent.kind === 'worker' && agent.id !== 'coder' ? agent.name : '');
    const sig = n.id + '|' + act.pose;
    if (old && old.dataset.sig === sig && old.isConnected) return;
    const note = el('div', { class: 'mascotNote', 'data-sig': sig }, el('span', { class: 'mascotPic' }), el('span', { class: 'mascotText', text: act.text }));
    note.firstChild.appendChild(spriteSvg(act.pose, 2, 1));
    if (old) old.remove();
    // at the top of whatever view is mounted: after its header when it has one, else first
    const view = root.lastElementChild && root.lastElementChild.tagName !== 'svg' ? root.lastElementChild : root;
    const head = view.querySelector(':scope > .panelHead') || root.querySelector('.panelHead');
    if (head && head.parentNode) head.parentNode.insertBefore(note, head.nextSibling);
    else view.prepend(note);
  }
}

let mascot = null;

// The page puts it on the graph (app.js).
export function attachMascot(graph, show = true) {
  if (mascot) return mascot;
  mascot = new Mascot(graph);
  mascot.show = !!show;
  Object.defineProperty(graph, 'mascot', { value: mascot, enumerable: false });  // out of the way of a by-value read of the graph
  return mascot;
}

// The panel shows a view (panel.js, one call): the mascot's line at its top when it sits on the open step.
export function mascotPanel(root, mode, target) {
  if (mascot) mascot.panelHook(root, mode, target);
}
