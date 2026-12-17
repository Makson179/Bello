// The SVG chart of the stats page (stats.js): a stacked chart of running totals over the run, with a tooltip.
// No dependencies. Everything is built through DOM calls, and a size or a colour that comes from the data is set as an
// attribute or through the element's style object: the page's Content Security Policy allows no inline styles.

const NS = 'http://www.w3.org/2000/svg';

export function svg(tag, attrs, parent, text) {
  const node = document.createElementNS(NS, tag);
  if (attrs) for (const key of Object.keys(attrs)) if (attrs[key] != null) node.setAttribute(key, attrs[key]);
  if (text !== undefined) node.textContent = text;
  if (parent) parent.appendChild(node);
  return node;
}

// ---- numbers as the stats screens write them -----------------------------------------------------------------------
export function fmtTok(n) {
  if (n == null || !isFinite(n)) return '–';
  const a = Math.abs(n);
  if (a >= 1e6) return (n / 1e6).toFixed(a >= 1e7 ? 1 : 2) + 'M';
  if (a >= 1e3) return (n / 1e3).toFixed(a >= 1e5 ? 0 : 1) + 'K';
  return String(Math.round(n));
}
export const fmtUsd = (x) => '$' + (x >= 100 ? x.toFixed(0) : x.toFixed(2));
export const fmtPct = (x, digits = 0) => ((x || 0) * 100).toFixed(digits) + '%';
export function fmtT(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), x = sec % 60;
  return (h ? h + ':' + String(m).padStart(2, '0') : String(m).padStart(2, '0')) + ':' + String(x).padStart(2, '0');
}
// "8 min 46 s"
export function fmtDur(sec) {
  sec = Math.round(sec || 0);
  if (sec < 60) return sec + ' s';
  const m = Math.floor(sec / 60), x = sec % 60;
  return x ? m + ' min ' + x + ' s' : m + ' min';
}

// ---- the tooltip: one element for the whole page, filled with nodes ------------------------------------------------
let tipEl = null;
function tipBox() {
  if (!tipEl) {
    tipEl = document.createElement('div');
    tipEl.className = 'chartTip';
    tipEl.setAttribute('role', 'tooltip');
    document.body.appendChild(tipEl);
  }
  return tipEl;
}
// A tooltip's content: lines of text; a line may be [strong, rest] or {color, text, strong}.
function tipNodes(lines) {
  const out = [];
  (Array.isArray(lines) ? lines : [lines]).forEach((line, i) => {
    if (i) out.push(document.createElement('br'));
    if (line && line.color) {
      const dot = document.createElement('i');
      dot.style.background = line.color;
      out.push(dot);
    }
    const parts = Array.isArray(line) ? line : line && typeof line === 'object' ? [null, line.text, line.strong] : [null, line];
    if (parts[0]) { const b = document.createElement('b'); b.textContent = parts[0]; out.push(b); }
    if (parts[1] != null && parts[1] !== '') out.push(document.createTextNode((parts[0] ? ' ' : '') + parts[1]));
    if (parts[2]) { const b = document.createElement('b'); b.textContent = ' ' + parts[2]; out.push(b); }
  });
  return out;
}
export function tip(lines, ev) {
  const box = tipBox();
  box.replaceChildren(...tipNodes(lines));
  box.classList.add('on');
  const r = box.getBoundingClientRect();
  let x = ev.clientX + 14, y = ev.clientY + 14;
  if (x + r.width > window.innerWidth - 8) x = ev.clientX - r.width - 14;
  if (y + r.height > window.innerHeight - 8) y = ev.clientY - r.height - 14;
  box.style.left = Math.max(4, x) + 'px';
  box.style.top = Math.max(4, y) + 'px';
}
export function untip() { if (tipEl) tipEl.classList.remove('on'); }
export function hover(node, lines) {
  node.addEventListener('mousemove', (e) => tip(typeof lines === 'function' ? lines() : lines, e));
  node.addEventListener('mouseleave', untip);
}

