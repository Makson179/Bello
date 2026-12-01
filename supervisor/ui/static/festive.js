// The New Year dress of the run view: what mascot.js Holiday draws beyond the snow caps on the steps and the tree by a
// finished run's end. The big garland across the top, the falling snow (six-armed flakes, soft lights, small dots),
// the pixel forest that stands on the terminal's snow (trees, presents, one snowman), the trees on the two floating
// panels, a glass ball for a passed test and the star on top of the now line. Decoration only: nothing here is in a
// pointer's way, takes the keyboard or is read out, and all of it goes with the "New Year mood" setting.
//
// The page's Content Security Policy allows no inline styles: everything is drawn with attributes, classes of
// festive.css and the style object.

const SVGNS = 'http://www.w3.org/2000/svg';

function S(tag, attrs, parent) {
  const node = document.createElementNS(SVGNS, tag);
  if (attrs) for (const key of Object.keys(attrs)) if (attrs[key] != null) node.setAttribute(key, String(attrs[key]));
  if (parent) parent.appendChild(node);
  return node;
}

const n1 = (v) => (Math.round(v * 10) / 10).toString();

// ---- the big garland: a wire that sags between hooks, a glass bulb in the middle of each sag ----------------------
export const GARLAND = { height: 52, step: 56, y0: 6, sag: 9 };
export const BULB_COLORS = ['#ff4d4d', '#ffd43b', '#40c057', '#4dabf7', '#f783ac', '#f8f9fa', '#ff922b'];

// The garland for a width: its drawing and its bulbs (each a glass with its socket and glint, and the glow around it).
export function garland(width) {
  const { height, step, y0, sag } = GARLAND;
  const svg = S('svg', { width, height, viewBox: `0 0 ${width} ${height}` });
  const defs = S('defs', null, svg);
  BULB_COLORS.forEach((color, i) => {
    // (a soft round glow: what a blurred disc of the bulb's colour looks like, without a filter to paint at every twinkle)
    const grad = S('radialGradient', { id: 'holidayGlow' + i }, defs);
    S('stop', { offset: '0%', 'stop-color': color, 'stop-opacity': '.26' }, grad);
    S('stop', { offset: '55%', 'stop-color': color, 'stop-opacity': '.2' }, grad);
    S('stop', { offset: '100%', 'stop-color': color, 'stop-opacity': '0' }, grad);
  });
  let d = `M0 ${y0}`;
  for (let x = 0; x < width + step; x += step) d += ` Q${x + step / 2} ${y0 + sag} ${x + step} ${y0}`;
  S('path', { d, class: 'holidayWire' }, svg);
  const bulbs = [];
  let i = 0;
  for (let x = step / 2; x < width; x += step, i++) {
    const color = i % BULB_COLORS.length, c = BULB_COLORS[color], y = y0 + sag / 2 + 1, tilt = (i % 2 ? 1 : -1) * 8;
    const turn = `rotate(${tilt} ${x} ${y})`;
    const glow = S('circle', { cx: x, cy: y + 13, r: 19, fill: `url(#holidayGlow${color})`, class: 'holidayGlow', transform: turn }, svg);
    const bulb = S('g', { class: 'holidayBulb', transform: turn }, svg);
    S('rect', { x: x - 3, y: y - 1, width: 6, height: 6, rx: 1.2, fill: '#3f4a3c' }, bulb);
    S('ellipse', { cx: x, cy: y + 13, rx: 5.6, ry: 8.4, fill: c }, bulb);
    S('ellipse', { cx: x - 1.8, cy: y + 10, rx: 1.6, ry: 3, fill: '#fff', opacity: '.55' }, bulb);
    bulbs.push({ glow, bulb });
  }
  return { svg, bulbs };
}

// ---- the snow: six-armed flakes with side branches, soft lights out of focus, small dots --------------------------
const rand = (a, b) => a + Math.random() * (b - a);

export function makeFlakes(width, height) {
  const count = Math.round((width * height) / 16000);
  return Array.from({ length: count }, () => {
    const r = Math.random(), kind = r < 0.42 ? 'flake' : r < 0.58 ? 'light' : 'dot';
    return {
      kind, x: Math.random(), y: Math.random(), ph: Math.random() * 6.2832,
      size: kind === 'flake' ? rand(10, 19) : kind === 'light' ? rand(5, 12) : rand(1.6, 3.2),
      a: kind === 'flake' ? rand(0.55, 0.95) : kind === 'light' ? rand(0.08, 0.18) : rand(0.5, 0.8),
      v: rand(5, 17), rot: Math.random() * 6.2832, spin: rand(-0.3, 0.3),
    };
  });
}

