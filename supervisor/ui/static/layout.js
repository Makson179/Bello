// The run graph's geometry: time runs left to right, one lane per agent.
//
// X is piecewise linear over the distinct times of what is drawn: a gap of up to 10 s is linear at
// 6 px per second (zoom 1), a longer one is compressed logarithmically (compress()); minor steps
// take no time of their own. A pass in time order then applies constraints, each by moving that time's anchor (and so
// everything after it) to the right: room between a lane's steps, an edge's target right of its
// source, a command's result right of its strand, labels that do not overlap labels, nodes or
// strands. Only anchors move, so time stays monotonic and work at the same moment stays aligned.
//
// Lanes: a graph that needs less height than its area (``room``) spreads its lanes and sits in
// the middle of it (laneLines).
//
// No DOM here: the page passes a ``measure(text)`` function; tests call the same code.

export const ZOOMS = [0.3, 0.45, 0.6, 0.8, 1, 1.3, 1.7];
export const BASE_PPS = 6;
export const LABEL_W = 130;
export const LABEL_LINES = 3;
export const LABEL_LINE = 15;
export const LABEL_MIN_ZOOM = 0.8;
const LEFT = 40;            // the first anchor, right of the lane heads
const TOP = 64;             // the first lane's line (the ruler and stage names are above it)
const LINEAR = 10;          // seconds drawn as they are
const LOG_SCALE = 2;        // beyond them, LINEAR + LOG_SCALE · ln(1 + (gap − LINEAR) / LOG_SCALE) seconds
const KEY_GAP = 30, SMALL_GAP = 15, TICK_GAP = 10, EDGE_GAP = 18;
const QUEUED_RISE = 16, QUEUED_DOTS = 14;   // a queued command's rise, then at least this much of its dotted wait
const STRAND_RISE = 24, STRAND_STEP = 13;
export const GAP_STRETCH = 1.4;    // how much the gaps between lanes may grow to fill the graph's area
const PAD_X = 6, PAD_Y = 2;
const MONO = 0.61;          // the advance of the page's monospace font, per pixel of its size
const WORDS_FONT = 9.5, CHIP_FONT = 10.5, CHIP_EXTRA = 36;   // .gTiny, .gChipText; the chip's ring, gap and padding
const CHIP_AT = 0.42;       // where on the taper the chip sits

// Time on the axis: a gap of up to LINEAR seconds as it is; beyond, logarithmic, so a wait of minutes takes
// about as much room as a few seconds of work (1 min: 17 s, 5 min: 20 s). The slope is 1 on both sides of
// the knee, so nothing jumps there.
export function compress(gap) {
  return gap <= LINEAR ? gap : LINEAR + LOG_SCALE * Math.log(1 + (gap - LINEAR) / LOG_SCALE);
}

const r3 = (t) => Math.round(t * 1000) / 1000;

// A step's words: one line when they fit, else wrapped at spaces into lines of at most LABEL_W
// (as the browser wraps them), at most LABEL_LINES lines.
export function labelSize(text, measure) {
  const width = Math.ceil(measure(text || '')) + 10;
  if (width <= LABEL_W) return { w: Math.max(24, width), h: LABEL_LINE + 2, lines: 1 };
  let lines = 1, line = '';
  for (const word of String(text).split(/\s+/)) {
    const next = line ? line + ' ' + word : word;
    // measure() includes the label's padding; a pixel to spare against rounding.
    if (line && Math.ceil(measure(next)) + 1 > LABEL_W) {
      lines += 1;
      line = word;
    } else line = next;
    // A word wider than a line breaks inside itself (overflow-wrap: anywhere).
    while (Math.ceil(measure(line)) + 1 > LABEL_W && line.length > 1) {
      lines += 1;
      line = line.slice(Math.max(1, Math.floor(line.length * (LABEL_W - 9) / measure(line))));
    }
  }
  lines = Math.min(LABEL_LINES, lines);
  return { w: LABEL_W, h: LABEL_LINE * lines + 2, lines };
}

