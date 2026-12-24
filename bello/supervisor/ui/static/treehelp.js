// "How to read the tree": the words behind the question mark, each beside a small picture that the map's own code draws
// (treewood.js, treeknots.js, treepaint.js, treenodes.js), so a row looks like the thing it speaks of.

import { el } from './fmt.js';
import { STEP, curve } from './treemath.js';
import { axisAt } from './treeform.js';
import { Knots, dress, knotOf, plateKnot } from './treeknots.js';
import { INSIDE, backY, branchY, lineOver } from './treeloop.js';
import { SIZE, drawStep, lookOf } from './treenodes.js';
import { COLOR, LINE, TREE, WHOLE, paintWood } from './treepaint.js';
import { rigPicture } from './treerig.js';
import { bundleWood, crownWood, limbWood, rootWood, trunkWood } from './treewood.js';

const W = 96, H = 44, WS = 56, HS = 40, SVG_NS = 'http://www.w3.org/2000/svg';
const AT = 600;                    // where the pictures cut their piece out of a trunk

// ---- a picture ----------------------------------------------------------------------------------------------------------------
// `draw(paint, step)` fills a view of the tree: x0, y0 the upper left corner in the tree's px, scale; `paint(wood)` paints
// wood, `step(look, x, y, size)` puts a step on it. `cut`: where wood goes on beyond the picture, above it (-1) or below (1);
// `w`, `h`: its size on the page.
function picture({ x0, y0, scale, thick = 1, cut = [], w = W, h = H }, draw) {
  const box = el('span', { class: 'tHelpPic', 'aria-hidden': 'true' }), canvas = document.createElement('canvas'), dpr = Math.min(3, window.devicePixelRatio || 1), ctx = canvas.getContext('2d');
  const svg = document.createElementNS(SVG_NS, 'svg');
  canvas.width = w * dpr; canvas.height = h * dpr;
  for (const node of [box, canvas]) Object.assign(node.style, { width: w + 'px', height: h + 'px' });
  svg.setAttribute('width', w); svg.setAttribute('height', h); svg.setAttribute('viewBox', `${x0} ${y0} ${w / scale} ${h / scale}`);
  ctx.setTransform(dpr * scale, 0, 0, dpr * scale, -x0 * dpr * scale, -y0 * dpr * scale);
  draw((wood) => paintWood(ctx, wood, WHOLE, LINE * thick), (look, x, y, size = 1) => {
    const g = document.createElementNS(SVG_NS, 'g');
    g.setAttribute('transform', `translate(${x} ${y}) scale(${size})`);
    svg.appendChild(g);
    drawStep(g, look);
    return g;
  });
  // (what goes on beyond the picture fades out at its edges)
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.globalCompositeOperation = 'destination-in';
  const fade = (x, y, stops) => {
    const g = ctx.createLinearGradient(0, 0, x, y);
    for (const [at, a] of stops) g.addColorStop(at, `rgba(0,0,0,${a})`);
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, canvas.width, canvas.height);
  };
  fade(canvas.width, 0, [[0, 0], [0.1, 1], [0.9, 1], [1, 0]]);
  if (cut.length) fade(0, canvas.height, [[0, cut.includes(-1) ? 0 : 1], [0.2, 1], [0.8, 1], [1, cut.includes(1) ? 0 : 1]]);
  box.append(canvas, svg);
  return box;
}

const knot = (x, y, size, z = 1, tx = 1, ty = 0) => { const T = Math.hypot(tx, ty) || 1; return { id: x + ':' + y, x, y, tx: tx / T, ty: ty / T, open: 1, ...knotOf(size / 2, z) }; };
const trunk = (x0, x1, knots = []) => dress(trunkWood(x0, x1), new Knots(knots, 34));