// How far a flake reaches from its middle (its lines' round ends and a pixel of soft edge included).
export function flakeReach(f) { return (f.kind === 'light' ? f.size * 2 : f.size / 2 + (f.kind === 'flake' ? Math.max(1, f.size / 12) / 2 : 0)) + 1; }

export function drawFlake(ctx, f, x, y, alpha) {
  if (f.kind === 'flake') {
    const r = f.size / 2;
    ctx.save();
    ctx.translate(x, y); ctx.rotate(f.rot);
    ctx.strokeStyle = `rgba(236,245,255,${alpha.toFixed(3)})`; ctx.lineWidth = Math.max(1, r / 6); ctx.lineCap = 'round';
    ctx.beginPath();
    for (let k = 0; k < 6; k++) {
      const a = (k * Math.PI) / 3, c = Math.cos(a), s = Math.sin(a);
      const at = (px, py) => [px * c - py * s, px * s + py * c];
      const tip = at(0, -r), knot = at(0, -r * 0.55), left = at(-r * 0.28, -r * 0.8), right = at(r * 0.28, -r * 0.8);
      ctx.moveTo(0, 0); ctx.lineTo(tip[0], tip[1]);
      ctx.moveTo(knot[0], knot[1]); ctx.lineTo(left[0], left[1]);
      ctx.moveTo(knot[0], knot[1]); ctx.lineTo(right[0], right[1]);
    }
    ctx.stroke();
    ctx.restore();
  } else if (f.kind === 'light') {
    const R = f.size * 2, g = ctx.createRadialGradient(x, y, 0, x, y, R);
    g.addColorStop(0, `rgba(200,225,255,${alpha.toFixed(3)})`); g.addColorStop(1, 'rgba(200,225,255,0)');
    ctx.fillStyle = g;
    ctx.beginPath(); ctx.arc(x, y, R, 0, 6.2832); ctx.fill();
  } else {
    ctx.fillStyle = `rgba(235,244,252,${alpha.toFixed(3)})`;
    ctx.beginPath(); ctx.arc(x, y, f.size / 2, 0, 6.2832); ctx.fill();
  }
}

// ---- pixel sprites: a tree with a star, a present, a snowman -------------------------------------------------------
const PAL = { Y: '#ffd84a', g: '#2f9e44', G: '#1f6f33', w: '#eef6ff', r: '#ef4444', b: '#38bdf8', y: '#facc15', t: '#7c4a1e', k: '#111827', o: '#f97316' };
const TREE = [
  '......Y......', '.....YYY.....', '......Y......', '......g......', '.....gwg.....', '....ggggg....',
  '...gGgrgGg...', '....wgggw....', '...ggggggg...', '..gGgbgggGg..', '...wgggggw...', '..ggggggggg..',
  '.gGggyggrgGg.', '..wgggggggw..', '.ggggggggggg.', 'gGggrgggbggGg', 'wwgggggggggww', '......t......', '.....ttt.....',
];
const GIFT = ['.y..y.', '..yy..', 'rryyrr', 'rryyrr', 'rryyrr'];
const SNOWMAN = ['...kkk...', '..kkkkk..', '...www...', '..wkwkw..', '..wwoww..', '...rrr...', '..wwwww..', '.wwwkwww.', '.wwwwwww.', '..wwwww..'];
const GIFT_COLORS = [{ r: '#ef4444', y: '#facc15' }, { r: '#38bdf8', y: '#f8fafc' }, { r: '#a78bfa', y: '#facc15' }, { r: '#22c55e', y: '#fecaca' }, { r: '#f472b6', y: '#f8fafc' }];
const TREE_SIZES = [2, 2.4, 2.8, 3.1];