// ---- a stacked chart of running totals over the run ------------------------------------------------------------------
const GROUND = '#090A0C';
const n1 = (v) => String(Math.round(v * 10) / 10);
// A line through the points that leaves and reaches each of them level: a change reads as a soft step.
function eased(pts, lead = 'M') {
  let d = lead + n1(pts[0][0]) + ' ' + n1(pts[0][1]);
  for (let i = 1; i < pts.length; i++) {
    const [x0, y0] = pts[i - 1], [x1, y1] = pts[i], xm = n1((x0 + x1) / 2);
    d += y0 === y1 ? ' H' + n1(x1) : ` C${xm} ${n1(y0)} ${xm} ${n1(y1)} ${n1(x1)} ${n1(y1)}`;
  }
  return d;
}
// The height of that line at x.
function easedAt(pts, x) {
  if (x <= pts[0][0]) return pts[0][1];
  for (let i = 1; i < pts.length; i++) {
    const [x0, y0] = pts[i - 1], [x1, y1] = pts[i];
    if (x > x1) continue;
    if (y0 === y1 || x1 === x0) return y1;
    const goal = (x - x0) / (x1 - x0);
    let lo = 0, hi = 1;
    for (let k = 0; k < 24; k++) { const u = (lo + hi) / 2; if (1.5 * u - 1.5 * u * u + u * u * u < goal) lo = u; else hi = u; }
    const u = (lo + hi) / 2;
    return y0 + (y1 - y0) * (3 * u * u - 2 * u * u * u);
  }
  return pts[pts.length - 1][1];
}
let stackN = 0;