// One step in its piece of the trunk.
function onTrunk(look, more = {}) {
  const x = AT, y = axisAt(x), scale = 0.78;
  return picture({ x0: x - WS / 2 / scale, y0: y - HS / 2 / scale, scale, cut: [-1, 1], w: WS, h: HS }, (paint, step) => {
    paint(trunk(x - 60, x + 60, [knot(x, y, look.size)]));
    const g = step(look, x, y);
    if (more.ring) {
      const ring = document.createElementNS(SVG_NS, 'circle');
      for (const [k, v] of [['r', look.size / 2 + 4], ['fill', 'none'], ['stroke', '#fff'], ['stroke-width', 2]]) ring.setAttribute(k, v);
      g.appendChild(ring);
    }
  });
}

const act = (kind, more = {}) => lookOf({ kind: 'activity', act: kind, count: 1, list: [], ...more }, 'coder');
const stepLook = (kind, more = {}, role = 'coder', state = {}) => lookOf({ kind, ...more }, role, state);

// The limb of a check: up (side -1) or down from the trunk, with its last step at the end of it.
const LINE_UP = [[0, 6], [24, 30], [48, 52], [80, 66], [110, 70]], PAST = [[134, 75], [152, 84]];
const CLUMPS = [[34, 4, 38, 30, 26, -2, 30], [2, 26, 36, 18, 20, 6, -10], [-46, 20, 28, 20, 18, -10, -46]];
function limb(role, side, { look, leaves = true, small = null, label = role }) {
  const scale = 0.312, x = AT, y0 = axisAt(x), z = 1.4, tall = H / scale;
  return picture({ x0: x - 72, y0: side < 0 ? y0 + 9 - tall : y0 - 9, scale, thick: 1.45, cut: [-side] }, (paint, step) => {
    const line = curve([...LINE_UP, ...PAST].map(([a, b]) => [x + a, y0 + side * b])), end = [x + 110, y0 + side * 70];
    let iEnd = 0;
    line.forEach((p, i) => { if (Math.hypot(p[0] - end[0], p[1] - end[1]) < Math.hypot(line[iEnd][0] - end[0], line[iEnd][1] - end[1])) iEnd = i; });
    const clumps = leaves ? CLUMPS.map(([a, b, rx, ry, rz, cz, leave]) => ({ x: end[0] + a, y: end[1] + side * b, z: cz, rx, ry, rz, leave })) : [];
    const spec = { key: 'help:' + label, color: COLOR[role], r: 4.2, line, sEnd: iEnd * STEP, end, state: leaves ? 'leaves' : 'bare', strands: [-1, 0, 1].map((order, i) => ({ order, depart: iEnd * STEP + (leaves ? CLUMPS[i][6] : [26, 12, 22][i]), clump: clumps[i] || null })),
      lane: null, taper: 260, least: 0.4, spacing: 9.6, pull: [0.2, 0], leaf: { along: 2, size: [6, 9.6] },
      from: Array.from({ length: 9 }, (_, i) => [x - 60 + i * STEP, y0 + side * 12, -6]), back: null };
    const knots = [knot(end[0], end[1], look.size, z, line[iEnd + 1][0] - line[iEnd - 1][0], line[iEnd + 1][1] - line[iEnd - 1][1])];
    let on = null;
    if (small) { on = line[Math.round(66 / STEP)]; knots.push(knot(on[0], on[1], SIZE.small, z, 1, side)); }
    paint(dress(limbWood(spec), new Knots(knots, 13)));
    paint(trunk(x - 90, x + 290));
    step(look, end[0], end[1], z);
    if (small) step(small, on[0], on[1], z);
  });
}

// ---- the pictures of the tree ------------------------------------------------------------------------------------------------------
function roots() {
  const scale = 0.34;
  return picture({ x0: -238, y0: -112, scale, thick: 1.5, cut: [-1] }, (paint) => {
    const bend = (y) => (y * y) / 5200;
    paint(dress(rootWood([{ key: 'completion', color: COLOR.completion, y: -196, spread: 30, core: false, n: 7, r: 4.3, lane: { key: 'help:root', side: -1, off: (x) => 24 * (1.02 - 0.5 * Math.min(1, x / 90)), n: 7, r: 4.3, gap: 0.8, from: 0, to: 1e6 } }], 236, bend, 1)));
    paint(dress(rootWood([{ key: 'coder', color: 0, y: -56, spread: 36, core: true, lane: null, n: 16, r: 4.3 }], 236, bend, 1)));
  });
}