function sprite(parent, rows, px, x, y, colors) {
  rows.forEach((row, j) => [...row].forEach((ch, i) => {
    if (ch === '.') return;
    S('rect', { x: n1(x + i * px), y: n1(y + j * px), width: n1(px + 0.05), height: n1(px + 0.05), fill: (colors && colors[ch]) || PAL[ch],
      class: ch === 'Y' ? 'holidayTreeStar' : null }, parent);
  }));
}
// each stands with its foot on the baseline `base`, its middle at x
const tree = (parent, x, base, px) => sprite(parent, TREE, px, x - (TREE[0].length * px) / 2, base - TREE.length * px);
const gift = (parent, x, base, px, i) => sprite(parent, GIFT, px, x - 3 * px, base - GIFT.length * px, GIFT_COLORS[i % GIFT_COLORS.length]);
const snowman = (parent, x, base) => sprite(parent, SNOWMAN, 3, x - 13.5, base - 30);
const mound = (parent, x, base, w) => S('ellipse', { cx: n1(x), cy: n1(base + 1), rx: w, ry: 4, fill: '#eef6ff', opacity: '.9' }, parent);

// The same picture at every load: a small generator with a fixed seed.
function rng(seed) { return () => { seed = (seed * 9301 + 49297) % 233280; return seed / 233280; }; }

function pixelSvg(width, height) {
  return S('svg', { width, height, viewBox: `0 0 ${width} ${height}`, 'shape-rendering': 'crispEdges', stroke: 'none', 'aria-hidden': 'true' });
}

// The forest for a strip `width` wide and `height` tall: from `from` on (what lies left of it is hidden), left to
// right, never in the zones `avoid` ([x0, x1] pairs: the floating panels, which have trees of their own). Each thing
// that stands there is a group of its own that knows its box in the strip (`box`: x0, y0, x1, y1), so it can make way
// for words of the graph that come over it.
export function forest(width, height, from, avoid) {
  const svg = pixelSvg(width, height), base = height - 3;
  const free = (x) => !avoid.some(([a, b]) => x > a && x < b);
  const stand = (x, half, tall) => { const g = S('g', null, svg); g.box = [x - half, base - tall, x + half, base + 5]; return g; };
  const R = rng(77), room = Math.max(1, width - from);
  let x = from + 24, i = 0, man = false;
  while (x < width - 20) {
    if (!free(x)) { x += 16; continue; }
    const roll = R();
    if (!man && x > from + room * 0.3 && roll < 0.12) { const g = stand(x, 16, 30); mound(g, x, base, 16); snowman(g, x, base); man = true; x += 44; continue; }
    if (roll < 0.3) { const g = stand(x, 10, 12); mound(g, x, base, 10); gift(g, x, base, 2.4, i++); x += 22 + R() * 14; continue; }
    const px = TREE_SIZES[Math.floor(R() * 4)];
    const g = stand(x, Math.max(16, (TREE[0].length * px) / 2), TREE.length * px);
    mound(g, x, base, 16); tree(g, x, base, px);
    x += 30 + R() * 46;
  }
  return svg;
}

// The trees (and a present) that stand on a floating panel: `spots` are [share of the width, pixel size, kind].
// `inside`: on a panel that cuts what reaches past its sides, each stands whole within the width.
export const TREES_HEIGHT = 60;
export function treesOn(width, spots, inside = false) {
  const svg = pixelSvg(width, TREES_HEIGHT);
  spots.forEach(([f, px, kind], i) => {
    const half = kind === 'gift' ? 3 * 2.2 : (TREE[0].length * px) / 2;
    const x = inside ? Math.max(half, Math.min(width - half, f * width)) : f * width;
    if (kind === 'gift') gift(svg, x, TREES_HEIGHT, 2.2, i + 2); else tree(svg, x, TREES_HEIGHT, px);
  });
  return svg;
}
export const PLAYER_TREES = [[0.03, 2, 'tree'], [0.1, 2.4, 'tree'], [0.21, 2, 'tree'], [0.5, 0, 'gift'], [0.78, 2.2, 'tree'], [0.86, 2.8, 'tree'], [0.95, 2.2, 'tree']];
export const STORY_TREES = [[0.06, 2, 'tree'], [0.94, 2.2, 'tree']];