export function kb(bytes) {
  if (bytes == null) return '?';
  if (bytes >= 1024 * 1024) return (bytes / 1024 / 1024).toFixed(1) + ' MB';
  return (bytes / 1024).toFixed(1) + ' KB';
}

// The small words above a strand: its command, its wait for a slot, its result.
export function strandWords(k, tNow = Infinity) {
  let text = k.label || '';
  if (k.q != null) text += k.t0 == null || tNow < k.t0 ? '  queued' : '  waited ' + (k.t0 - k.q).toFixed(1) + ' s';
  if (k.t1 != null) {
    const pill = ((k.row || {}).p || []).find((p) => p[1] === 'ok' || p[1] === 'fail');
    if (pill) text += ' · ' + pill[0];
  }
  return text.trim();
}

// The log distiller's chip on a taper: what it read and what it kept (and how long it took, when that shows).
export function chipText(k) {
  return ((k.row || {}).k === 'exec' ? 'log ' : 'output ') + kb(k.taper[0]) + ' → ' + kb(k.taper[1])
    + (k.took >= 1 ? ' · ' + k.took.toFixed(1) + ' s' : '');
}

// Where a strand's words and its chip are drawn (the page draws them from the same numbers).
export function strandBoxes(k, geo, withLabels) {
  const boxes = [];
  const words = withLabels ? strandWords(k) : '';
  if (words) {
    const x = geo.xs0 + 4;
    boxes.push({ x0: x, x1: x + words.length * WORDS_FONT * MONO, y0: geo.yk - 12, y1: geo.yk - 1, words: true });
  }
  if (geo.chip) {
    const x = geo.chip[0] - 10;
    boxes.push({ x0: x, x1: x + CHIP_EXTRA + chipText(k).length * CHIP_FONT * MONO, y0: geo.chip[1] - 10, y1: geo.chip[1] + 10, chip: true });
  }
  return boxes;
}

export function overlaps(a, b) {
  return a.x0 < b.x1 + PAD_X && b.x0 < a.x1 + PAD_X && a.y0 < b.y1 + PAD_Y && b.y0 < a.y1 + PAD_Y;
}

function labelBox(x, y, size, side, gap) {
  const x0 = x - 10;
  return side === 'above'
    ? { x0, x1: x0 + size.w, y0: y - gap - size.h, y1: y - gap, w: size.w, h: size.h, side }
    : { x0, x1: x0 + size.w, y0: y + gap, y1: y + gap + size.h, w: size.w, h: size.h, side };
}

// Where each lane's line is: lanes are stacked with room above (strands, labels) and below (labels).
export function laneLines(lanes, room) {
  // The gaps between lane lines, the room above the first (ruler, stage names) and below the last.
  const gaps = lanes.map((lane, i) => (i > 0 ? lane.top + lanes[i - 1].bottom : 0));
  const last = lanes[lanes.length - 1];
  const tail = (last ? last.bottom : 40) + 30;
  const inner = gaps.reduce((a, b) => a + b, 0);
  const natural = TOP + inner + tail;
  // A graph that needs less than its area: the gaps grow (up to GAP_STRETCH times), and what is
  // still left goes half above and half below, so the lanes sit in the middle. Else as they are.
  let factor = 1, offset = 0;
  if (room && room > natural) {
    const spare = room - natural;
    const grow = Math.min(spare, inner * (GAP_STRETCH - 1));
    factor = inner > 0 ? 1 + grow / inner : 1;
    offset = Math.floor((spare - grow) / 2);
  }
  const y = {};
  let cur = TOP + offset;
  lanes.forEach((lane, i) => {
    cur += gaps[i] * factor;
    y[lane.id] = Math.round(cur);
  });
  const height = room && room > natural ? room : natural;
  return { y, height, fit: { room: room || 0, natural, factor, offset } };
}

