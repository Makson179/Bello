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

import { el, timeText } from './fmt.js';
import { PLAYER_TREES, STORY_TREES, ball, ballBox, drawFlake, flakeReach, forest, garland, graphDefs, makeFlakes, nowStar, treesOn } from './festive.js';
import { motion, reduced, run, still, stop } from './motion.js';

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

export function network(geo) {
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
  // (no step drawn yet, as at the start of a run: a place on a drawn line stands where it is drawn)
  const place = (row, x, id) => {
    const ref = refOf(row, x, id), agent = geo.rows[row].agent.id;
    const delta = q4(ref ? x - ref.x : x), key = agent + '|' + (ref ? ref.id : '@') + '|' + delta;
    if (!pts.has(key)) { pts.set(key, { key, agent, row, ref: ref ? ref.id : '', delta, x: (ref ? ref.x : 0) + delta, y: geo.rows[row].y }); adj.set(key, []); }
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
// The steps it goes to: what Bello itself does (a review, the adversary, the findings checker, a supervisor step-in,
// a restart, the end). Between them it roams the graph.
const TRIP_KINDS = new Set(['verdict', 'intervene', 'restart', 'end']);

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
const WANDER_AFTER = 5000, NAP_DONE = 5000, NAP_ENDED = 6000;  // on a step of Bello's own; a paused replay; the end
const STRIDE = 4;                                           // units of walking per frame of the walk cycle
const ROAM_MIN = 60, ROAM_REACH = 520;                      // px along the lines to the next spot it roams to
const ROAM_LOOK = 700, ROAM_LOOK_MORE = 1500;               // ms it stands and looks between two walks
const ROAM_START = 1500;                                    // ms on a step that is not Bello's before it roams on
const ROAM_FRAME = 33;                                      // ms between two of its frames while it roams: about 30 a second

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
    // how long it sits on a step of Bello's own before it roams on, and when it naps (a replay paused; the end):
    // a switch for tests, as motion.off is
    this.times = { wander: WANDER_AFTER, done: NAP_DONE, ended: NAP_ENDED };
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
      // an answer waits: a soft yellow aura behind it and a small "!" mark (ask the mascot)
      this.root.insertAdjacentHTML('afterbegin', '<defs><radialGradient id="askAuraGrad"><stop offset="0%" stop-color="#FFE27A" stop-opacity="0.6"/>'
        + '<stop offset="40%" stop-color="#FFD65A" stop-opacity="0.3"/><stop offset="100%" stop-color="#FFD65A" stop-opacity="0"/></radialGradient></defs>');
      this.aura = document.createElementNS(SVGNS, 'circle');
      this.aura.setAttribute('class', 'askAura'); this.aura.setAttribute('fill', 'url(#askAuraGrad)'); this.aura.setAttribute('display', 'none');
      this.root.appendChild(this.aura);
      this.mover = document.createElementNS(SVGNS, 'g');
      this.zz = group(ZZ.map(([x, y]) => [x, y, 'z', 0]));
      this.zz.setAttribute('display', 'none');
      this.mover.appendChild(this.zz);
      this.root.appendChild(this.mover);
      this.badge = document.createElementNS(SVGNS, 'g');
      this.badge.setAttribute('display', 'none');
      this.badge.innerHTML = '<rect width="15" height="15" rx="2" fill="#F5D76E" stroke="#0D0F12" stroke-width="2"/>'
        + '<text x="7.5" y="11.5" text-anchor="middle" font-size="11" font-weight="700" fill="#1B1A12" font-family="ui-monospace, monospace">!</text>';
      this.root.appendChild(this.badge);
    }
    const under = this.holiday && this.holiday.layer && this.holiday.layer.previousSibling === svg ? this.holiday.layer : svg;
    if (this.root.previousSibling !== under) under.after(this.root);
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
    if (tf !== this.tf) { this.root.style.transform = tf; this.tf = tf; if (this.ask) this.ask.follow(); }
    if (this.aura) {
      const ready = this.asking === 'ready', h = this.height();
      this.aura.setAttribute('display', ready ? '' : 'none'); this.badge.setAttribute('display', ready ? '' : 'none');
      if (ready) { this.aura.setAttribute('cx', '0'); this.aura.setAttribute('cy', String(-h / 2)); this.aura.setAttribute('r', String(h * 1.25));
        this.badge.setAttribute('transform', `translate(${(5 * u).toFixed(1)} ${(-h - 10).toFixed(1)})`); }
    }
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

  pt(key, now) { const p = this.net.pts.get(key); return { x: (p.ref ? this.nodeX(p.ref, now) : 0) + p.delta, y: this.rowY(p, now) }; }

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
      if (!TRIP_KINDS.has(s.kind)) continue;
      if (!best || s.t >= best.step.t) best = n;
    }
    const end = geo.nodes.find((n) => n.step.kind === 'end');
    if (end && story && (story.ended || story.stopped)) return end.id;
    return best ? best.id : '';
  }

  // A step of Bello's own that is still going on (a review, the adversary, the checker at work): it sits there.
  busy(id) {
    const n = this.net && this.net.byId.get(id);
    return !!(n && TRIP_KINDS.has(n.step.kind) && n.step.live);
  }

  moving() { return !!(this.graph.handlers && this.graph.handlers.moving && this.graph.handlers.moving()); }

  ended() { const s = this.graph.story; return !!(s && (s.ended || s.stopped)); }

  // A new layout (graph.js, before its frame): the network again, the same place on it, and where to go.
  sync(now) {
    const geo = this.graph.geo;
    if (this.holiday && geo) this.holiday.sync();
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
      // a new scale changes its size: the room its step's words make changes with it
      if (this.mode === 'sit' && this.home && this.liftH && Math.abs(this.liftH - this.height()) > 0.25) this.lift(this.home, still() || !this.moving());
    }
    if (this.ask) this.ask.synced();
    if (!this.show) return;
    const main = this.target(geo), first = main || (geo.nodes[0] ? geo.nodes[0].id : '');
    if (!first) return;
    if (!this.mode || (this.mode === 'sit' && !this.net.byId.has(this.home))) { this.main = main; this.settle(first, true); return; }
    if (main && main !== this.main && !this.asking) {
      this.main = main;
      this.lastEvent = performance.now();
      this.wake(main, now);
    } else if (!this.wander && this.goal && !this.net.byId.has(this.goal)) this.wake(main || first, now);
    // a replay paused (or a run that stopped): no more roaming, it sits on the nearest step at once (and naps there)
    if (this.wander && !this.moving()) { const near = this.nearest(now) || this.wander.home; this.halt(); this.settle(near, true); }
  }

  halt() {
    if (this.running) { stop(this.tickFn); this.running = false; }
    if (this.slowTimer) { window.clearTimeout(this.slowTimer); this.slowTimer = 0; }
    this.hop = null; this.fade = null; this.wander = null; this.pending = false;
  }

  // Something new to deal with: a stroll stops at once and it goes there when the graph has come to rest (the
  // graph's next frame says so); on its way it takes the new goal at the next corner.
  wake(id, now, walk = false) {
    this.goal = id;
    const strolling = !!this.wander;
    this.wander = null;
    this.clearTimer();
    // a paused replay (a jump in time) or less motion: it is there at once; a question's trip walks (``walk``)
    if (still() || (!this.moving() && !walk)) { this.halt(); this.settle(id, true); return; }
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
    if (this.ask && this.ask.ringed.length) this.ask.placeRings(now);  // the rings of an open answer go along too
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
    if (this.wander) { this.slow(); return; }
    run(this.tickFn);
  }

  // Roaming asks for about 30 frames a second, not every frame: a slow walk looks the same and costs half.
  slow() {
    const step = () => {
      this.slowTimer = 0;
      if (!this.running) return;
      requestAnimationFrame((now) => {
        if (!this.running) return;
        if (this.tickFn(now) === false) { this.running = false; return; }
        if (this.running) this.slowTimer = window.setTimeout(step, ROAM_FRAME);
      });
    };
    step();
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
      const from = this.net.nodePt.get(this.home) || (this.wander ? this.nearestKey(now) : '');
      if (!from) { this.jumpTo(this.goal); return; }
      this.speedFor(now, from, key);
      this.hop = { t0: now, from: { x: this.x, y: this.y }, to: from, down: true };
      this.mode = 'hop';
      this.home = '';
      // it leaves its step (to roam, or on a trip): the step's words come back down
      this.lift('');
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
    this.liftH = id ? this.height() : 0;
    if (this.graph.setLift) this.graph.setLift(this.show ? id : '', this.liftH, instant);
  }

  // How tall it stands on a step, hat and all: at the graph's size, and at any size (the layout keeps room for its
  // step's lifted words above the top row: layout.js heightAt).
  height() { return this.heightAt(this.geo ? this.geo.k : 1); }
  heightAt(k) { return (13 + (this.hat ? HAT_ROWS : 0)) * 1.35 * clamp(k, 0.85, 1.25); }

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
    const own = !!(n && TRIP_KINDS.has(n.step.kind));
    if (this.asking) { if (this.mover) { this.setPose(this.asking === 'ready' ? 'happy' : 'read'); this.place(); } this.refreshPanel(); return; }
    if (!asleep) this.later(ended ? this.times.ended : this.moving() ? (own ? this.times.wander : ROAM_START) : this.times.done);
    this.refreshPanel();
  }

  // One timeout at a time: the next still pose, or the next short walk.
  later(ms) {
    this.clearTimer();
    this.timer = window.setTimeout(() => {
      this.timer = 0;
      if (!this.show || this.asking || (this.mode !== 'sit' && this.mode !== 'idle')) return;
      if (this.mode === 'sit' && this.openStep && this.openStep === this.home) { this.later(4000); return; }
      if (this.wander) { this.strollOn(); return; }
      // a step of Bello's own still going on: it stays; a run that goes on: it roams; else (the run ended, the
      // replay paused) it naps
      if (this.mode === 'sit' && this.moving() && !this.ended() && this.busy(this.home)) { this.later(2000); return; }
      if (this.mode === 'sit' && this.moving() && !this.ended() && !still()) { this.roam(); return; }
      this.nap();
    }, ms);
  }

  nap() {
    if (!this.mover || this.mode !== 'sit') return;
    const z = this.seatAt ? this.seatAt.z : 1;
    if (z) this.face = z;
    this.setPose('nap', !!z);
    this.place();
    // asleep in a paused replay: it wakes and roams on when the replay plays again (a timer, no frames)
    if (!this.ended() && !still()) this.later(1500);
  }

  clearTimer() { if (this.timer) { window.clearTimeout(this.timer); this.timer = 0; } }

  // ---- roaming: walk after walk along the drawn lines in the part of the graph on screen ---------------------
  // Back and forth along rows, now and then up or down a connector to another row, with a short look between two
  // walks. It ends only when Bello does something (it goes there), the run ends or the replay pauses.
  roam() {
    if (!this.inView(performance.now())) {
      const id = this.viewStep(performance.now());
      if (id && id !== this.home) { this.jumpTo(id); return; }
    }
    this.wander = { home: this.home, key: '', e: '', f: 0 };
    this.strollOn();
  }

  // The part of the graph on screen, in its coordinates, a little inside the edges (in Follow mode the recent part).
  view() {
    const box = this.graph.scroll;
    if (!box) return null;
    const headW = this.graph.headWidth ? this.graph.headWidth() : 0, m = 24;
    return { x0: box.scrollLeft + m, x1: box.scrollLeft + box.clientWidth - headW - m, y0: box.scrollTop + m, y1: box.scrollTop + box.clientHeight - m };
  }

  inView(now) {
    const v = this.view();
    return !v || (this.x >= v.x0 - 30 && this.x <= v.x1 + 30 && this.y >= v.y0 - 30 && this.y <= v.y1 + 30);
  }

  // The newest step on screen (where it fades over to when the view went on without it), and the nearest step.
  viewStep(now) {
    const v = this.view();
    let best = null;
    for (const n of this.geo.nodes) {
      const at = this.nodeAt(n.id, now);
      if (!at || (v && (at.x < v.x0 || at.x > v.x1 || at.y < v.y0 || at.y > v.y1))) continue;
      if (!best || n.step.t > best.step.t) best = n;
    }
    return best ? best.id : '';
  }

  // The place on the lines nearest to where it is (its step may not be on them).
  nearestKey(now) {
    let best = Infinity, key = '';
    for (const k of this.net ? this.net.pts.keys() : []) { const P = this.pt(k, now), d = Math.hypot(P.x - this.x, P.y - this.y); if (d < best) { best = d; key = k; } }
    return key;
  }

  nearest(now) {
    let best = null, bd = Infinity;
    for (const n of this.geo ? this.geo.nodes : []) {
      const at = this.nodeAt(n.id, now);
      const d = at ? Math.hypot(at.x - this.x, at.y - this.y) : Infinity;
      if (d < bd) { bd = d; best = n.id; }
    }
    return best;
  }

  // The next spot: the middle part of a piece of a drawn row, on screen, ROAM_MIN to ROAM_REACH along the lines
  // from where it is; on its own row seven times in ten (when it can), else on another row (by a connector).
  // (none such, as on a single short row at the start of a run: a second, looser look takes any spot on the lines
  // drawn on screen at least 10 px away, also further along the piece it stands on)
  roamSpot(loose = false) {
    const now = performance.now(), net = this.net, v = this.view();
    const from = this.pos ? (this.pos.f < 0.5 ? this.pos.e.a : this.pos.e.b) : net.nodePt.get(this.home) || this.nearestKey(now);
    if (!from || !v) return null;
    const u = this.unit() / 1.35, reach = ROAM_REACH * u, least = loose ? 10 : ROAM_MIN * u, agent = net.pts.get(from).agent;
    const dist = new Map([[from, 0]]), h = heap(), same = [], other = [];
    h.push(0, from);
    while (h.size) {
      const [d, k] = h.pop();
      if (d > dist.get(k)) continue;
      const P = this.pt(k, now);
      for (const e of net.adj.get(k) || []) {
        const to = e.a === k ? e.b : e.a, Q = this.pt(to, now), len = Math.hypot(Q.x - P.x, Q.y - P.y);
        const mine = !!this.pos && e.id === this.pos.e.id;
        if (e.kind === 'h' && len > (loose ? 8 : 20) && (!mine || loose)) {
          const g = 0.25 + Math.random() * 0.5, x = P.x + (Q.x - P.x) * g, y = P.y + (Q.y - P.y) * g;
          if (mine) {
            // further along its own piece, to the side with more room
            const f = this.pos.f < 0.5 ? 0.85 : 0.15;
            if (Math.abs(f - this.pos.f) * len >= least) same.push({ e: e.id, key: e.a, f });
          } else if (d + len * g >= least && d + len * g <= reach && x >= v.x0 && x <= v.x1 && y >= v.y0 && y <= v.y1) {
            (net.pts.get(k).agent === agent ? same : other).push({ e: e.id, key: k, f: e.a === k ? g : 1 - g });
          }
        }
        const nd = d + len;
        if (nd <= reach && nd < (dist.has(to) ? dist.get(to) : Infinity)) { dist.set(to, nd); h.push(nd, to); }
      }
    }
    const pool = same.length && (Math.random() < 0.7 || !other.length) ? same : other;
    if (pool.length) return pool[Math.floor(Math.random() * pool.length)];
    return loose ? null : this.roamSpot(true);
  }

  // The next walk: to a new spot on screen; with none just now, a look round where it is and a try again soon.
  strollOn() {
    const w = this.wander;
    if (!w || !this.net) return;
    const spot = this.roamSpot();
    if (spot) { w.e = spot.e; w.f = spot.f; w.key = spot.key; this.start(); return; }
    if (this.mode === 'sit' && this.pose === 'nap') { this.setPose('look'); this.place(); }
    this.later(ROAM_LOOK + Math.random() * ROAM_LOOK_MORE);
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
    this.later(ROAM_LOOK + Math.random() * ROAM_LOOK_MORE);
  }

  // ---- ask the mascot: it goes to the step a question is about and reads there until the answer comes -------------
  askGo(id) {
    this.asking = 'reading';
    this.wander = null; this.clearTimer();
    if (id && this.net && this.net.byId.has(id) && id !== this.home) { this.wake(id, performance.now(), true); return; }
    if (this.mode === 'sit' && this.mover) { this.setPose('read'); this.place(); }
  }

  askReady() {
    this.asking = 'ready';
    if (this.mode === 'sit' && this.mover) this.setPose('happy');
    this.place();
  }

  // The answer is open: read now, so no aura and no "!"; it stays by the panel until the panel closes.
  askOpen() {
    this.asking = 'open';
    this.wander = null; this.clearTimer();
    if (this.mode === 'sit' && this.mover) this.setPose('read');
    this.place();
  }

  askDone() {
    this.asking = '';
    this.place();
    this.clearTimer();
    if (this.mode === 'sit' || this.mode === 'idle') this.later(ROAM_START);
  }

  setShow(on) {
    on = !!on;
    if (on === this.show) return;
    this.show = on;
    if (this.ask) this.ask.shown(on);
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

// ---- a New Year mood (M's choice): on in the hat's season, a settings switch turns it off ------------------------
// The whole window dressed for the New Year (festive.js draws the pictures, festive.css the rest). A big garland of
// glass bulbs across the top, each twinkling at its own slow pace; snow falling slowly behind the graph (six-armed
// flakes, soft lights, small dots: never inside any words, hidden under the agents' names); snow caps on the logo,
// the open view's button, the two floating panels and the terminal's top edge, icicles under the header, a gold star
// for the stage "Done" and a candy-cane border around "Running"; a pixel forest standing on the terminal's snow
// (trees, presents, one snowman) and trees on the two floating panels; on the graph, small white pixel snow caps on
// the big steps and the marks ("…" groups, compressions), a green glass ball hanging where a test passed, a gold
// star on top of the now line, and a pixel tree and a present beside the end of a finished run. What moves runs
// whenever the page is seen; a hidden page and less motion keep everything still.
const HC = { g: '#4E9E68', G: '#347A4E', s: '#F2C46D', r: '#E07A7A', b: '#86BDEB', t: '#8A5E40', w: '#EEF7F8', W: '#BFD3D8', p: '#D9677A', y: '#F2C46D' };
const TREE_PX = ['.....s.....', '....sss....', '.....g.....', '....ggg....', '...gggrg...', '....ggg....', '...ggggg...', '..gbggggg..',
  '...ggggg...', '..ggggrgg..', '.ggggggggb.', '..ggggggg..', '.ggrggggggg', 'gggggggggGg', '.....t.....', '.....t.....'];
const GIFT_PX = ['..y.y..', '...y...', 'ppppppp', 'pppyppp', 'pppyppp', 'pppyppp'];
const CAP_PX = ['..wwwww..', '.wwwwwww.', 'wwwwwwwww', 'W.ww.w.wW'];
const TWINKLE_MS = 400, LEVELS = [0.35, 0.68, 1];   // one look at the bulbs every 400 ms; three brightnesses (festive.css fades between them)
const SNOW_MS = 50;                                   // snow moves at about 20 frames a second
const SNOW_NEAR = 14;                                 // px from any words within which a flake fades away
const SWAY = 6.7, SWAY_MS = 10500;                    // px to either side and ms for one sway of a falling flake
const FOREST_H = 70, FOREST_MS = 120;                 // px the forest's strip is tall; ms a new width waits before the forest is planted again

function pixelGroup(rows, colors, unit) {
  const g = document.createElementNS(SVGNS, 'g');
  rows.forEach((row, y) => [...row].forEach((c, x) => {
    if (!colors[c]) return;
    const r = document.createElementNS(SVGNS, 'rect');
    r.setAttribute('x', x * unit); r.setAttribute('y', y * unit); r.setAttribute('width', unit); r.setAttribute('height', unit);
    r.setAttribute('fill', colors[c]);
    g.appendChild(r);
  }));
  return g;
}

const lerp = (a, b) => a + Math.random() * (b - a);

class Holiday {
  constructor(graph) {
    this.graph = graph; this.on = false; this.layer = null; this.lightsBox = null; this.canvas = null; this.bulbs = [];
    this.timer = 0; this.snowTimer = 0; this.flakes = []; this.caps = new Map(); this.tree = null; this.drawn = 0; this.snowFrames = 0; this.moving = false;
    this.balls = new Map(); this.star = null; this.forestBox = null; this.forestKey = ''; this.forestTimer = 0;
    document.addEventListener('visibilitychange', () => this.motion());
    // (the forest stays as it is for a moment: it is planted for the new width once the width stops changing)
    window.addEventListener('resize', () => { if (this.on) { this.clear(true); this.draw(); } });
  }

  // On in the season unless switched off.
  set(on) {
    const want = !!on && hatSeason(new Date());
    if (want === this.on) return;
    this.clear();
    this.on = want;
    if (want) this.draw();
    // the header is taller in the mood, and the now line starts under its star: the graph is laid out and drawn again
    if (this.graph.geo) this.graph.schedule(true);
  }

  ended() { const s = this.graph.story; return !!(s && (s.ended || s.stopped)); }
  // (whenever the page is seen: while a run goes on, on a finished run, in a replay paused or not)
  calm() { return document.hidden || reduced() || motion.off; }

  clear(keepForest = false) {
    window.clearInterval(this.timer); if (this.snowTimer > 0) window.clearTimeout(this.snowTimer);
    this.timer = 0; this.snowTimer = 0; this.moving = false;
    for (const el of [this.lightsBox, this.canvas, this.layer]) if (el) el.remove();
    if (!keepForest) {
      window.clearTimeout(this.forestTimer); this.forestTimer = 0;
      if (this.forestBox) this.forestBox.remove();
      for (const el of document.querySelectorAll('.holidayTrees')) el.remove();
      this.forestBox = null; this.forestKey = '';
    }
    // the caps and the glass balls are in the steps' own groups: all of them go, also one still fading out with its step
    if (this.graph.svg) for (const el of this.graph.svg.querySelectorAll('.holidayCap, .holidayBall')) el.remove();
    if (this.star) { if (this.graph.nowDeco === this.star) this.graph.nowDeco = null; this.star.el.remove(); }
    this.lightsBox = null; this.canvas = null; this.layer = null; this.tree = null; this.flakes = []; this.bulbs = []; this.caps.clear();
    this.balls.clear(); this.star = null;
    const app = document.getElementById('app');
    if (app) app.classList.remove('festive');
  }

  // (the page's dress first: the header is taller in it, so the snow is given the graph's area as it then is)
  draw() {
    const app = document.getElementById('app');
    if (app) app.classList.add('festive');
    this.lights(); this.snow();
    this.star = nowStar(); this.graph.nowDeco = this.star;
    this.sync();
  }

  // ---- the lights: a wire that sags from hook to hook across the whole window, a glass bulb with its glow in the
  // middle of each sag (festive.js garland), hanging above the header's words ----
  lights() {
    const app = document.getElementById('app');
    if (!app) return;
    const box = document.createElement('div');
    box.className = 'holidayLights';
    box.setAttribute('aria-hidden', 'true');
    const { svg, bulbs } = garland(document.documentElement.clientWidth);
    box.appendChild(svg);
    app.appendChild(box);
    this.lightsBox = box;
    // each bulb at its own slow pace: 2.4 to 6 s a breath, from its own point in it
    this.bulbs = bulbs.map(({ glow, bulb }) => ({ glow, bulb, period: lerp(2400, 6000), phase: Math.random() * 6.2832, level: -1 }));
    this.twinkle(performance.now(), true);
  }

  // One look at all the bulbs: only a bulb whose brightness moved to another of the three levels changes.
  twinkle(now, all = false) {
    for (const b of this.bulbs) {
      const wave = 0.5 + 0.5 * Math.sin((now / b.period) * 6.2832 + b.phase);
      const level = this.calm() && !all ? b.level : Math.min(LEVELS.length - 1, Math.floor(wave * LEVELS.length));
      if (level === b.level) continue;
      b.level = level;
      b.glow.setAttribute('opacity', LEVELS[level].toFixed(2));
      b.bulb.setAttribute('opacity', LEVELS[level].toFixed(2));
      this.drawn += all ? 0 : 1;
    }
  }

  // ---- the snow: six-armed flakes, soft lights and small dots behind the graph (festive.js), a slight sway, slow ----
  snow() {
    const area = document.getElementById('graphArea');
    if (!area) return;
    const c = document.createElement('canvas');
    c.className = 'holidaySnow';
    c.setAttribute('aria-hidden', 'true');
    area.insertBefore(c, area.firstChild);
    this.canvas = c;
    const scroller = document.getElementById('gScroll');
    // a scroll moves the words under the snow: read them again and paint the snow at once (in the same frame), so no
    // flake stands inside a word even for a moment; the trees on the panels make way for what scrolls under them
    if (scroller && !this.scrollHooked) {
      scroller.addEventListener('scroll', () => {
        if (this.canvas && !this.scrollPaint && !document.hidden) {
          this.scrollPaint = requestAnimationFrame((now) => { this.scrollPaint = 0; if (this.canvas) { this.paintSnow(now, true); this.treesClear(); } });
        }
      }, { passive: true });
      this.scrollHooked = true;
    }
    // thin lines and soft lights: drawn at the screen's own pixels (up to two for each CSS pixel)
    this.dpr = Math.min(2, window.devicePixelRatio || 1);
    const W = area.clientWidth, H = area.clientHeight;
    c.width = Math.round(W * this.dpr); c.height = Math.round(H * this.dpr);
    this.flakes = makeFlakes(W, H);
    this.last = 0;
    this.paintSnow(performance.now());
  }

  paintSnow(now, still = false) {
    const c = this.canvas;
    if (!c) return;
    // (the graph's area takes another height when the terminal opens whole or the details come: the snow is drawn for
    // the area as it is, never stretched)
    const area = c.parentNode, dpr = this.dpr, W = area.clientWidth, H = area.clientHeight;
    if (!W || !H) return;
    if (c.width !== Math.round(W * dpr) || c.height !== Math.round(H * dpr)) { c.width = Math.round(W * dpr); c.height = Math.round(H * dpr); }
    const ctx = c.getContext('2d');
    const dt = this.last && !still ? Math.min(0.25, (now - this.last) / 1000) : 0;
    if (!still) this.last = now;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    const words = this.wordBoxes(), edge = 30 / Math.max(1, H);
    for (const f of this.flakes) {
      f.y += (f.v * dt) / H;
      f.rot += f.spin * dt;
      if (f.y > 1 + edge) { f.y = -edge; f.x = Math.random(); }
      const x = f.x * W + Math.sin((now / SWAY_MS) * 6.2832 + f.ph) * SWAY, y = f.y * H, reach = flakeReach(f);
      // never inside any words of the map: a flake fades away as it comes near them and is not drawn where it would
      // touch them
      let near = SNOW_NEAR;
      for (const b of words) {
        const gap = Math.max(b[0] - (x + reach), (x - reach) - b[2], b[1] - (y + reach), (y - reach) - b[3], 0);
        if (gap < near) { near = gap; if (!near) break; }
      }
      if (near > 0) drawFlake(ctx, f, x, y, f.a * (near / SNOW_NEAR));
    }
    this.drawn += 1; this.snowFrames += 1;
  }

  // The words on the map, in the snow's own coordinates with a few px of room: captions and their times, the
  // counts of the groups, the ruler, the now line's time, a tooltip (the agents' names lie over the snow already).
  // Read at every frame of the snow, so a flake never lands where words have just moved to.
  wordBoxes() {
    const area = this.canvas.parentNode.getBoundingClientRect(), out = [];
    for (const e of document.querySelectorAll('#gSvg text, #gTip:not([hidden])')) {
      const r = e.getBoundingClientRect();
      if (r.width && r.height) out.push([r.left - area.left - 4, r.top - area.top - 4, r.right - area.left + 4, r.bottom - area.top + 4]);
    }
    return out;
  }

  // What moves runs whenever the page is seen; a new layout changes nothing unless the calm itself changed (the page
  // hidden or shown again, less motion asked for).
  motion() {
    const on = !this.calm() && !!(this.lightsBox || this.canvas);
    if (on === this.moving && (!on || this.timer || this.snowTimer)) return;
    this.moving = on;
    window.clearInterval(this.timer); if (this.snowTimer > 0) window.clearTimeout(this.snowTimer);
    this.timer = 0; this.snowTimer = 0;
    if (!on) return;
    if (this.bulbs.length) this.timer = window.setInterval(() => { if (!this.calm()) this.twinkle(performance.now()); else this.motion(); }, TWINKLE_MS);
    if (this.canvas) {
      this.last = 0;
      const step = () => {
        if (!this.canvas || this.calm()) { this.snowTimer = 0; this.motion(); return; }
        this.snowTimer = -1;  // a frame is on its way
        requestAnimationFrame((now) => {
          if (this.snowTimer !== -1) return;
          this.paintSnow(now);
          this.snowTimer = this.calm() ? 0 : window.setTimeout(step, SNOW_MS);
          if (!this.snowTimer) this.motion();
        });
      };
      this.snowTimer = window.setTimeout(step, SNOW_MS);
    }
  }

  // ---- the snow caps: one on each step drawn as a big ring or as a mark (a "…" group, a compression), none on the
  // small rings; as wide as its step, on its top. Each is drawn in its step's own group, over the step's marks and
  // under its hit area: whatever the step does (it fades in and grows, glides, dims, fades out) its cap does in the
  // same frame, it is never in a pointer's way, and it asks for no frame of its own. A step drawn anew (graph.js draws
  // a step's marks again when its place, size or look changes) gets its cap back in the same drawing.
  snowCaps() {
    const recs = this.graph.nodeRecs, seen = new Set();
    for (const [id, rec] of recs) {
      if (!rec.mile && !rec.mark) continue;
      const n = rec.n, unit = Math.max(1, Math.round(((2 * n.r) / 9) * 2) / 2);
      const x = (n.x - 4.5 * unit).toFixed(1), y = (n.y - n.r - 1.6 * unit).toFixed(1);
      let cap = this.caps.get(id);
      // (a cap that went into the step's old look, which fades out over its new one, stays there and fades with it)
      if (!cap || (cap.el.parentNode && cap.el.parentNode !== rec.g)) {
        const el = document.createElementNS(SVGNS, 'svg');
        el.setAttribute('class', 'holidayCap'); el.setAttribute('aria-hidden', 'true');
        // (drawn whole: a box of its own would cut a device pixel off its edges where they fall between two)
        el.setAttribute('viewBox', '0 0 9 4'); el.setAttribute('shape-rendering', 'crispEdges'); el.setAttribute('overflow', 'visible');
        el.appendChild(pixelGroup(CAP_PX, HC, 1));
        cap = { el, x: '', y: '', unit: 0 };
        this.caps.set(id, cap);
      }
      if (cap.el.parentNode !== rec.g) {
        let hit = rec.g.lastElementChild;  // the hit area is drawn last; only the old look that fades out comes after it
        while (hit && hit.classList.contains('dGhost')) hit = hit.previousElementSibling;
        rec.g.insertBefore(cap.el, hit);
      }
      if (cap.x !== x || cap.y !== y) { cap.el.setAttribute('x', x); cap.el.setAttribute('y', y); cap.x = x; cap.y = y; }
      if (cap.unit !== unit) { cap.el.setAttribute('width', 9 * unit); cap.el.setAttribute('height', 4 * unit); cap.unit = unit; }
      seen.add(id);
    }
    for (const [id, cap] of this.caps) {
      if (seen.has(id)) continue;
      const rec = recs.get(id);
      if (rec && cap.el.parentNode === rec.g) cap.el.remove();
      this.caps.delete(id);
    }
  }

  // ---- the tree: in its own layer in the graph's coordinates, beside the end of a finished run ----
  ensureLayer() {
    const svg = this.graph.svg;
    if (!svg || !svg.parentNode) return false;
    if (!this.layer) {
      this.layer = document.createElementNS(SVGNS, 'svg');
      this.layer.setAttribute('class', 'holidayLayer');
      this.layer.setAttribute('aria-hidden', 'true');
      this.layer.setAttribute('width', '1'); this.layer.setAttribute('height', '1');
      this.layer.setAttribute('shape-rendering', 'crispEdges');
      graphDefs(this.layer);  // what the glass balls and the now line's star are filled with
    }
    if (this.layer.previousSibling !== svg) svg.after(this.layer);
    return true;
  }

  // ---- the glass balls: one where a test passed, hanging from the line in place of the green dot (festive.css hides
  // the dot under a ball; a keyboard's ring still shows there). Each in its step's own group, like a snow cap: it does
  // what the step does and asks for no frame. Where a ball would hang into a caption, the dot stays as it is. ----
  glassBalls() {
    const recs = this.graph.nodeRecs, geo = this.graph.geo, seen = new Set();
    for (const [id, rec] of recs) {
      const n = rec.n, s = n.step;
      if (rec.mark || s.kind !== 'test' || s.color !== 'ok') continue;
      const box = ballBox(n.x, n.y, n.r);
      if (geo && geo.captions.some((c) => c.x0 < box[2] && c.x1 > box[0] && c.y0 < box[3] && c.y1 > box[1])) continue;
      const sig = n.x.toFixed(1) + ' ' + n.y.toFixed(1) + ' ' + n.r.toFixed(2);
      let b = this.balls.get(id);
      // (a ball that went into the step's old look, which fades out over its new one, stays there and fades with it)
      if (!b || b.sig !== sig || (b.el.parentNode && b.el.parentNode !== rec.g)) {
        if (b && b.el.parentNode === rec.g) b.el.remove();
        b = { el: ball(n.x, n.y, n.r), sig };
        this.balls.set(id, b);
      }
      if (b.el.parentNode !== rec.g) {
        let hit = rec.g.lastElementChild;  // the hit area is drawn last; only the old look that fades out comes after it
        while (hit && hit.classList.contains('dGhost')) hit = hit.previousElementSibling;
        rec.g.insertBefore(b.el, hit);
      }
      seen.add(id);
    }
    for (const [id, b] of this.balls) {
      if (seen.has(id)) continue;
      const rec = recs.get(id);
      if (rec && b.el.parentNode === rec.g) b.el.remove();
      this.balls.delete(id);
    }
  }

  // ---- the star on top of the now line (graph.js keeps it on the line and starts the line under it): not where a
  // caption stands there ----
  starSync() {
    const geo = this.graph.geo, star = this.star, nw = geo && geo.now;
    if (!star || !nw) return;
    const x0 = nw.x - star.w / 2 - 2, x1 = nw.x + star.w / 2 + 2, y0 = nw.ya - 2, y1 = nw.ya + star.h + 2;
    star.hide(geo.captions.some((c) => c.x0 < x1 && c.x1 > x0 && c.y0 < y1 && c.y1 > y0));
  }

  // ---- the forest: pixel trees, presents and one snowman on the terminal's snow, under the graph (the graph is
  // drawn over them and the agents' names hide them); trees on the two floating panels, which make way for any step,
  // caption or name that comes under them. Planted again when the widths change, a moment after they stop changing. ----
  forestSig() {
    const area = document.getElementById('graphArea'), caps = document.getElementById('gCaps'), ctl = document.getElementById('gControls');
    if (!area || window.matchMedia('(max-width: 640px)').matches) return '';
    const head = this.graph.was ? Math.round(this.graph.was.headW) : 0;
    return [area.clientWidth, head, caps ? caps.offsetLeft : 0, caps ? caps.offsetWidth : 0, ctl ? ctl.offsetLeft : 0, ctl ? ctl.offsetWidth : 0].join(' ');
  }

  forestSync() {
    const key = this.forestSig();
    if (key === this.forestKey) { this.treesClear(); return; }
    if (!this.forestBox && !this.forestTimer) { this.plant(key); return; }   // the first time: at once
    window.clearTimeout(this.forestTimer);
    this.forestTimer = window.setTimeout(() => { this.forestTimer = 0; if (this.on) this.plant(this.forestSig()); }, FOREST_MS);
  }

  plant(key) {
    this.forestKey = key;
    const area = document.getElementById('graphArea');
    if (this.forestBox) { this.forestBox.remove(); this.forestBox = null; }
    for (const el of document.querySelectorAll('.holidayTrees')) el.remove();
    if (!area || !key) return;
    const caps = document.getElementById('gCaps'), ctl = document.getElementById('gControls');
    const left = area.getBoundingClientRect().left;
    const zone = (e) => { const r = e.getBoundingClientRect(); return [r.left - left - 18, r.right - left + 18]; };
    const shown = [caps, ctl].filter((e) => e && e.offsetWidth);
    const box = document.createElement('div');
    box.className = 'holidayForest';
    box.setAttribute('aria-hidden', 'true');
    box.appendChild(forest(area.clientWidth, FOREST_H, this.graph.was ? this.graph.was.headW : 0, shown.map(zone)));
    // over the snow, under the graph
    if (this.canvas && this.canvas.parentNode === area) this.canvas.after(box); else area.insertBefore(box, area.firstChild);
    this.forestBox = box;
    for (const [panel, spots] of [[ctl, PLAYER_TREES], [caps, STORY_TREES]]) {
      if (!shown.includes(panel)) continue;
      const host = document.createElement('div');
      host.className = 'holidayTrees';
      host.setAttribute('aria-hidden', 'true');
      host.appendChild(treesOn(panel.clientWidth, spots, panel === caps));  // (the captions switch cuts what reaches past its sides)
      panel.appendChild(host);
    }
    this.treesClear();
  }

  // The trees on a panel are not shown where a step, a caption or an agent's name is under them; a tree, a present or
  // the snowman of the forest is not shown where words of the graph are drawn over it.
  treesClear() {
    const hosts = document.querySelectorAll('.holidayTrees');
    const geo = this.graph.geo, svg = this.graph.svg, wood = this.forestBox && this.forestBox.firstElementChild;
    if ((!hosts.length && !wood) || !geo || !svg) return;
    const origin = svg.getBoundingClientRect();
    if (wood) {
      const f = this.forestBox.getBoundingClientRect(), dx = f.left - origin.left, dy = f.top - origin.top;
      for (const g of wood.children) {
        if (!g.box) continue;
        const x0 = g.box[0] + dx - 2, y0 = g.box[1] + dy - 2, x1 = g.box[2] + dx + 2, y1 = g.box[3] + dy + 2;
        const under = geo.captions.some((c) => c.x0 < x1 && c.x1 > x0 && c.y0 < y1 && c.y1 > y0);
        if (under === !!g.away) continue;
        g.away = under;
        if (under) g.setAttribute('display', 'none'); else g.removeAttribute('display');
      }
    }
    const names = [...document.querySelectorAll('#gHeads .gHead')].map((e) => e.getBoundingClientRect());
    for (const host of hosts) {
      const was = host.classList.contains('covered');
      if (was) host.classList.remove('covered');
      const t = host.getBoundingClientRect();
      const x0 = t.left - origin.left - 2, x1 = t.right - origin.left + 2, y0 = t.top - origin.top - 2, y1 = t.bottom - origin.top + 2;
      const covered = geo.captions.some((c) => c.x0 < x1 && c.x1 > x0 && c.y0 < y1 && c.y1 > y0)
        || geo.nodes.some((n) => n.x - n.r < x1 && n.x + n.r > x0 && n.y - n.r < y1 && n.y + n.r > y0)
        || names.some((r) => r.left < t.right && r.right > t.left && r.top < t.bottom && r.bottom > t.top);
      if (covered) host.classList.add('covered');
    }
  }

  sync() {
    if (!this.on) return;
    this.motion();
    this.snowCaps();
    this.glassBalls();
    this.starSync();
    this.forestSync();
    const geo = this.graph.geo;
    if (!geo || !this.ensureLayer()) return;
    const end = this.ended() ? geo.nodes.find((n) => n.step && n.step.kind === 'end') : null;
    if (!end) { if (this.tree) { this.tree.remove(); this.tree = null; } return; }
    if (!this.tree) {
      this.tree = document.createElementNS(SVGNS, 'g');
      const t = pixelGroup(TREE_PX, HC, 2), gift = pixelGroup(GIFT_PX, HC, 2);
      gift.setAttribute('transform', 'translate(24 20)');
      this.tree.appendChild(t); this.tree.appendChild(gift);
      this.layer.appendChild(this.tree);
    }
    // by the end mark, on the first spot clear of every caption and step: below it, to the left, above (38 x 32 px)
    const W = 38, H = 32, x = end.x, y = end.y, r = end.r;
    const spots = [[x + r - 4, y + r + 8], [x - r - W + 4, y + r + 8], [x - r - W - 6, y - H / 2], [x - r - W + 4, y - r - H - 8],
      [x + r - 4, y - r - H - 8], [x + r - 4, y + r + 48]];
    const clear = ([x0, y0]) => !geo.captions.some((c) => c.x0 < x0 + W && c.x1 > x0 && c.y0 < y0 + H && c.y1 > y0)
      && !geo.nodes.some((n) => n.x - n.r < x0 + W && n.x + n.r > x0 && n.y - n.r < y0 + H && n.y + n.r > y0);
    const [tx, ty] = spots.find(clear) || spots[0];
    this.tree.setAttribute('transform', `translate(${tx.toFixed(1)} ${ty.toFixed(1)})`);
  }
}

// ---- ask the mascot ----------------------------------------------------------------------------------------------
// A click on the mascot opens an input line by it; the question goes to the map server (POST /api/ask), the mascot
// walks to the step the question is about and reads there; when the answer is ready it glows (an aura and a "!"; off
// screen, a tab at the graph's edge). A click opens the answer by the mascot (docked at the right edge when the mascot
// is too close to it): the steps it names are numbered and ringed on the graph, and a field below asks the next
// question. Without a model, a long silence of a working agent shows a pill by the now line. A map server that takes
// no questions (an older one) leaves all of it out.
const ASK_POLL = 1500, FACTS_POLL = 15000, SILENCE_MIN = 3;   // ms, ms, minutes
const KEEP_GAP = 16, KEEP_EDGE = 8;   // px between a docked answer and what it is about; from the names' column
const ASK_HINTS = ['Is the run stuck?', 'What is the coder doing?', 'What did the helpers do?'];

function h(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
// A ring's number: by one of its ring's corners, the top right first and then the nearest others ([x, y]: right or
// left, top or bottom); its box there, for a ring of radius r around (x, y) and a number w by h.
const CORNERS = [[1, -1], [1, 1], [-1, -1], [-1, 1]];
function tagBox(x, y, r, w, hgt, [sx, sy]) {
  const left = sx > 0 ? x + r - 4 : x - r + 4 - w, top = sy < 0 ? y - r - 9 : y + r + 9 - hgt;
  return [left, top, left + w, top + hgt];
}

class Ask {
  constructor(m) {
    this.m = m; this.api = null; this.enabled = null; this.pending = null; this.ready = null; this.open = null;
    this.els = {}; this.rings = []; this.ringed = []; this.facts = null; this.pollTimer = 0; this.factsTimer = 0; this.tick = 0; this.openedAt = 0;
    this.silenceMin = SILENCE_MIN;
    document.addEventListener('visibilitychange', () => this.schedule());
  }

  // Whether this map server takes questions: an older server does not (its /api/map says nothing of it, and a 404
  // here says the same); anything else is asked again a moment later.
  connect(takes, api, tries = 0) {
    this.api = api;
    if (!takes) { this.enabled = false; this.label(); return; }
    this.api.get('/api/ask').then((data) => {
      this.enabled = true;
      this.last = (data.asks || []).filter((a) => a.state === 'answered').slice(-1)[0] || this.last || null;
      const last = (data.asks || []).slice(-1)[0];
      if (last && last.state === 'reading' && !this.pending) { this.pending = last; this.m.askGo(this.standIn(last.where)); this.poll(); }
      this.label();
      this.schedule();
    }).catch((err) => {
      if (/404/.test(String(err && err.message))) { this.enabled = false; this.label(); return; }
      if (tries < 20) window.setTimeout(() => this.connect(true, api, tries + 1), 1000 + 500 * tries);
    });
  }

  host() { const svg = this.m.graph.svg; return svg && svg.parentNode; }
  area() { return document.getElementById('graphArea'); }

  // The click area over the sprite (the sprite itself stays out of the pointer's way).
  ensureHit() {
    const host = this.host();
    if (!host) return null;
    if (!this.els.hit) {
      const hit = h('button', 'mascotHit');
      hit.type = 'button';
      hit.addEventListener('click', (e) => { e.stopPropagation(); this.clicked(); });
      hit.addEventListener('mouseenter', () => this.tip(true));
      hit.addEventListener('mouseleave', () => this.tip(false));
      this.els.hit = hit;
      this.label();
    }
    if (this.els.hit.parentNode !== host) host.appendChild(this.els.hit);
    // a scroll can take the mascot off screen (or bring it back) while an answer waits: the edge tab follows; the person
    // moving the view while the answer is docked: it stays where they put it (a scroll from before the answer opened,
    // whose event comes later, is no move: the view is where it was then)
    const box = this.m.graph.scroll;
    if (box && this.scrollBox !== box) {
      this.scrollBox = box;
      box.addEventListener('scroll', () => {
        const g = this.m.graph, k = this.keep;
        if (k && !k.moved && ((g.drag && g.drag.moved) || (!g.ownScroll() && Math.abs(box.scrollLeft - k.at[0]) + Math.abs(box.scrollTop - k.at[1]) > 1))) k.moved = true;
        if (this.ready || this.els.edge) this.edge();
      }, { passive: true });
    }
    return this.els.hit;
  }

  shown(on) { if (this.els.hit) this.els.hit.style.display = on ? '' : 'none'; if (!on) this.closeAll(); }

  // Where the sprite stands (graph coordinates), for what goes by it.
  spot() { const m = this.m, h0 = m.height(); return { x: m.x, y: m.y, top: m.y - h0, half: 7 * m.unit() }; }

  follow() {
    const hit = this.ensureHit();
    if (!hit) return;
    const p = this.spot();
    hit.style.transform = `translate(${Math.round(p.x - p.half)}px, ${Math.round(p.top)}px)`;
    hit.style.width = Math.round(2 * p.half) + 'px'; hit.style.height = Math.round(p.y - p.top + 2) + 'px';
    for (const key of ['tip', 'input', 'think']) if (this.els[key]) this.placeBy(this.els[key], key === 'think' ? 'right' : 'up');
    if (this.open && !this.open.docked) this.placePanel();
    this.edge();
  }

  // The part of the graph on screen, in its coordinates, a few pixels inside its edges.
  seen() {
    const v = this.m.view();
    return v ? { x0: v.x0 - 18, x1: v.x1 + 18, y0: v.y0 - 18, y1: v.y1 + 18 } : { x0: 4, x1: Infinity, y0: 4, y1: Infinity };
  }

  // By the mascot and always wholly on screen: "up" goes above it, or below it when the mascot stands too high for that
  // (the tail then points up); "right" goes at its right, or at its left near the right edge.
  placeBy(el, side) {
    const p = this.spot(), v = this.seen(), w = el.offsetWidth, hgt = el.offsetHeight;
    const fit = (top) => Math.round(Math.max(v.y0, Math.min(v.y1 - hgt, top)));
    if (side === 'right') {
      const flip = p.x + p.half + 12 + w > v.x1 && p.x - p.half - 12 - w >= v.x0;
      el.classList.toggle('left', !flip); el.classList.toggle('right', flip);
      el.style.left = Math.round(flip ? p.x - p.half - 12 - w : p.x + p.half + 12) + 'px';
      const top = fit(p.top + (p.y - p.top) / 2 - hgt / 2);
      el.style.top = top + 'px'; el.style.setProperty('--tailY', Math.round(p.top + (p.y - p.top) / 2 - top) + 'px');
      return;
    }
    const left = Math.round(Math.max(v.x0, Math.min(v.x1 - w, p.x - w / 2)));
    const above = p.top - hgt - 12, below = p.y + 14;
    const down = above < v.y0 && below + hgt <= v.y1;
    el.classList.toggle('below', down);
    el.style.left = left + 'px'; el.style.top = fit(down ? below : above) + 'px';
    el.style.setProperty('--tail', Math.round(Math.max(12, Math.min(w - 12, p.x - left))) + 'px');
  }

  tip(on) {
    if (this.els.tip) { this.els.tip.remove(); delete this.els.tip; }
    if (!on || this.els.input || this.open || this.enabled === null) return;
    const tip = h('div', 'askBubble askTip', this.says() || 'Ask me about this run');
    this.host().appendChild(tip); this.els.tip = tip; this.placeBy(tip, 'up');
  }

  // What the mascot has to say about its state (nothing when it only waits for a question): its hover tip, and the
  // name a screen reader gives its button.
  says() {
    const lost = this.lost();
    return lost === 'invalid' ? 'This page’s link is no longer valid: open the new one' : lost ? 'Not connected to the map server'
      : this.enabled === false ? 'This map server takes no questions: restart it to ask' : this.ready ? 'Bello has an answer: click to read it'
      : this.pending ? 'Bello is looking into your question' : '';
  }

  // The button's name follows the state (the page calls this too when its connection is lost or comes back).
  label() {
    const hit = this.els.hit, text = this.says() || 'Ask Bello about this run';
    if (hit && hit.getAttribute('aria-label') !== text) hit.setAttribute('aria-label', text);
  }

  lost() { return this.api && this.api.lost ? this.api.lost() : ''; }

  // Esc closes one thing at a time, the one opened last (app.js closeTopmost): when the input line or the answer was
  // opened, while one of them is open (0 otherwise); and closing it.
  shownAt() { return this.els.input || this.open ? this.openedAt : 0; }
  escape() {
    if (!this.els.input && !this.open) return false;
    this.closeAll();
    return true;
  }

  clicked() {
    this.tip(false);
    if (this.enabled === false || !this.api || this.lost()) { this.tip(true); return; }
    if (this.ready) { this.showAnswer(this.ready); return; }
    if (this.pending) return;
    this.input();
  }

  // ---- the input line by the mascot ----
  input(followUp = null) {
    this.closeAll();
    const box = h('div', 'askBubble askInput');
    const field = h('div', 'askField'), input = h('input', 'askText'), send = h('button', 'askSend', '↵');
    input.type = 'text'; input.placeholder = 'Ask about this run…'; input.maxLength = 500; send.type = 'button'; send.title = 'Ask';
    field.append(input, send);
    const hints = h('div', 'askHints');
    for (const q of ASK_HINTS) { const b = h('button', 'askHint', q); b.type = 'button'; b.addEventListener('click', () => this.submit(q, followUp)); hints.appendChild(b); }
    const note = h('div', 'askNote', 'Enter to ask · Esc to close · reads the run and the project, changes nothing');
    box.append(field, hints);
    if (this.last && !followUp) {
      // the last answer stays reachable once read
      const q = String(this.last.question || ''), again = h('button', 'askHint askLast', 'Last answer: ' + (q.length > 42 ? q.slice(0, 41) + '…' : q));
      again.type = 'button'; again.addEventListener('click', () => this.showAnswer(this.last));
      box.appendChild(again);
    }
    box.appendChild(note);
    const go = () => { if (input.value.trim()) this.submit(input.value.trim(), followUp); };
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); go(); } });
    send.addEventListener('click', go);
    this.host().appendChild(box); this.els.input = box; this.openedAt = performance.now(); this.placeBy(box, 'up');
    input.focus();
  }

  submit(question, followUp = null) {
    this.closeAll();
    this.api.post('/api/ask', { question, follow_up_of: followUp }).then((data) => {
      this.pending = data.ask; this.ready = null;
      this.label();
      this.m.askGo(this.standIn(this.pending.where));
      this.think();
      this.poll();
    }).catch((err) => { this.ready = { question, state: 'failed', error: /409/.test(String(err)) ? 'Bello is still answering the last question' : 'the map server did not take the question' }; this.label(); this.m.askReady(); this.edge(); });
  }

  // ---- walking and reading ----
  think() {
    if (!this.pending) { if (this.els.think) { this.els.think.remove(); delete this.els.think; } return; }
    let el = this.els.think;
    if (!el) { el = h('div', 'askBubble askThink left'); el.append(h('span', 'askDots'), h('span', 'askThinkText')); el.firstChild.innerHTML = '<i></i><i></i><i></i>'; this.host().appendChild(el); this.els.think = el; }
    const walking = this.m.mode === 'walk' || this.m.mode === 'pause' || this.m.mode === 'hop' || this.m.mode === 'fade';
    const secs = Math.max(0, Math.round((Date.now() - this.pendingSince()) / 1000));
    el.lastChild.textContent = walking ? 'Going to look into it' : 'Reading the record · ' + secs + ' s';
    this.placeBy(el, 'right');
  }

  pendingSince() { if (!this.sinceAt || this.sinceId !== this.pending.id) { this.sinceId = this.pending.id; this.sinceAt = Date.now(); } return this.sinceAt; }

  poll() {
    window.clearTimeout(this.pollTimer);
    if (!this.pending) return;
    this.pollTimer = window.setTimeout(() => {
      this.api.get('/api/ask').then((data) => {
        const entry = (data.asks || []).find((a) => this.pending && a.id === this.pending.id);
        if (entry && entry.state !== 'reading') {
          this.pending = null; this.think(); this.ready = entry;
          this.label();
          // the step the answer is about, or the drawn step that stands for it (a step inside a "…" group: its group)
          const to = this.standIn(entry.where);
          if (to && to !== this.m.home) this.m.askGo(to);
          this.m.askReady(); this.edge();
          return;
        }
        this.think();
        this.poll();
      }).catch(() => this.poll());
    }, ASK_POLL);
  }

  // ---- the answer ----
  showAnswer(entry) {
    this.closeAll(true);
    // opened: read, however the panel closes later (the aura and the "!" are for an answer not opened yet)
    if (entry.state === 'answered') this.last = entry;
    if (this.ready) this.ready = null;
    this.label();
    this.m.askOpen();
    this.edge();
    // the panel stands still (its tail, outside it, by the mascot) and what it says scrolls up and down inside it
    const panel = h('div', 'askBubble askPanel'), body = h('div', 'askBody');
    const close = h('button', 'askClose', '✕'); close.type = 'button'; close.title = 'Close'; close.addEventListener('click', () => this.finish());
    body.append(close, h('h4', null, entry.question));
    panel.appendChild(body);
    const secs = entry.ms != null ? Math.round(entry.ms / 1000) + ' s' : '';
    const tokens = entry.usage && entry.usage.input_total ? Math.round((entry.usage.input_total + (entry.usage.output || 0)) / 1000) + 'k tokens' : '';
    body.appendChild(h('div', 'askMeta', [entry.asked_at ? 'asked at ' + entry.asked_at : '', secs, tokens].filter(Boolean).join(' · ')));
    if (entry.state === 'failed') {
      body.appendChild(h('p', 'askAnswer askFail', 'I could not get an answer: ' + (entry.error || 'the model gave none') + '. Nothing was changed in the run.'));
      const row = h('div', 'askButtons'), again = h('button', 'askBtn primary', 'Try again'), other = h('button', 'askBtn', 'Ask something else');
      again.type = other.type = 'button';
      again.addEventListener('click', () => { const q = entry.question; this.finish(); this.submit(q); });
      other.addEventListener('click', () => { this.finish(); this.input(); });
      row.append(again, other); body.appendChild(row);
    } else {
      if ((entry.facts || []).length) { const chips = h('div', 'askFacts'); for (const f of entry.facts) chips.appendChild(h('span', 'askFact', f)); body.appendChild(chips); }
      for (const part of String(entry.answer || '').split(/\n\s*\n/)) if (part.trim()) body.appendChild(h('p', 'askAnswer', part.trim()));
      const named = this.named(entry.refs || []);
      if (named.length) {
        const list = h('div', 'askRefs');
        for (const ref of named) {
          const row = h('button', 'askRef');
          row.type = 'button';
          row.append(h('span', 'askRefN', String(ref.n)), h('span', 'askRefT', ref.title), h('span', 'askRefTime', ref.time));
          // that very step opens, and the graph brings the step that stands for it into view
          row.addEventListener('click', () => { if (this.api.select) this.api.select(ref.id); });
          list.appendChild(row);
        }
        body.appendChild(list);
        this.ring(this.drawnRefs(entry.refs || []));
      }
    }
    const field = h('div', 'askField'), input = h('input', 'askText'), send = h('button', 'askSend', '↵');
    input.type = 'text'; input.placeholder = 'Ask a follow-up…'; input.maxLength = 500; send.type = 'button';
    const go = () => { if (input.value.trim()) { const q = input.value.trim(), id = entry.id; this.finish(); this.submit(q, id); } };
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); go(); } });
    send.addEventListener('click', go);
    field.append(input, send); body.appendChild(field);
    this.open = { entry, panel, docked: false, refs: entry.state === 'answered' ? this.drawnRefs(entry.refs || []) : [] };
    this.openedAt = performance.now();
    this.placePanel();
  }

  // The drawn step that stands for a step: itself, else the one graph.nodeForRow gives (a step inside a "…" group: its
  // group; a helper's message: the step that received it; else the nearest drawn step of its row); '' when none is.
  standIn(id) {
    const net = this.m.net, g = this.m.graph;
    if (!id || !net) return '';
    const to = net.byId.has(id) ? id : (g.nodeForRow ? g.nodeForRow(id) : null);
    return to && net.byId.has(to) ? to : '';
  }

  // The steps an answer names, as drawn on the graph (each drawn step once, in order): the rings, numbered so.
  drawnRefs(ids) {
    const out = [];
    for (const id of ids) { const to = this.standIn(id); if (to && !out.includes(to)) out.push(to); }
    return out;
  }

  // The steps an answer names, each as itself, in the answer's order (at most 5): its own title (as the terminal gives
  // it), its own time, and the number of the ring that stands for it (steps one ring stands for share its number). A
  // step the page knows nothing of is left out.
  named(ids) {
    const g = this.m.graph, model = g.model, rings = this.drawnRefs(ids), out = [];
    for (const id of ids) {
      const row = model.byId.get(id), n = rings.indexOf(this.standIn(id)) + 1;
      if (!row || !n || out.length >= 5 || out.some((x) => x.id === id)) continue;
      // drawn as itself, it has its time on the map (a review's at its end, as the answer gives it); with no node of its
      // own, its row's start, as the terminal gives it
      const own = this.m.net.byId.get(id), timeLabel = g.handlers && g.handlers.timeLabel;
      const time = own && own.step && own.step.t != null && timeLabel ? timeLabel(own.step.t) : timeText(model, row.t0);
      out.push({ id, n, time, title: this.api && this.api.title ? this.api.title(row) : model.title(row) });
    }
    return out;
  }

  // By the mascot (at its right, else at its left) or docked at the graph's top right: whichever hides fewest of the
  // steps it names (by the mascot when even); always docked when the mascot stands too close to the right edge.
  placePanel() {
    const o = this.open, m = this.m, v = m.view(), p = this.spot();
    if (!o || !v) return;
    const host = this.host(), area = this.area();
    if (!o.panel.parentNode) host.appendChild(o.panel);
    o.panel.style.maxHeight = Math.max(180, Math.round(v.y1 - v.y0 + 24)) + 'px';
    const width = 400, now = performance.now(), tall = o.panel.offsetHeight || 400;
    const hb = host.getBoundingClientRect(), ab = area.getBoundingClientRect();
    const refs = (o.refs || []).map((id) => m.nodeAt(id, now)).filter(Boolean).map((at) => ({ x: hb.left + at.x, y: hb.top + at.y }));
    const hides = (x0, y0) => refs.filter((q) => q.x >= x0 - 14 && q.x <= x0 + width + 14 && q.y >= y0 - 14 && q.y <= y0 + tall + 14).length;
    const top = Math.max(v.y0, Math.min(v.y1 - tall, p.top + (p.y - p.top) / 2 - tall * 0.55));
    const rightRoom = v.x1 + 20 - (p.x + p.half + 26), leftRoom = p.x - p.half - 26 - (v.x0 - 20);
    const docked = { side: '', hidden: hides(ab.right - 12 - width, ab.top + 12) + 0.5 };
    let best = docked;
    if (rightRoom >= width) {
      const choices = [{ side: 'right', hidden: hides(hb.left + p.x + p.half + 26, hb.top + top) }];
      if (leftRoom >= width) choices.push({ side: 'left', hidden: hides(hb.left + p.x - p.half - 26 - width, hb.top + top) });
      best = [...choices, docked].reduce((a, b) => (b.hidden < a.hidden ? b : a));
    }
    const side = best.side, parent = side ? host : area;
    if (o.panel.parentNode !== parent) parent.appendChild(o.panel);
    o.docked = !side;
    o.panel.classList.toggle('docked', !side); o.panel.classList.toggle('left', side === 'right'); o.panel.classList.toggle('right', side === 'left');
    if (!side) { o.panel.style.left = ''; o.panel.style.top = ''; o.panel.style.maxHeight = ''; this.keepClear(); return; }
    o.panel.style.left = Math.round(side === 'right' ? p.x + p.half + 26 : p.x - p.half - 26 - width) + 'px';
    o.panel.style.top = Math.round(top) + 'px';
    o.panel.style.setProperty('--tailY', Math.round(p.top + (p.y - p.top) / 2 - top) + 'px');
  }

  ring(ids) {
    this.unring();
    const host = this.host(), now = performance.now();
    ids.forEach((id, i) => {
      if (!this.m.nodeAt(id, now)) return;
      const ring = h('div', 'askRing'), tag = h('div', 'askRingN', String(i + 1));
      host.append(ring, tag); this.rings.push(ring, tag); this.ringed.push({ id, ring, tag, corner: CORNERS[0], w: 0, h: 0 });
    });
    this.corners();
    this.placeRings(now);
  }

  // The corner of its ring where each number stands: the top right (as the design has it), else the nearest other
  // corner where it covers nothing that is read on the graph (the words and the times, the count by a "…" group, a
  // step drawn as a mark or a big ring and the snow cap on it, another ring or number), else the top right after all.
  // Worked out from the layout, not from where things are on their way: the same layout and the same answer give
  // the same corners, and they stay while the graph or the view moves.
  corners() {
    const g = this.m.graph, geo = g.geo, net = this.m.net;
    if (!geo || !net || !this.ringed.length) return;
    const fs = geo.FS.tag, ringed = new Set(this.ringed.map((e) => e.id));
    // (words as they are drawn: their first line reaches a pixel over the box the layout gives them, which keeps 2.5 px
    // more under them)
    const read = geo.captions.map((c) => [c.x0, c.y0 - 1, c.x1 + 1, c.y1 - 2.5]);
    for (const m of geo.ruler) read.push([m.x - 24, m.y - 11, m.x + 24, m.y + 3]);
    if (geo.now) {
      read.push([geo.now.x - 26, geo.now.ya - 18, geo.now.x + 26, geo.now.ya]);
      const next = geo.now.next;
      if (next) read.push([next.x, next.y - 0.7 * fs, next.x + g.measure(next.text, '400 11px sans-serif'), next.y + 0.7 * fs]);
    }
    for (const n of geo.nodes) {
      if (n.inline) read.push([n.x + n.inline.dx, n.y - 0.7 * fs, n.x + n.inline.dx + n.inline.w, n.y + 0.7 * fs]);
      const rec = g.nodeRecs.get(n.id);
      // (its snow cap stands on its top in the New Year mood)
      if (rec && (rec.mark || rec.mile) && !ringed.has(n.id)) read.push([n.x - n.r, n.y - n.r - 4, n.x + n.r, n.y + n.r]);
    }
    const rings = this.ringed.map((e) => { const n = net.byId.get(e.id), r = n ? (n.r || 8) + 3 : 0; return n ? [n.x - r, n.y - r, n.x + r, n.y + r, e.id] : null; });
    // (more than a pixel each way: a number may touch what is beside it)
    const over = (a, b) => a[0] < b[2] - 1 && b[0] < a[2] - 1 && a[1] < b[3] - 1 && b[1] < a[3] - 1;
    const placed = [];
    for (const e of this.ringed) {
      const n = net.byId.get(e.id);
      e.w = e.tag.offsetWidth; e.h = e.tag.offsetHeight;
      if (!n) { e.corner = CORNERS[0]; continue; }
      const r = (n.r || 8) + 3, box = (c) => tagBox(n.x, n.y, r, e.w, e.h, c);
      const clear = (b) => b[0] >= 0 && b[1] >= 0 && !read.some((o) => over(b, o)) && !placed.some((o) => over(b, o))
        && !rings.some((o) => o && o[4] !== e.id && over(b, o));
      e.corner = CORNERS.find((c) => clear(box(c))) || CORNERS[0];
      placed.push(box(e.corner));
    }
  }

  // Each ring where its step is drawn just now, its number at its corner: it goes along with its step while the graph
  // moves (graph.js calls it at every frame through the mascot's).
  placeRings(now) {
    for (const { id, ring, tag, corner, w, h: th } of this.ringed) {
      const at = this.m.nodeAt(id, now);
      if (!at) continue;
      const r = (at.n.r || 8) + 3, left = Math.round(at.x - r) + 'px', top = Math.round(at.y - r) + 'px';
      if (ring.style.left !== left || ring.style.top !== top || ring.style.width !== 2 * r + 'px') {
        Object.assign(ring.style, { left, top, width: 2 * r + 'px', height: 2 * r + 'px' });
        const b = tagBox(at.x, at.y, r, w, th, corner);
        Object.assign(tag.style, { left: Math.round(b[0]) + 'px', top: Math.round(b[1]) + 'px' });
      }
    }
  }

  unring() { for (const e of this.rings) e.remove(); this.rings = []; this.ringed = []; }

  // ---- the docked answer never hides what it is about ----
  // Docked at the graph's right, the panel lies over the graph: the view moves the drawing left as far as the mascot,
  // each ring with its number and the words of those steps need to stand clear of it (and of the step panel where that
  // too lies over the graph), but not so far that a ring or the mascot leaves the view at the left (the mascot comes
  // first); not at all when nothing is under it. It moves the way the page moves its view (graph.js glideTo), at once
  // when nothing may move, and again after a new layout or another size until the person moves the view; Follow keeps
  // to it meanwhile (graph.js setCover).
  keepClear(instant = still()) {
    const o = this.open, g = this.m.graph, box = g.scroll;
    if (!o || !o.docked || !box || !g.geo || !o.panel.isConnected) return;
    if (!this.keep) this.keep = { was: g.aim(), at: [box.scrollLeft, box.scrollTop], moved: false };
    const bb = box.getBoundingClientRect(), hb = this.host().getBoundingClientRect(), pr = o.panel.getBoundingClientRect();
    const x0 = bb.left + box.clientLeft + g.headWidth(), right = bb.left + box.clientLeft + box.clientWidth;
    const top = bb.top + box.clientTop, bottom = top + box.clientHeight;
    // what lies over the graph, each from its left edge on to the right: the answer, and the step panel over a narrow window
    const over = [[pr.left - KEEP_GAP, pr.top - KEEP_GAP, pr.bottom + KEEP_GAP]];
    const step = document.getElementById('panel');
    if (step && !step.hidden) {
      const sr = step.getBoundingClientRect();
      if (sr.width && sr.left < right && sr.right > x0) over.push([sr.left - KEEP_GAP, sr.top, sr.bottom]);
    }
    // for each thing: the least scroll that takes it left of all that lies over it, and the most that leaves it right of
    // the names' column
    let all = -Infinity, core = -Infinity, coreSeen = Infinity, mascot = -Infinity, mascotSeen = Infinity;
    for (const b of this.about()) {
      const y0 = hb.top + b.y0, y1 = hb.top + b.y1;
      if (y1 <= top || y0 >= bottom) continue;  // above or below the view: no move to the side shows it
      let need = -Infinity;
      for (const [left, t, btm] of over) if (y1 > t && y0 < btm) need = Math.max(need, b.x1 + x0 - left);
      const seen = b.x0 - KEEP_EDGE;
      all = Math.max(all, need);
      if (b.core) { core = Math.max(core, need); coreSeen = Math.min(coreSeen, seen); }
      if (b.mascot) { mascot = need; mascotSeen = seen; }
    }
    // all of it if every ring and the mascot stay in view; else the rings and the mascot; else as many as leave the
    // mascot in view; none when even the mascot finds no room
    const goal = mascot > mascotSeen ? -Infinity : Math.max(Math.min(all, coreSeen), Math.min(core, mascotSeen));
    g.setCover(right - (pr.left - KEEP_GAP), goal);
    if (g.follow) g.followNow(instant);
    else if (!this.keep.moved && goal > g.aim() + 0.5) g.glideTo(goal, instant, true);
  }

  // What the answer is about, where the layout puts it (graph coordinates): the mascot, each ring with its number, and
  // the words of those steps and of the mascot's.
  about() {
    const m = this.m, net = m.net, geo = m.graph.geo, out = [];
    if (!net || !geo) return out;
    const home = m.mode === 'sit' ? net.byId.get(m.home) : null, half = 7 * m.unit();
    const seat = home && m.seatAt && m.seatAt.id === home.id ? { x: home.x + m.seatAt.dx, y: home.y + m.seatAt.dy } : { x: m.x, y: m.y };
    out.push({ core: true, mascot: true, x0: seat.x - half, y0: seat.y - m.height(), x1: seat.x + half, y1: seat.y });
    const ids = (this.open && this.open.refs) || [], ringed = new Map(this.ringed.map((e) => [e.id, e]));
    for (const id of ids) {
      const n = net.byId.get(id), e = ringed.get(id);
      if (!n) continue;
      // the ring (a 3 px line outside its box) and its number at its corner, as ring() puts them
      const r = (n.r || 8) + 3, b = tagBox(n.x, n.y, r, e ? e.w : 14, e ? e.h : 13, e ? e.corner : CORNERS[0]);
      out.push({ core: true, x0: n.x - r - 3, y0: n.y - r - 3, x1: n.x + r + 3, y1: n.y + r + 3 });
      out.push({ core: true, x0: b[0], y0: b[1], x1: b[2], y1: b[3] });
    }
    for (const c of geo.captions) if (ids.includes(c.id) || (home && c.id === home.id)) out.push({ x0: c.x0, y0: c.y0, x1: c.x1, y1: c.y1 });
    return out;
  }

  // The docked answer goes: the view returns to where it was (with Follow on, to where Follow keeps it), unless the
  // person moved it meanwhile; then it stays where they put it.
  release() {
    const k = this.keep, g = this.m.graph;
    this.keep = null;
    if (!k || !g.scroll) return;
    g.setCover(0, 0);
    if (g.follow) g.followNow(still());
    else if (!k.moved) g.glideTo(k.was, still(), true);
    g.trimRoom();
  }

  // The answer waits while the mascot is off screen: a tab at the graph's edge, at its height, pointing its way.
  edge() {
    const m = this.m, show = !!this.ready && !this.open && m.show && !m.inView(performance.now());
    if (!show) { if (this.els.edge) { this.els.edge.remove(); delete this.els.edge; } return; }
    let tab = this.els.edge;
    if (!tab) {
      tab = h('button', 'askEdge'); tab.type = 'button';
      tab.addEventListener('click', () => { const box = m.graph.scroll, hw = m.graph.headWidth ? m.graph.headWidth() : 0;
        box.scrollLeft = Math.max(0, m.x - (box.clientWidth - hw) / 2); box.scrollTop = Math.max(0, m.y - box.clientHeight / 2);
        window.setTimeout(() => this.showAnswer(this.ready), 60); });
      this.area().appendChild(tab); this.els.edge = tab;
    }
    const v = m.view(), left = v && m.x < v.x0;
    tab.textContent = left ? '← Bello has an answer' : 'Bello has an answer →';
    tab.classList.toggle('left', left);
    tab.style.top = Math.round(Math.max(8, Math.min(this.area().clientHeight - 40, m.y - (m.graph.scroll ? m.graph.scroll.scrollTop : 0) - 14))) + 'px';
  }

  finish() {
    this.closeAll();
    this.ready = null;
    this.label();
    if (!this.pending && this.m.asking) this.m.askDone();
    this.edge();
  }

  closeAll(keepReady = false) {
    for (const key of ['tip', 'input']) if (this.els[key]) { this.els[key].remove(); delete this.els[key]; }
    if (this.open) {
      this.open.panel.remove(); this.open = null; this.unring(); this.release();
      if (!this.pending && !this.ready && this.m.asking === 'open') this.m.askDone();
    }
    if (!keepReady) this.edge();
  }

  // ---- the silence hint: no model, Bello's facts every 15 s while the page is seen ----
  schedule() {
    window.clearTimeout(this.factsTimer);
    if (!this.enabled || document.hidden || !this.api) return;
    this.api.get('/api/facts').then((f) => { this.facts = f; this.silence(); }).catch(() => {}).finally(() => {
      window.clearTimeout(this.factsTimer);
      if (!document.hidden) this.factsTimer = window.setTimeout(() => this.schedule(), FACTS_POLL);
    });
  }

  silence() {
    const f = this.facts, geo = this.m.graph.geo, host = this.host();
    const agent = f && !f.ended ? (f.agents || []).find((a) => a.working && a.waiting_for_model && (a.waiting_minutes || 0) >= this.silenceMin) : null;
    const row = agent && geo ? geo.rows.find((r) => r.agent.id === agent.id) : null;
    if (!agent || !row || !geo.now || !host) { if (this.els.silence) { this.els.silence.remove(); delete this.els.silence; } return; }
    let pill = this.els.silence;
    if (!pill) { pill = h('div', 'askSilence'); pill.append(h('span', 'dot'), h('span', 'askSilenceText')); this.els.silence = pill; }
    if (pill.parentNode !== host) host.appendChild(pill);
    const who = agent.role === 'coder' ? 'Coder' : (agent.name || 'Agent');
    const alive = agent.process_alive === true ? ' · process alive' : agent.process_alive === false ? ' · process gone' : '';
    pill.lastChild.textContent = `${who} thinking ${Math.round(agent.waiting_minutes)} min${alive}`;
    pill.classList.toggle('gone', agent.process_alive === false);
    pill.style.left = Math.round(geo.now.x + 8) + 'px'; pill.style.top = Math.round(row.y - 24) + 'px';
  }

  // A new layout: rings, the pill and what stands by the mascot go along, and a docked answer keeps clear of what it is
  // about (at once when the layout was shown at once: another size, Fit, a jump in time).
  synced() {
    if (this.open && this.open.entry.refs) { this.open.refs = this.drawnRefs(this.open.entry.refs); this.ring(this.open.refs); }
    if (this.open && this.open.docked) this.keepClear(still() || this.m.graph.jumped);
    if (this.facts) this.silence();
    if (this.pending) this.think();
    this.follow();
  }
}

let mascot = null;

// The page puts it on the graph (app.js).
export function attachMascot(graph, show = true) {
  if (mascot) return mascot;
  mascot = new Mascot(graph);
  mascot.show = !!show;
  mascot.holiday = new Holiday(graph);
  mascot.ask = new Ask(mascot);
  Object.defineProperty(graph, 'mascot', { value: mascot, enumerable: false });  // out of the way of a by-value read of the graph
  return mascot;
}

// The panel shows a view (panel.js, one call): the mascot's line at its top when it sits on the open step.
export function mascotPanel(root, mode, target) {
  if (mascot) mascot.panelHook(root, mode, target);
}