function trunkPicture() {
  const x = AT, y = axisAt(x), scale = 0.62, look = [act('read'), act('write'), stepLook('test', { color: 'ok' })], at = [x - 46, x, x + 46];
  return picture({ x0: x - W / 2 / scale, y0: y - H / 2 / scale, scale, thick: 1.1 }, (paint, step) => {
    paint(trunk(x - 90, x + 90, at.map((u, i) => knot(u, axisAt(u), look[i].size))));
    at.forEach((u, i) => step(look[i], u, axisAt(u)));
  });
}

function branch() {
  const scale = 0.31, u0 = AT, q = { side: -1, level: 88, u0, u1: u0 + 305, ph: 1, over: null }, u = u0 + 152, y = branchY(q, u), w = 108, h = 40;
  return picture({ x0: u0 - 6, y0: axisAt(u0) - 122, scale, thick: 1.5, cut: [1] }, (paint, step) => {
    const line = lineOver((x) => branchY(q, x), u0 - INSIDE, q.u1 + 22);
    paint(dress(bundleWood({ key: 'help:branch', color: COLOR.subagent, line, r: 2.55, n: 6, end: 'back' }), new Knots([{ id: 'plate', x: u, y, tx: 1, ty: 0, open: 1, ...plateKnot(w, h) }], 10)));
    paint(trunk(u0 - 60, u0 + 370));
    const g = step(act('read'), u, y), text = document.createElementNS(SVG_NS, 'text');
    for (const [k, v] of [['y', 9], ['text-anchor', 'middle'], ['font-size', 25], ['font-weight', 600], ['fill', '#fff']]) text.setAttribute(k, v);
    text.textContent = 'Subagent';
    g.replaceChildren(text);
  });
}

// From the adversary's last step on to the findings checker's, and back to the trunk.
function onward() {
  const scale = 0.312, x = AT, y0 = axisAt(x), z = 1.4, back = { side: 1, u0: x + 168, v0: y0 + 76, u1: x + 286 };
  return picture({ x0: x - 20, y0: y0 - 9, scale, thick: 1.45, cut: [1] }, (paint, step) => {
    const wood = (key, color, line, end, more) => limbWood({ key: 'help:' + key, color, r: 4.2, line, sEnd: end * STEP, end: line[end], state: 'bare', strands: [-1, 0, 1].map((order) => ({ order, depart: end * STEP, clump: null })), lane: null, taper: 260, least: 0.4, from: null, back: null, ...more });
    const red = curve([[0, 6], [20, 34], [42, 58], [66, 70]].map(([a, b]) => [x + a, y0 + b])), yellow = curve([[66, 70], [100, 78], [134, 79], [168, 76], [190, 82]].map(([a, b]) => [x + a, y0 + b])), n = Math.round(102 / STEP);
    paint(dress(wood('onward', COLOR.checker, yellow, n, { back: { color: COLOR.adversary, line: lineOver((u) => backY(back, u), back.u0, back.u1 + 20) } }), new Knots([knot(back.u0, back.v0, SIZE.key, z)], 13)));
    paint(dress(wood('before', COLOR.adversary, red, red.length - 1, { from: Array.from({ length: 9 }, (_, i) => [x - 60 + i * STEP, y0 + 12, -6]) }), new Knots([knot(x + 66, y0 + 70, SIZE.key, z, 1, 0.6)], 13)));
    paint(trunk(x - 60, x + 340));
    step(stepLook('verdict', { icon: 'attack', color: 'ok' }, 'adversary'), x + 66, y0 + 70, z);
    step(stepLook('verdict', { icon: 'funnel', color: 'ok' }, 'checker'), back.u0, back.v0, z);
  });
}