// Strand levels: commands of a batch stack one level each; long single commands take the lowest free one.
export function strandLevels(strands) {
  const busy = new Map();  // lane -> [level end times]
  const sorted = strands.slice().sort((a, b) => a.s - b.s);
  const levels = new Map();
  for (const k of sorted) {
    if (k.level != null) { levels.set(k.id, k.level); continue; }
    const ends = busy.get(k.lane) || [];
    let level = ends.findIndex((end) => end != null && end <= k.s);
    if (level < 0) level = ends.length;
    ends[level] = k.t1 == null ? Infinity : k.t1 + 0.5;
    busy.set(k.lane, ends);
    levels.set(k.id, level);
  }
  return levels;
}

/**
 * scene: { lanes: [{id, top, bottom, collapsed, side}], nodes: [{id, lane, t, key, r, tick, free, level, label,
 *          side, after, afterT, afterGap, gap}], edges: [{from, to}], strands: [{id, lane, level, s, t0 (null while it
 *          waits for a slot), t1, batch, to}],
 *          times: [extra anchor times], end: last time drawn }
 * options: { zoom, labels (bool), measure(text) -> px }
 */
export function layout(scene, { zoom = 1, labels = true, measure, room = 0 }) {
  const z = zoom;
  const pps = BASE_PPS * z;
  const spacing = Math.min(1, z);
  // Milestones carry their words at every zoom; important steps and the strands' words from 80 %.
  const withLabels = labels && z >= LABEL_MIN_ZOOM;
  const lines = laneLines(scene.lanes, room);
  const laneY = lines.y;
  const laneById = new Map(scene.lanes.map((lane) => [lane.id, lane]));

  // Anchors: every distinct time of what is drawn.
  const set = new Set();
  const add = (t) => { if (t != null && isFinite(t)) set.add(r3(t)); };
  for (const n of scene.nodes) { add(n.t); add(n.afterT); }
  for (const k of scene.strands) { add(k.s); add(k.t0); add(k.t1); }
  for (const t of scene.times || []) add(t);
  add(scene.start);
  if (!set.size) add(0);
  const T = Array.from(set).sort((a, b) => a - b);
  const index = new Map(T.map((t, i) => [t, i]));
  const base = new Float64Array(T.length);
  base[0] = LEFT;
  // The time between "major" anchors is compressed; minor steps (a supervision agent's compactions, the
  // checks' ticks) take no time of their own: they stand where they fall inside that compressed gap (the
  // spacing rules below still keep them apart). A review of minutes with a dozen compactions stays short.
  const major = new Set([T[0]]);
  for (const n of scene.nodes) if (!n.minor) { major.add(r3(n.t)); if (n.afterT != null) major.add(r3(n.afterT)); }
  for (const k of scene.strands) { for (const t of [k.s, k.t0, k.t1]) if (t != null && isFinite(t)) major.add(r3(t)); }
  for (const t of scene.times || []) if (t != null && isFinite(t)) major.add(r3(t));
  let lastMajor = 0;
  for (let i = 1; i < T.length; i++) {
    if (!major.has(T[i])) continue;
    base[i] = base[lastMajor] + compress(T[i] - T[lastMajor]) * pps;
    for (let j = lastMajor + 1; j < i; j++) {
      base[j] = base[lastMajor] + (T[j] - T[lastMajor]) / (T[i] - T[lastMajor]) * (base[i] - base[lastMajor]);
    }
    lastMajor = i;
  }
  // Minor steps after the last major one (a live run): measured from it, as they will be once another comes.
  for (let j = lastMajor + 1; j < T.length; j++) base[j] = base[lastMajor] + compress(T[j] - T[lastMajor]) * pps;

  const groups = new Map();
  for (const n of scene.nodes) {
    const i = index.get(r3(n.t));
    if (i == null) continue;
    let list = groups.get(i);
    if (!list) { list = []; groups.set(i, list); }
    list.push(n);
  }
  const levels = strandLevels(scene.strands);
  const strandAt = new Map();
  const queuedRun = new Map();  // a command's start anchor -> the anchors where it was queued
  for (const k of scene.strands) {
    const i = index.get(r3(k.s));
    if (i == null) continue;
    let list = strandAt.get(i);
    if (!list) { list = []; strandAt.set(i, list); }
    list.push(k);
    const j = k.q != null && k.t0 != null ? index.get(r3(k.t0)) : null;
    if (j != null && j > i) {
      if (!queuedRun.has(j)) queuedRun.set(j, []);
      queuedRun.get(j).push(i);
    }
  }
  // Which way a node's edges to other lanes go: its label faces away from them.
  const dir = new Map();
  const nodeById = new Map(scene.nodes.map((n) => [n.id, n]));
  const laneIndex = new Map(scene.lanes.map((lane, i) => [lane.id, i]));
  for (const e of scene.edges) {
    const a = nodeById.get(e.from), b = nodeById.get(e.to);
    if (!a || !b) continue;
    const ia = laneIndex.get(a.lane), ib = laneIndex.get(b.lane);
    if (ia == null || ib == null || ia === ib) continue;
    const da = dir.get(a.id) || {}, db = dir.get(b.id) || {};
    da[ib > ia ? 'down' : 'up'] = true;
    db[ia > ib ? 'down' : 'up'] = true;
    dir.set(a.id, da); dir.set(b.id, db);
  }
  const lastLabel = new Map();  // lane -> its last words placed
  const sides = (n, at) => {
    if (n.side) return [n.side];
    const lane = laneById.get(n.lane);
    if (lane && lane.side) return [lane.side];
    const d = dir.get(n.id) || {};
    if (d.down && !d.up) return ['above', 'below'];
    if (d.up && !d.down) return ['below', 'above'];
    // While the lane's previous words still reach here, the other side first: the two steps stand closer.
    const prev = lastLabel.get(n.lane);
    if (prev && prev.x1 + PAD_X > at - 10) return prev.side === 'below' ? ['above', 'below'] : ['below', 'above'];
    return ['below', 'above'];
  };

  const xs = new Float64Array(T.length);
  const pos = new Map(), labs = new Map(), lastX = new Map();
  let active = [];          // obstacles that can still meet something placed from here on
  const open = [];          // strands still running: their right end follows them
  const nodeBox = (n, x, y) => {
    if (n.tick) return { x0: x - 4, x1: x + 4, y0: y - n.r, y1: y + n.r, node: n.id };
    // The end vertex collides as its ring (its glow may touch a name's padding).
    const r = n.shape === 'end' ? Math.min(n.r, 15) : n.r;
    return { x0: x - r, x1: x + r, y0: y - r, y1: y + r, node: n.id };
  };
  const yOf = (n) => n.free ? laneY[n.lane] - (STRAND_RISE + (n.level || 0) * STRAND_STEP) : laneY[n.lane];
  const sizes = new Map();
  const sizeOf = (n) => {
    let s = sizes.get(n.id);
    if (!s) { s = labelSize(n.words || n.label, measure); sizes.set(n.id, s); }
    return s;
  };
  const labelled = (n) => labels && n.label && !n.free && !(laneById.get(n.lane) || {}).collapsed
    && (n.tier === 'm' || (n.tier === 'i' && withLabels));
  const prune = (need) => {
    if (active.length < 64) return;
    active = active.filter((o) => o.x1 + 40 >= need - LABEL_W);
  };

  // A strand's box ends after its run, its words and its chip (on the taper down to its result).
  const close = (o, xEnd) => {
    const xe = Math.max(o.xs0, xEnd);
    let x1 = Math.max(o.minX1, xe + 14);
    if (o.chip) {
      const to = o.to ? pos.get(o.to) : null;
      const xn = to ? to.x - (o.toR || 13) : xe + 40;
      // The taper is a Bezier from (xe, run) to (xn, lane) with both handles at the middle.
      const at = xe + (xn - xe) * (1.5 * CHIP_AT * (1 - CHIP_AT) + CHIP_AT ** 3);
      x1 = Math.max(x1, at - 10 + o.chip + 4);
    }
    o.x1 = x1;
  };
  for (let i = 0; i < T.length; i++) {
    for (let j = open.length - 1; j >= 0; j--) {
      const o = open[j];
      if (T[i] > o.until + 1e-6) {
        const k = o.end != null ? index.get(r3(o.end)) : null;
        close(o, k != null && k < i ? xs[k] : xs[i - 1]);
        open.splice(j, 1);
      }
    }
    let need = i === 0 ? base[0] : Math.max(xs[i - 1], xs[i - 1] + (base[i] - base[i - 1]));
    // A command that waited for a slot starts after its rise and a visible stretch of dotted wait.
    for (const q of queuedRun.get(i) || []) need = Math.max(need, xs[q] + QUEUED_RISE + Math.max(8, QUEUED_DOTS * spacing));
    prune(need);
    const ns = groups.get(i) || [];
    for (const n of ns) {
      if (n.free) continue;
      const lx = lastX.get(n.lane);
      if (lx != null) need = Math.max(need, lx + (n.key && n.shape !== 'dot' ? KEY_GAP : (n.tick ? TICK_GAP : SMALL_GAP)) * spacing);
      if (n.after && pos.has(n.after)) need = Math.max(need, pos.get(n.after).x + (n.afterGap || EDGE_GAP) * spacing);
      if (n.afterT != null) {
        const j = index.get(r3(n.afterT));
        if (j != null && j < i) need = Math.max(need, xs[j] + (n.afterGap || EDGE_GAP) * spacing);
      }
    }
    // Place the group tentatively at ``need``: labels on a side that is free, nodes clear of labels.
    // If something does not fit, the anchor moves right and the group is tried again.
    const tryGroup = (at) => {
      let bump = at;
      const placed = [];
      const clashes = (box, owner) => {
        let req = -Infinity;
        for (const o of active) if (o.owner !== owner && o.node !== owner && overlaps(o, box)) req = Math.max(req, o.x1);
        for (const o of placed) if (o.owner !== owner && o.node !== owner && overlaps(o, box)) req = Math.max(req, o.x1);
        return req;
      };
      for (const n of ns) {
        if (n.free) continue;
        const y = yOf(n);
        const box = nodeBox(n, at, y);
        for (const o of active) {
          if (o.label && o.owner !== n.id && overlaps(o, box)) bump = Math.max(bump, o.x1 + n.r + PAD_X + 1);
        }
        for (const o of placed) {
          if (o.label && o.owner !== n.id && overlaps(o, box)) bump = Math.max(bump, o.x1 + n.r + PAD_X + 1);
        }
        placed.push(box);
      }
      const choices = new Map();
      for (const n of ns) {
        if (!labelled(n)) continue;
        const y = yOf(n);
        const size = sizeOf(n);
        let best = Infinity, chosen = null;
        for (const side of sides(n, at)) {
          const box = labelBox(at, y, size, side, n.gap || 17);
          const req = clashes(box, n.id);
          if (req === -Infinity) { chosen = box; break; }
          best = Math.min(best, isFinite(req) ? req + 17 : Infinity);
        }
        if (!chosen && !isFinite(best)) {
          // Blocked only by a strand that is still running: moving right cannot help; take its first side.
          chosen = labelBox(at, y, size, sides(n, at)[0], n.gap || 17);
        }
        if (chosen) {
          chosen.label = true;
          chosen.owner = n.id;
          chosen.lines = size.lines;
          placed.push(chosen);
          choices.set(n.id, chosen);
        } else bump = Math.max(bump, best);
      }
      for (const k of strandAt.get(i) || []) {
        // A strand starts right of any label already in its band, and its rise does not cross the words or
        // the chip of a strand that ended before it.
        const yL = laneY[k.lane];
        const level = levels.get(k.id) || 0;
        const y0 = yL - STRAND_RISE - level * STRAND_STEP - 13, y1 = yL - 12;
        for (const o of active) {
          if ((o.label || (o.strand && o.strand !== k.id)) && isFinite(o.x1) && o.y0 < y1 && y0 < o.y1 && o.x1 + 12 > bump) bump = o.x1 + 12;
        }
      }
      return { bump, choices, placed };
    };
    let tried = tryGroup(need);
    for (let iter = 0; iter < 24 && tried.bump > need + 0.01; iter++) {
      need = tried.bump;
      prune(need);
      tried = tryGroup(need);
    }
    xs[i] = need;
    for (const n of ns) {
      const y = yOf(n);
      pos.set(n.id, { x: need, y });
      if (!n.free) lastX.set(n.lane, need);
    }
    for (const box of tried.placed) {
      active.push(box);
      if (box.label) {
        labs.set(box.owner, box);
        const owner = ns.find((n) => n.id === box.owner);
        if (owner) lastLabel.set(owner.lane, box);
      }
    }
    for (const n of ns) if (n.free) active.push(nodeBox(n, need, yOf(n)));
    for (const k of strandAt.get(i) || []) {
      const yL = laneY[k.lane];
      const level = levels.get(k.id) || 0;
      // Its small words run from just after the rise; the distiller's chip sits on its way back down.
      const from = k.batch ? pos.get(k.batch) : null;
      const xf = from ? from.x : need;
      const words = withLabels ? strandWords(k).length * WORDS_FONT * MONO : 0;
      const o = { x0: Math.min(xf, need) - 4, x1: Infinity, y0: yL - STRAND_RISE - level * STRAND_STEP - 13,
        y1: k.taper ? yL - 2 : yL - 12, until: (k.t1 == null ? Infinity : (k.back != null ? k.back : k.t1) + (k.to ? 0.5 : 0.25)), end: k.t1,
        strand: k.id, xs0: xf + 16, minX1: xf + 20 + words, chip: k.taper ? CHIP_EXTRA + chipText(k).length * CHIP_FONT * MONO : 0,
        to: k.to, toR: k.toR };
      active.push(o);
      open.push(o);
    }
  }
  for (const o of open) {
    const k = o.end != null ? index.get(r3(o.end)) : null;
    close(o, k != null ? xs[k] : xs[xs.length - 1]);
  }

  const n = T.length - 1;
  const X = (t) => {
    if (t == null || !isFinite(t)) return xs[n];
    if (t <= T[0]) return xs[0] - compress(T[0] - t) * pps;
    if (t >= T[n]) return xs[n] + compress(t - T[n]) * pps;
    let lo = 0, hi = n;
    while (hi - lo > 1) { const m = (lo + hi) >> 1; if (T[m] <= t) lo = m; else hi = m; }
    return xs[lo] + (t - T[lo]) / (T[hi] - T[lo]) * (xs[hi] - xs[lo]);
  };
  // Where the drawing ends: the end vertex can stand right of the end time (clear of the words
  // next to it), and the last steps' words reach further.
  const xEnd = Math.max(X(scene.end != null ? scene.end : T[n]), xs[n]);
  let xRight = xEnd + 24;
  for (const box of labs.values()) xRight = Math.max(xRight, box.x1);
  return { T, xs, X, pos, labs, laneY, height: lines.height, lanesFit: lines.fit, levels, pps, zoom: z, withLabels, labels, xEnd, xRight };
}

