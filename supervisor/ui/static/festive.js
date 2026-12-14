// The New Year dress of the run view: what mascot.js Holiday draws beyond the string of lights along the header. The
// falling snow (six-armed flakes, soft lights, small dots), a few small pixel trees, presents and a snowman on the
// terminal's snow and the star on top of the now line.
// Decoration only: nothing here is in a pointer's way, takes the keyboard or is read out, and all of it goes with the
// "New Year mood" setting.
//
// The page's Content Security Policy allows no inline styles: everything is drawn with attributes, classes of
// festive.css and the style object.

import { VARIANT } from './fmt.js';

const SVGNS = 'http://www.w3.org/2000/svg';

function S(tag, attrs, parent) {
  const node = document.createElementNS(SVGNS, tag);
  if (attrs) for (const key of Object.keys(attrs)) if (attrs[key] != null) node.setAttribute(key, String(attrs[key]));
  if (parent) parent.appendChild(node);
  return node;
}

const n1 = (v) => (Math.round(v * 10) / 10).toString();

// ---- the snow: six-armed flakes with side branches, soft lights out of focus, small dots --------------------------
const rand = (a, b) => a + Math.random() * (b - a);

export function makeFlakes(width, height, look = LOOK) {
  const count = Math.round(((width * height) / 16000) * look.many);
  return Array.from({ length: count }, () => {
    const r = Math.random(), kind = look.snow === 'dots' ? 'dot' : r < 0.42 ? 'flake' : r < 0.58 ? 'light' : 'dot';
    return {
      kind, x: Math.random(), y: Math.random(), ph: Math.random() * 6.2832,
      size: (kind === 'flake' ? rand(10, 19) : kind === 'light' ? rand(5, 12) : rand(1.6, 3.2)) * look.size,
      a: (kind === 'flake' ? rand(0.55, 0.95) : kind === 'light' ? rand(0.08, 0.18) : rand(0.5, 0.8)) * look.alpha,
      v: rand(5, 17) * look.speed, rot: Math.random() * 6.2832, spin: rand(-0.3, 0.3),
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
const SPRITES = { tree: TREE, gift: GIFT, snowman: SNOWMAN };

function sprite(parent, rows, px, x, y, colors) {
  rows.forEach((row, j) => [...row].forEach((ch, i) => {
    if (ch === '.') return;
    S('rect', { x: n1(x + i * px), y: n1(y + j * px), width: n1(px + 0.05), height: n1(px + 0.05), fill: (colors && colors[ch]) || PAL[ch],
      class: ch === 'Y' ? 'holidayTreeStar' : null }, parent);
  }));
}
const mound = (parent, x, base, w) => S('ellipse', { cx: n1(x), cy: n1(base + 1), rx: w, ry: 4, fill: '#eef6ff', opacity: '.9' }, parent);

function pixelSvg(width, height) {
  return S('svg', { width, height, viewBox: `0 0 ${width} ${height}`, 'shape-rendering': 'crispEdges', stroke: 'none', 'aria-hidden': 'true' });
}

// A few small things on the terminal's snow (M's choice, 2026-12-02: small trees, one small snowman and presents
// instead of a forest): FEW spread evenly over the strip from `from` on, never in the zones `avoid` ([x0, x1] pairs: the
// floating panels), and a present beside some of the trees. Each stands with its foot on the strip's baseline and is a
// group of its own (`data-kind`: tree, gift or snowman) that knows its box in the strip (`box`: x0, y0, x1, y1), so it
// can make way for words of the graph that come over it.
export const FEW = [   // [share of the free width, what, pixel size, a present beside it: px to its right (+) or left (-)]
  [0.08, 'tree', 1.5, 15], [0.36, 'tree', 1.75, 0], [0.5, 'snowman', 1.5, 0], [0.64, 'tree', 1.25, -13], [0.92, 'tree', 1.5, 14],
];
const GIFT_PX = 1.5;   // the presents' pixel size

// What the dress wears (?deco=…, fmt.js VARIANT); without a flag, all of it. `lights`: the string of lights along the
// header; `snow`: all of the falling snow, its small dots only, or none ('') with how many (`many`), how big, how fast
// and how bright against today's; `forest`: what stands on the terminal's snow (null: nothing); `caps`: the snow caps on
// the panels and the terminal, the gold star of the stage "Done" and the candy-cane border (festive.css .festiveAll).
// The star on the now line and the mascot's hat are always there.
const DECO = {
  '': { lights: true, snow: 'all', many: 1, size: 1, speed: 1, alpha: 1, forest: FEW, caps: true },
  // today's, quieter: half the snow, about half its size, slower and fainter; fewer trees and presents
  a: { lights: true, snow: 'all', many: 0.5, size: 0.5, speed: 0.55, alpha: 0.6, caps: true,
    forest: [[0.15, 'tree', 1.5, 14], [0.5, 'snowman', 1.25, 0], [0.85, 'tree', 1.25, 0]] },
  // the garland and a sparse snow of small dots
  b: { lights: true, snow: 'dots', many: 0.6, size: 0.75, speed: 0.7, alpha: 0.75, forest: null, caps: false },
  c: { lights: true, snow: '', forest: null, caps: false },   // the garland
  d: { lights: false, snow: '', forest: null, caps: false },  // the hat and the star only
};
export const LOOK = DECO[VARIANT.deco] || DECO[''];

export function forest(width, height, from, avoid, few = LOOK.forest || FEW) {
  const svg = pixelSvg(width, height), base = height - 3;
  let spans = [[from + 20, width - 20]];
  for (const [a, b] of avoid) spans = spans.flatMap(([x0, x1]) => (b <= x0 || a >= x1 ? [[x0, x1]] : [[x0, a], [b, x1]].filter(([p, q]) => q - p > 40)));
  const total = spans.reduce((sum, [x0, x1]) => sum + x1 - x0, 0);
  const half = (kind, px) => (SPRITES[kind][0].length * px) / 2;
  let gifts = 0;
  const stand = (kind, x, px) => {
    const rows = SPRITES[kind], w = half(kind, px), tall = rows.length * px;
    const g = S('g', { 'data-kind': kind }, svg); g.box = [x - w, base - tall, x + w, base + 5];
    mound(g, x, base, w + 3);
    sprite(g, rows, px, x - w, base - tall, kind === 'gift' ? GIFT_COLORS[gifts++ % GIFT_COLORS.length] : null);
  };
  const units = [];   // each thing with the present beside it: [kind, x, pixel size] lists
  for (const [f, kind, px, beside] of few) {
    let at = f * total;
    for (const [x0, x1] of spans) {
      if (at > x1 - x0) { at -= x1 - x0; continue; }
      const x = Math.min(x1 - half(kind, px), Math.max(x0 + half(kind, px), x0 + at)), unit = [[kind, x, px]];
      // its present on the side asked for, or on the other side where the stretch ends first
      const g = half('gift', GIFT_PX), fits = (gx) => gx - g >= x0 && gx + g <= x1;
      if (beside) { const gx = fits(x + beside) ? x + beside : x - beside; if (fits(gx)) unit.push(['gift', gx, GIFT_PX]); }
      units.push(unit);
      break;
    }
  }
  // left to right, each with its own room: one that would stand on the one before it stays out (a narrow strip holds fewer)
  const left = (unit) => Math.min(...unit.map(([kind, x, px]) => x - half(kind, px)));
  const right = (unit) => Math.max(...unit.map(([kind, x, px]) => x + half(kind, px)));
  let edge = -Infinity;
  for (const unit of units.sort((a, b) => left(a) - left(b))) {
    if (left(unit) < edge + 4) continue;
    for (const [kind, x, px] of unit) stand(kind, x, px);
    edge = right(unit);
  }
  return svg;
}

// ---- on the graph: a star on top of the now line ------------------------------------------------------------------
// The glow it is filled with: once, in a drawing of the page that is always there (the holiday layer).
export function graphDefs(parent) {
  const defs = S('defs', null, parent);
  const glow = S('radialGradient', { id: 'holidayStarGlow' }, defs);
  S('stop', { offset: '0', 'stop-color': '#fbbf24', 'stop-opacity': '.6' }, glow); S('stop', { offset: '.5', 'stop-color': '#fbbf24', 'stop-opacity': '.34' }, glow);
  S('stop', { offset: '1', 'stop-color': '#fbbf24', 'stop-opacity': '0' }, glow);
  return defs;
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