function twig() {
  const scale = 0.60, x = AT, y0 = axisAt(x), look = stepLook('skip', {}, 'completion');
  return picture({ x0: x - 44, y0: y0 - 65, scale, cut: [1] }, (paint, step) => {
    const line = curve([[0, 6], [20, 24], [44, 37], [70, 42], [88, 43]].map(([a, b]) => [x + a, y0 - b])), end = line[Math.round(74 / STEP) + 4];
    paint(dress(limbWood({ key: 'help:twig', color: COLOR.completion, r: 2.6, line, sEnd: line.indexOf(end) * STEP, end, state: 'bare', lane: null, taper: 130, from: Array.from({ length: 9 }, (_, i) => [x - 60 + i * STEP, y0 - 12, -6]),
      strands: [-1, 0, 1].map((order) => ({ order, depart: line.indexOf(end) * STEP + 7, clump: null })) }), new Knots([knot(end[0], end[1], look.size)], 13)));
    paint(trunk(x - 80, x + 150));
    step(look, end[0], end[1]);
  });
}

function crown() {
  const scale = 0.2, x = AT, y = axisAt(x), look = stepLook('end', { icon: 'ok', color: 'ok' }), z = 1.7;
  const limbs = [[-60, [[-60, -8], [6, -44], [70, -68], [130, -74]], [[0.98, 138, -74, 52, 28], [0.6, 76, -62, 42, 24]]], [-36, [[-36, -8], [30, -26], [110, -34], [200, -26]], [[0.98, 212, -34, 48, 32], [0.6, 156, -34, 46, 24]]],
    [-36, [[-36, 8], [30, 26], [110, 36], [200, 30]], [[0.98, 212, 32, 48, 32], [0.6, 158, 36, 46, 24]]], [-60, [[-60, 8], [6, 42], [70, 66], [130, 74]], [[0.98, 140, 74, 52, 28], [0.6, 78, 60, 42, 24]]]];
  return picture({ x0: x - 160, y0: y - H / 2 / scale, scale, thick: 2 }, (paint, step) => {
    const spec = { key: 'help:crown', x, x0: x - 130, leafColor: COLOR.crown, length: 380, spacing: 9.6, leaf: { along: 3, size: [8, 14], bright: 1.3 }, limbs: limbs.map(([leave, line, clumps]) => ({ leave: x + leave, line: curve(line.map(([a, b]) => [x + a, y + b, 0])), clumps: clumps.map(([depart, a, b, rx, ry]) => ({ depart, x: x + a, y: y + b, z: 0, rx, ry, rz: 28 })) })) };
    paint(trunk(x - 230, x - 124));
    paint(dress(crownWood(spec), new Knots([knot(x, y, look.size, z)], 34)));
    step(look, x, y, z);
  });
}

// ---- the dialog ----------------------------------------------------------------------------------------------------------------------
const row = (draw, text) => { const icon = el('span', { class: 'legendIcon' }); return { icon, draw, node: el('div', { class: 'legendRow' }, icon, el('span', { text })) }; };