// Where the fit zoom puts the whole run in the width available: the largest level that fits.
export function fitZoom(scene, available, opts) {
  const tried = ZOOMS.slice().reverse();
  let z = ZOOMS[0];
  while (z > 0.01) { z = z * 0.75; tried.push(Math.round(z * 1000) / 1000); }
  for (const zoom of tried) {
    const L = layout(scene, Object.assign({}, opts, { zoom }));
    if (L.xRight + 40 <= available) return { zoom, layout: L };
  }
  const zoom = tried[tried.length - 1];
  return { zoom, layout: layout(scene, Object.assign({}, opts, { zoom })) };
}

// Cubic edge from one node to another: leaves and enters vertically, with an arrowhead.
export function edgePath(a, b, ra, rb) {
  const dx = b.x - a.x, dy = b.y - a.y, sg = dy >= 0 ? 1 : -1;
  const P0 = [a.x, a.y + sg * ra], P3 = [b.x, b.y - sg * rb];
  const P1 = [a.x + dx * 0.18, P0[1] + (P3[1] - P0[1]) * 0.55];
  const P2 = [b.x - dx * 0.18, P3[1] - (P3[1] - P0[1]) * 0.55];
  return [P0, P1, P2, P3];
}

export function bezierPoint(P, t) {
  const u = 1 - t;
  return [u * u * u * P[0][0] + 3 * u * u * t * P[1][0] + 3 * u * t * t * P[2][0] + t * t * t * P[3][0],
    u * u * u * P[0][1] + 3 * u * u * t * P[1][1] + 3 * u * t * t * P[2][1] + t * t * t * P[3][1]];
}