// bands, bottom first: {name, color, values: [v at each time], kind: 'hatch' for an estimate, text, sub (written in the
// band, at its end)}. opts: times (seconds, rising), tMax, height, title, total (written at the end of the top line),
// markers [{t, label, color}], look 'light' (light under a pale line, fading to the axis) or 'solid' (flat bands),
// line (the top line's colour), label (what a screen reader hears), fmt (how a value is written; tokens without one) and
// unit (what one of the values is in what fmt writes, so that the axis has round numbers there).
export function stackChart(host, bands, opts = {}) {
  const W = Math.max(320, opts.width || host.clientWidth || 900), H0 = opts.height || 340;
  const times = opts.times || [], tMax = opts.tMax || Math.max(1, ...times);
  const light = (opts.look || 'light') === 'light', line = opts.line || '#F2F4F7';
  const fmt = opts.fmt || fmtTok, unit = opts.unit || 1;
  const m = { l: 46, r: 28, b: 50 };
  const X = (t) => m.l + (Math.min(t, tMax) / tMax) * (W - m.l - m.r);
  const id = 'statsStack' + stackN++;

  // the markers' names stand over the chart, in up to two rows, where there is room for them
  const taken = [[], []], CHAR = 6.2;
  const free = (row, a, b) => a >= m.l - 2 && b <= W - 4 && !taken[row].some(([x0, x1]) => a < x1 + 10 && b > x0 - 10);
  if (opts.title) taken[0].push([m.l, m.l + opts.title.length * CHAR]);
  const marks = (opts.markers || []).filter((mk) => mk.t <= tMax).sort((a, b) => a.t - b.t).map((mk, i, all) => {
    const x = X(mk.t), text = mk.label + ' · ' + fmtT(mk.t), w = text.length * CHAR;
    const next = i + 1 < all.length ? X(all[i + 1].t) : Infinity;
    for (const row of [0, 1]) {
      for (const anchor of (next - x < w + 22 ? ['end', 'start'] : ['start', 'end'])) {
        const a = anchor === 'start' ? x + 6 : x - 6 - w, b = a + w;
        if (free(row, a, b)) { taken[row].push([a, b]); return Object.assign({}, mk, { x, text, row, anchor }); }
      }
    }
    return Object.assign({}, mk, { x, text, row: -1 });
  });
  const rows = taken[1].length ? 2 : 1;
  const top = 14 + rows * 16, H = H0 + (rows - 1) * 16, base = H - m.b;

  const sums = times.map((_, i) => bands.reduce((a, band) => a + Math.max(0, band.values[i] || 0), 0));
  const peak = Math.max(1e-9, ...sums) || 1, shown = peak * unit;
  const step = ([1, 2, 2.5, 5, 10].map((k) => k * Math.pow(10, Math.floor(Math.log10(shown / 4)))).find((k) => shown / k <= 4.6) || shown) / unit;
  const vMax = Math.max(peak * 1.14, step);
  const Y = (v) => base - (v / vMax) * (base - top);

  const root = svg('svg', { class: 'stack', viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': opts.label || opts.title || 'Chart' }, host);
  const defs = svg('defs', {}, root);
  const colored = (node, color, prop = 'fill') => { node.style[prop] = color; return node; };
  if (opts.title) svg('text', { x: m.l, y: 18, class: 'chartTitle' }, root, opts.title);
  for (let v = 0; v <= vMax; v += step) {
    svg('line', { x1: m.l, y1: Y(v), x2: W - m.r, y2: Y(v), class: v ? 'grid' : 'axis' }, root);
    svg('text', { x: m.l - 8, y: Y(v) + 4, 'text-anchor': 'end' }, root, v ? fmt(v).replace(/\.0+(?=[KM]$)/, '') : fmt(0).replace(/\.0+$/, ''));
  }
  const tSteps = [15, 30, 60, 120, 300, 600, 1200, 1800, 3600, 7200];
  const tStep = tSteps.find((k) => tMax / k <= Math.max(4, Math.floor(W / 150))) || 14400;
  for (let t = 0; t <= tMax; t += tStep) svg('text', { x: X(t), y: base + 24, 'text-anchor': t ? 'middle' : 'start' }, root, fmtT(t));

  // the top of each band: the bands under it and its own values, from the run's start
  const edges = [times.map((t) => [X(t), base])];
  let run = times.map(() => 0);
  for (const band of bands) {
    run = run.map((v, i) => v + Math.max(0, band.values[i] || 0));
    edges.push(times.map((t, i) => [X(t), Y(run[i])]));
  }
  const shape = (k) => eased(edges[k + 1]) + ' ' + eased(edges[k].slice().reverse(), 'L') + ' Z';
  const last = times.length - 1, endX = last >= 0 ? X(times[last]) : m.l;
  const topEdge = edges[edges.length - 1];
  const fade = (key, color, y0, a0, a1) => {
    const g = svg('linearGradient', { id: id + key, gradientUnits: 'userSpaceOnUse', x1: 0, y1: y0, x2: 0, y2: base }, defs);
    svg('stop', { offset: 0, 'stop-color': color, 'stop-opacity': a0 }, g);
    svg('stop', { offset: 1, 'stop-color': color, 'stop-opacity': a1 }, g);
    return `url(#${id + key})`;
  };
  if (last >= 0 && light) {
    const glow = (opts.glow || (bands[bands.length - 1] || {}).color || '#63DB98');
    // light under the whole curve, strongest at the top of the chart and gone at the axis
    svg('path', { d: eased(topEdge) + ` V${n1(base)} H${n1(topEdge[0][0])} Z`, fill: fade('all', glow, top, 0.24, 0) }, root);
    bands.forEach((band, k) => {
      const thick = edges[k][last][1] - edges[k + 1][last][1];
      if (band.kind === 'hatch') {  // an estimate: thin lines that fade towards the band's foot
        const p = svg('pattern', { id: id + 'h' + k, width: 8, height: 8, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' }, defs);
        svg('rect', { width: 1.2, height: 8, fill: band.color, opacity: 0.5 }, p);
        const mask = svg('mask', { id: id + 'm' + k, maskUnits: 'userSpaceOnUse', x: 0, y: 0, width: W, height: H }, defs);
        const g = svg('linearGradient', { id: id + 'f' + k, gradientUnits: 'userSpaceOnUse', x1: 0, y1: top, x2: 0, y2: Math.max(top + 1, edges[k][last][1]) }, defs);
        svg('stop', { offset: 0, 'stop-color': '#fff' }, g);
        svg('stop', { offset: 1, 'stop-color': '#000' }, g);
        svg('rect', { x: 0, y: 0, width: W, height: H, fill: `url(#${id}f${k})` }, mask);
        svg('path', { d: shape(k), fill: `url(#${id}h${k})`, mask: `url(#${id}m${k})` }, root);
      } else if (thick > 0.5 || band.values.some((v) => v > 0)) {
        svg('path', { d: shape(k), fill: fade('b' + k, band.color, Math.min(base - 1, edges[k + 1][last][1]), 0.34, 0.1) }, root);
      }
      if (k < bands.length - 1) svg('path', { d: eased(edges[k + 1]), fill: 'none', stroke: band.color, 'stroke-opacity': 0.7, 'stroke-width': 1.5 }, root);
    });
    for (const [width, opacity] of [[16, 0.07], [8, 0.16]]) {
      svg('path', { d: eased(topEdge), fill: 'none', stroke: glow, 'stroke-width': width, 'stroke-opacity': opacity, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }, root);
    }
    svg('path', { d: eased(topEdge), fill: 'none', stroke: line, 'stroke-width': 2.25, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }, root);
  } else if (last >= 0) {
    bands.forEach((band, k) => {
      if (band.values.some((v) => v > 0)) svg('path', { d: shape(k), fill: band.color, stroke: GROUND, 'stroke-width': 1, 'stroke-linejoin': 'round' }, root);
    });
  }

  // the markers: a dotted line from the name down to the curve, and a dot on it
  const low = 14 + rows * 16 - 10;
  for (const mk of marks) {
    const y = last >= 0 ? easedAt(topEdge, mk.x) : base;
    const from = mk.row >= 0 ? 24 + mk.row * 16 : low;
    if (y - 5 > from) svg('line', { x1: mk.x, y1: from, x2: mk.x, y2: y - 5, stroke: mk.color, 'stroke-width': 1, 'stroke-dasharray': '2 4', 'stroke-opacity': 0.6 }, root);
    const dot = svg('circle', { cx: mk.x, cy: y, r: 4, fill: mk.color, stroke: GROUND, 'stroke-width': 1.5 }, root);
    hover(dot, [[fmtT(mk.t), '· ' + mk.label]]);
    if (mk.row >= 0) colored(svg('text', { x: mk.anchor === 'start' ? mk.x + 6 : mk.x - 6, y: 18 + mk.row * 16, 'text-anchor': mk.anchor, class: 'markName' }, root, mk.text), mk.color);
  }

  // what the chart comes to, at the end of the top line; and the bands' names inside them, where they are tall enough
  if (last >= 0) {
    const endY = topEdge[last][1];
    if (light) {
      svg('circle', { cx: endX, cy: endY, r: 11, fill: opts.glow || '#63DB98', 'fill-opacity': 0.22 }, root);
      svg('circle', { cx: endX, cy: endY, r: 4.5, fill: line, stroke: GROUND, 'stroke-width': 1.5 }, root);
    }
    if (opts.total) {
      // over the line's end; a marker that stands there moves it to that marker's left
      const w = (opts.total[0].length + opts.total[1].length + 1) * 7 + 4;
      const clear = (from, to) => !marks.some((mk) => mk.x > from - 6 && mk.x < to + 6);
      let to = endX - 16;
      if (!clear(to - w, to)) {
        const near = marks.filter((mk) => mk.x > to - w - 6 && mk.x < endX - 8)[0];
        if (near) to = near.x - 10;
      }
      let y = easedAt(topEdge, to);
      for (let x = to - w; x < to; x += 6) y = Math.min(y, easedAt(topEdge, x));
      if (clear(to - w, to) && to - w > m.l && y - 12 > top - 8) {
        const t = svg('text', { x: to, y: y - 12, 'text-anchor': 'end', class: 'endName' }, root);
        svg('tspan', { class: 'endValue' }, t, opts.total[0]);
        svg('tspan', {}, t, ' ' + opts.total[1]);
      }
    }
    bands.forEach((band, k) => {
      if (!band.text) return;
      const y0 = edges[k + 1][last][1], y1 = edges[k][last][1], thick = y1 - y0;
      const w = Math.max(band.text.length * 7.2, (band.sub || '').length * CHAR) + 24;
      // (the band must be that tall for the whole width of its name)
      const back = Math.min(easedAt(edges[k], endX - w) - easedAt(edges[k + 1], endX - w), thick);
      if (thick < 24 || back < 22) return;
      const two = !!band.sub && thick >= 48 && back >= 44, mid = (y0 + y1) / 2;
      const write = (text, y, cls) => {
        colored(colored(svg('text', { x: endX - 16, y, 'text-anchor': 'end', class: cls + ' halo', 'stroke-width': 6, 'stroke-linejoin': 'round' }, root, text), band.halo || GROUND), band.halo || GROUND, 'stroke');
        svg('text', { x: endX - 16, y, 'text-anchor': 'end', class: cls }, root, text);
      };
      write(band.text, mid + (two ? -4 : 4.5), 'bandName');
      if (two) write(band.sub, mid + 14, 'bandSub');
    });
  }

  // reading it: a hairline at the pointer, and every band's total there
  if (last >= 0) {
    const cross = svg('line', { x1: 0, y1: top, x2: 0, y2: base, stroke: '#A9B1BC', 'stroke-width': 1, opacity: 0 }, root);
    const hit = svg('rect', { x: m.l, y: top, width: W - m.l - m.r, height: base - top, fill: 'transparent' }, root);
    hit.addEventListener('mousemove', (e) => {
      const bb = root.getBoundingClientRect();
      const t = Math.max(0, Math.min(tMax, ((e.clientX - bb.left) * (W / bb.width) - m.l) / (W - m.l - m.r) * tMax));
      let i = 0;
      while (i < last && times[i + 1] <= t) i++;
      cross.setAttribute('x1', X(t)); cross.setAttribute('x2', X(t)); cross.setAttribute('opacity', 0.4);
      const lines = [[fmtT(t), '']];
      for (let k = bands.length - 1; k >= 0; k--) {
        const v = Math.max(0, bands[k].values[i] || 0);
        if (v > 0 || bands[k].always) lines.push({ color: bands[k].color, text: bands[k].name + ':', strong: (bands[k].kind === 'hatch' ? '≈ ' : '') + fmt(v) });
      }
      if (bands.length > 1) lines.push(['Total', fmt(sums[i])]);
      tip(lines, e);
    });
    hit.addEventListener('mouseleave', () => { untip(); cross.setAttribute('opacity', 0); });
  }
  return root;
}