// ---- on the graph: a glass ball where a test passed, a star on top of the now line --------------------------------
// The gradients they are filled with: once, in a drawing of the page that is always there (the holiday layer).
export function graphDefs(parent) {
  const defs = S('defs', null, parent);
  const ball = S('radialGradient', { id: 'holidayBall', cx: '35%', cy: '30%', r: '75%' }, defs);
  S('stop', { offset: '0', 'stop-color': '#86efac' }, ball); S('stop', { offset: '.55', 'stop-color': '#22a85a' }, ball); S('stop', { offset: '1', 'stop-color': '#0f5a2e' }, ball);
  const glow = S('radialGradient', { id: 'holidayStarGlow' }, defs);
  S('stop', { offset: '0', 'stop-color': '#fbbf24', 'stop-opacity': '.6' }, glow); S('stop', { offset: '.5', 'stop-color': '#fbbf24', 'stop-opacity': '.34' }, glow);
  S('stop', { offset: '1', 'stop-color': '#fbbf24', 'stop-opacity': '0' }, glow);
  return defs;
}

// A green glass ball hanging from the line under a step of radius r at (x, y): a thread, a cap, the ball and its glint.
// In the graph's own coordinates (no transform of its own: it is in its step's group and does what the step does).
export const BALL = { thread: 1.5, cap: [0.95, 0.7], r: 1.5, drop: 3.6 };   // in step radii
export function ballBox(x, y, r) { return [x - BALL.r * r - 1, y, x + BALL.r * r + 1, y + (BALL.drop + BALL.r) * r + 1]; }
export function ball(x, y, r) {
  const g = S('g', { class: 'holidayBall', 'aria-hidden': 'true' });
  const top = y + BALL.thread * r, R = BALL.r * r, cy = y + BALL.drop * r;
  S('line', { x1: n1(x), y1: n1(y + 0.5), x2: n1(x), y2: n1(top + 1), stroke: '#9fb3c8', 'stroke-width': n1(Math.max(1, r * 0.26)) }, g);
  S('rect', { x: n1(x - BALL.cap[0] * r / 2), y: n1(top), width: n1(BALL.cap[0] * r), height: n1(BALL.cap[1] * r), rx: n1(r * 0.17), fill: '#c9a227' }, g);
  S('circle', { cx: n1(x), cy: n1(cy), r: n1(R), fill: 'url(#holidayBall)' }, g);
  S('ellipse', { cx: n1(x - R * 0.36), cy: n1(cy - R * 0.45), rx: n1(R * 0.27), ry: n1(R * 0.41), fill: '#fff', opacity: '.45' }, g);
  return g;
}

function starPath(cx, cy, R, r) {
  let d = '';
  for (let k = 0; k < 10; k++) {
    const a = -Math.PI / 2 + (k * Math.PI) / 5, rr = k % 2 ? r : R;
    d += (k ? 'L' : 'M') + n1(cx + rr * Math.cos(a)) + ' ' + n1(cy + rr * Math.sin(a));
  }
  return d + 'Z';
}

// The gold star on top of the now line. graph.js keeps it there: `h` px of the line's top are the star's (none while it
// is hidden, where a caption stands), and place(x, y) puts it with its top at the line's top. Placed by its own x and
// y, never by a transform.
export const STAR = { R: 8, r: 3.5, gap: 2 };
export function nowStar() {
  const { R, r, gap } = STAR;
  const el = S('svg', { class: 'holidayStar', 'aria-hidden': 'true', width: 2 * R, height: 2 * R, viewBox: `${-R} 0 ${2 * R} ${2 * R}`, overflow: 'visible' });
  S('circle', { cx: 0, cy: R, r: R + 6, fill: 'url(#holidayStarGlow)' }, el);
  S('path', { d: starPath(0, R, R, r), fill: '#fcd34d', stroke: '#f59e0b', 'stroke-width': '1', 'stroke-linejoin': 'round' }, el);
  let px = '', py = '', hidden = false;
  return {
    el, w: 2 * R,
    get h() { return hidden ? 0 : 2 * R + gap; },
    hide(on) {
      if (on === hidden) return;
      hidden = on;
      if (on) el.setAttribute('display', 'none'); else el.removeAttribute('display');
    },
    place(x, y) {
      const nx = n1(x - R), ny = n1(y);
      if (nx !== px) { el.setAttribute('x', nx); px = nx; }
      if (ny !== py) { el.setAttribute('y', ny); py = ny; }
    },
  };
}