export function bezierD(P) {
  const f = (v) => v.toFixed(1);
  return 'M' + f(P[0][0]) + ' ' + f(P[0][1]) + ' C' + f(P[1][0]) + ' ' + f(P[1][1]) + ' ' + f(P[2][0]) + ' ' + f(P[2][1]) + ' ' + f(P[3][0]) + ' ' + f(P[3][1]);
}

export function arrowHead(P, size) {
  let dx = P[3][0] - P[2][0], dy = P[3][1] - P[2][1];
  if (Math.abs(dx) + Math.abs(dy) < 0.01) { dx = P[3][0] - P[0][0]; dy = P[3][1] - P[0][1]; }
  const l = Math.sqrt(dx * dx + dy * dy) || 1;
  const ux = dx / l, uy = dy / l;
  const tx = P[3][0], ty = P[3][1], bx = tx - ux * size, by = ty - uy * size, nx = -uy * size * 0.5, ny = ux * size * 0.5;
  return 'M' + tx.toFixed(1) + ' ' + ty.toFixed(1) + ' L' + (bx + nx).toFixed(1) + ' ' + (by + ny).toFixed(1) + ' L'
    + (bx - nx).toFixed(1) + ' ' + (by - ny).toFixed(1) + ' Z';
}

// A strand: the rise from its batch node (or its lane), the run above the lane and the way back.
export function strandGeometry(k, L, level, from, to, taper) {
  const yL = L.laneY[k.lane];
  const yk = yL - STRAND_RISE - level * STRAND_STEP;
  const xf = from ? from.x : L.X(k.s);
  const xs0 = xf + 16;
  const rise = [[xf, from ? yL - 12 : yL - 1.5], [xf, yk + 2], [xf + 2, yk], [xs0, yk]];
  // A command still waiting for its slot (no start yet) has only its rise here; the page draws its wait to now.
  const started = k.t0 != null;
  const xRun = started ? Math.max(xs0, L.X(k.t0)) : xs0;
  const xq = k.q != null && started ? Math.min(L.X(k.t0), xRun) : null;
  const xe = k.t1 == null ? null : Math.max(xRun, L.X(k.t1));
  const out = { yL, yk, xf, xs0, xRun, xq, xe, rise };
  if (xe == null) return out;
  if (taper && to) {
    const xn = to.x - (k.toR || 13), mid = (xe + xn) / 2;
    const P = [[xe, yk], [mid, yk], [mid, yL], [xn, yL]];
    const left = [], right = [];
    for (let s = 0; s <= 20; s++) {
      const t = s / 20;
      const p = bezierPoint(P, t), q = bezierPoint(P, Math.min(1, t + 0.01)), q0 = bezierPoint(P, Math.max(0, t - 0.01));
      let tx = q[0] - q0[0], ty = q[1] - q0[1];
      const l = Math.sqrt(tx * tx + ty * ty) || 1;
      tx /= l; ty /= l;
      const hw = 6.5 * (1 - t) + 1.2 * t;
      left.push([p[0] - ty * hw, p[1] + tx * hw]);
      right.push([p[0] + ty * hw, p[1] - tx * hw]);
    }
    out.taper = left.concat(right.reverse());
    out.chip = bezierPoint(P, 0.42);
  } else if (to) {
    out.ret = [[xe, yk], [xe + 10, yk], [to.x - 11 - (k.toR || 13), yL], [to.x - (k.toR || 13), yL]];
  } else {
    out.ret = [[xe, yk], [xe + 8, yk], [xe + 8, yL], [xe + 18, yL]];
  }
  return out;
}

export const STRAND = { RISE: STRAND_RISE, STEP: STRAND_STEP };