// `story`: the run on the map (signs that only some runs have are explained when this one has them).
export function treeHelp({ story, close }) {
  const has = (test) => !!story && story.steps.some((s) => !s.hidden && test(s)), verdict = (icon, more) => ({ icon, color: 'ok', ...more });
  const only = (test, ...of) => (has(test) ? [row(...of)] : []);
  const tree = [
    row(roots, 'Roots: the agents of this run. A root grows when its agent starts to work.'),
    row(trunkPicture, 'Trunk: the coder, step by step.'),
    row(branch, 'A light blue branch with a name: a subagent. It takes a part of the work and brings the result back.'),
    row(() => limb('completion', -1, { look: stepLook('verdict', verdict('review'), 'completion'), small: lookOf({ kind: 'activity', act: 'read' }, 'completion') }), 'A green branch up: the completion review. Leaves mean it accepted the work.'),
    row(() => limb('adversary', 1, { look: stepLook('verdict', verdict('attack'), 'adversary'), small: lookOf({ kind: 'activity', act: 'run' }, 'adversary') }), 'A red branch down: the adversary tries to break the work.'),
    row(onward, 'A yellow branch that goes on from it: the findings checker keeps only the claims it can confirm and sends them back to the coder.'),
    row(() => limb('runtime', -1, { look: stepLook('intervene', {}, 'runtime'), leaves: false }), 'An amber branch: Bello itself looks at the coder\'s progress, or steps in.'),
    row(() => limb('completion', -1, { look: stepLook('verdict', verdict('review', { verdict: 'sent back' }), 'completion'), leaves: false, label: 'bare' }), 'A bare branch with a red end: the work was sent back.'),
    row(twig, 'A short bare twig: a review that was not held.'),
    row(crown, 'The crown: the run is finished.'),
  ];
  const on = (look, more) => () => onTrunk(look, more), steps = [
    ...only((s) => s.kind === 'task', on(stepLook('task')), 'The task: here the run starts.'),
    row(on(act('read')), 'Read files.'), row(on(act('write')), 'Wrote files.'), row(on(act('run')), 'Ran a command.'),
    row(on(stepLook('test', { color: 'ok' })), 'Tests pass.'), row(on(stepLook('test', { color: 'fail' })), 'Tests fail.'),
    row(on(stepLook('deliver', {}, 'coder', { tint: 'fail' })), 'Findings came back to the coder.'),
    row(on(stepLook('split')), 'The coder splits the work between subagents.'),
    ...only((s) => s.kind === 'merge', on(stepLook('merge')), 'The coder takes a subagent\'s result.'),
    row(on(stepLook('ready')), 'The coder says the work is ready.'),
    row(on(stepLook('intervene', {}, 'runtime')), 'Bello stepped in.'),
    ...only((s) => s.kind === 'escalate', on(stepLook('escalate', {}, 'triage')), 'A quick look woke Bello.'),
    row(on(stepLook('compress', { count: 1 })), 'Memory compressed, so the agent can keep going.'),
    ...only((s) => s.act === 'talk' || s.kind === 'user', on(act('talk')), 'The agent wrote a message.'),
    ...only((s) => s.kind === 'patch', on(stepLook('patch', {}, 'bello')), 'Bello copied the changes into the project.'),
    ...only((s) => s.kind === 'restart' && s.icon !== 'revision', on(stepLook('restart', { icon: 'restart' })), 'Bello restarted the coder with a fresh memory.'),
    ...only((s) => s.kind === 'restart' && s.icon === 'revision', on(stepLook('restart', { icon: 'revision' })), 'A second coder takes over.'),
    ...only((s) => s.kind === 'billing', on(stepLook('billing')), 'The agent goes on, billed by use.'),
    ...only((s) => s.kind === 'end' && s.color !== 'ok', on(stepLook('end', (story && story.steps.find((s) => s.kind === 'end')) || {})), 'The run ended early; the card says why.'),
    row(on(act('run', { count: 8 })), 'A number: this many actions in one step.'),
    row(on(stepLook('ready'), { ring: true }), 'White ring: the step you opened.'),
  ];
  const last = row(() => rigPicture('sit', 2.5, W, H), 'Bello\'s mascot goes to the step that matters now. Click it to ask about the run.');
  const group = (title, rows, cls = '') => el('section', { class: 'legendGroup ' + cls }, el('h3', { class: 'legendGroupTitle', text: title }), ...rows.map((r) => r.node));
  const two = group('Steps', steps, 'two');
  two.style.setProperty('--rows', Math.ceil(steps.length / 2));
  // (drawn a moment after the words are there: a few at a time)
  const waits = [...tree, ...steps, last];
  const next = () => { for (const r of waits.splice(0, 4)) r.icon.appendChild(r.draw()); if (waits.length) requestAnimationFrame(next); };
  requestAnimationFrame(next);
  return el('div', { class: 'legendCard' },
    el('div', { class: 'legendHead' }, el('h2', { class: 'legendTitle', text: 'How to read the tree' }), close),
    el('p', { class: 'legendText', text: 'Time runs from left to right. Hover a step to read it, click it to open it.' }),
    el('div', { class: 'legendCols' }, el('div', { class: 'legendCol' }, group('The tree', tree), group('The mascot', [last])), el('div', { class: 'legendCol' }, two)));
}
