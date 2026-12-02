// Small SVG charts for the stats page (stats.js): a line chart, a waterfall and horizontal bars, with a tooltip.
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
// "8 min 46 s" on the page, "8m 46s" on the card
export function fmtDur(sec) {
  sec = Math.round(sec || 0);
  if (sec < 60) return sec + ' s';
  const m = Math.floor(sec / 60), x = sec % 60;
  return x ? m + ' min ' + x + ' s' : m + ' min';
}
export function dur(sec) {
  sec = Math.round(sec || 0);
  const m = Math.floor(sec / 60), x = sec % 60;
  return m ? m + 'm ' + String(x).padStart(2, '0') + 's' : x + 's';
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

let hatchN = 0;
// A hatch in a colour: an estimate is drawn hatched everywhere.
export function hatch(root, color) {
  const id = 'statsHatch' + hatchN++;
  const defs = root.querySelector('defs') || svg('defs', {}, root);
  const p = svg('pattern', { id, width: 6, height: 6, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' }, defs);
  svg('rect', { width: 6, height: 6, fill: color, opacity: 0.28 }, p);
  svg('rect', { width: 3, height: 6, fill: color }, p);
  return 'url(#' + id + ')';
}

// A cumulative line chart. series: {name, color, pts: [[t, v]], dash, label}; markers: {t, label, color}.
export function lineChart(host, series, opts = {}) {
  const W = opts.width || host.clientWidth || 600, H = opts.height || 260;
  const m = { l: 56, r: 16, t: 14, b: 28 };
  const root = svg('svg', { width: W, height: H, viewBox: `0 0 ${W} ${H}` }, host);
  const tMax = opts.tMax || Math.max(...series.flatMap((x) => x.pts.map((p) => p[0])), 1);
  const vMax = (opts.vMax || Math.max(...series.flatMap((x) => x.pts.map((p) => p[1])), 1)) * 1.08;
  const X = (t) => m.l + (t / tMax) * (W - m.l - m.r);
  const Y = (v) => H - m.b - (v / vMax) * (H - m.t - m.b);
  for (let i = 0; i <= 4; i++) {
    const v = (vMax / 4) * i;
    svg('line', { x1: m.l, y1: Y(v), x2: W - m.r, y2: Y(v), class: i ? 'grid' : 'axis' }, root);
    svg('text', { x: m.l - 8, y: Y(v) + 4, 'text-anchor': 'end' }, root, fmtTok(v));
  }
  const steps = [15, 30, 60, 120, 300, 600, 1200, 1800, 3600, 7200];
  const step = steps.find((s) => tMax / s <= 8) || 14400;
  for (let t = 0; t <= tMax; t += step) svg('text', { x: X(t), y: H - 8, 'text-anchor': 'middle' }, root, fmtT(t));
  if (opts.gap && series.length >= 2) {  // what lies between the first two lines
    const a = series[0].pts, b = series[1].pts;
    let d = `M${X(a[0][0])} ${Y(a[0][1])}`;
    a.forEach((p) => { d += ` L${X(p[0])} ${Y(p[1])}`; });
    for (let i = b.length - 1; i >= 0; i--) d += ` L${X(b[i][0])} ${Y(b[i][1])}`;
    svg('path', { d: d + ' Z', fill: hatch(root, opts.gap), stroke: 'none', opacity: 0.55 }, root);
  }
  (opts.markers || []).forEach((mk) => {
    if (mk.t > tMax) return;
    svg('line', { x1: X(mk.t), y1: m.t, x2: X(mk.t), y2: H - m.b, stroke: mk.color || '#6e7b89', 'stroke-dasharray': '3 4', 'stroke-width': 1 }, root);
    const c = svg('circle', { cx: X(mk.t), cy: m.t + 4, r: 5, fill: mk.color || '#6e7b89', stroke: '#0b1017', 'stroke-width': 2 }, root);
    hover(c, [[fmtT(mk.t), '· ' + mk.label]]);
  });
  series.forEach((se) => {
    let d = '';
    se.pts.forEach((p, i) => { d += (i ? ' L' : 'M') + X(p[0]) + ' ' + Y(p[1]); });
    const p = svg('path', { d, stroke: se.color, 'stroke-width': 2, fill: 'none' }, root);
    if (se.dash) p.setAttribute('stroke-dasharray', se.dash);
    const last = se.pts[se.pts.length - 1];
    if (last && se.label) svg('text', { x: X(last[0]) - 6, y: Y(last[1]) - 8, 'text-anchor': 'end', class: 'seriesName' }, root, se.label);
  });
  const cross = svg('line', { x1: 0, y1: m.t, x2: 0, y2: H - m.b, stroke: '#a9b4c0', 'stroke-width': 1, opacity: 0 }, root);
  const dots = series.map((se) => svg('circle', { r: 4, fill: se.color, stroke: '#0b1017', 'stroke-width': 2, opacity: 0 }, root));
  const hit = svg('rect', { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: 'transparent' }, root);
  hit.addEventListener('mousemove', (e) => {
    const bb = root.getBoundingClientRect();
    const t = Math.max(0, Math.min(tMax, ((e.clientX - bb.left) * (W / bb.width) - m.l) / (W - m.l - m.r) * tMax));
    const lines = [[fmtT(t), '']];
    cross.setAttribute('x1', X(t)); cross.setAttribute('x2', X(t)); cross.setAttribute('opacity', 0.5);
    series.forEach((se, i) => {
      let p = se.pts[0];
      for (const q of se.pts) { if (q[0] <= t) p = q; else break; }
      dots[i].setAttribute('cx', X(p[0])); dots[i].setAttribute('cy', Y(p[1])); dots[i].setAttribute('opacity', 1);
      lines.push({ color: se.color, text: se.name + ':', strong: fmtTok(p[1]) });
    });
    tip(lines, e);
  });
  hit.addEventListener('mouseleave', () => { untip(); cross.setAttribute('opacity', 0); dots.forEach((d) => d.setAttribute('opacity', 0)); });
  return root;
}

// A waterfall. steps: {label, value (signed), color, kind: hatch|ghost, total, tip}.
export function waterfall(host, steps, opts = {}) {
  const W = opts.width || host.clientWidth || 600, H = opts.height || 250;
  const m = { l: 56, r: 10, t: 22, b: 54 };
  const root = svg('svg', { width: W, height: H, viewBox: `0 0 ${W} ${H}` }, host);
  let run = 0, max = 0;
  const bars = steps.map((st) => {
    let y0, y1;
    if (st.total) { y0 = 0; y1 = st.value; run = st.value; } else { y0 = run; y1 = run + st.value; run = y1; }
    max = Math.max(max, y0, y1);
    return Object.assign({}, st, { y0, y1 });
  });
  max = (max || 1) * 1.06;
  const n = bars.length, slot = (W - m.l - m.r) / n, bw = Math.min(64, slot * 0.62);
  const Y = (v) => H - m.b - (v / max) * (H - m.t - m.b);
  for (let i = 0; i <= 4; i++) {
    const v = (max / 4) * i;
    svg('line', { x1: m.l, y1: Y(v), x2: W - m.r, y2: Y(v), class: i ? 'grid' : 'axis' }, root);
    svg('text', { x: m.l - 8, y: Y(v) + 4, 'text-anchor': 'end' }, root, fmtTok(v));
  }
  bars.forEach((b, i) => {
    const x = m.l + i * slot + (slot - bw) / 2;
    const top = Y(Math.max(b.y0, b.y1)), bot = Y(Math.min(b.y0, b.y1));
    const fill = b.kind === 'hatch' ? hatch(root, b.color) : b.kind === 'ghost' ? 'transparent' : b.color;
    const r = svg('rect', { x, y: top, width: bw, height: Math.max(2, bot - top), rx: 4, fill, stroke: b.kind === 'ghost' ? '#6e7b89' : 'none' }, root);
    if (b.kind === 'ghost') r.setAttribute('stroke-dasharray', '3 3');
    hover(r, b.tip || [[b.label, fmtTok(b.value)]]);
    if (i < n - 1 && !bars[i + 1].total) svg('line', { x1: x + bw, y1: Y(b.y1), x2: x + slot, y2: Y(b.y1), stroke: '#6e7b89', 'stroke-dasharray': '2 3' }, root);
    svg('text', { x: x + bw / 2, y: top - 6, 'text-anchor': 'middle', class: 'barValue' }, root, (b.total ? '' : b.value > 0 ? '+' : '−') + fmtTok(Math.abs(b.value)));
    const l1 = [], l2 = [];
    b.label.split(' ').forEach((w) => ((l1.join(' ').length + w.length < 13 && !l2.length) ? l1 : l2).push(w));
    svg('text', { x: x + bw / 2, y: H - m.b + 16, 'text-anchor': 'middle' }, root, l1.join(' '));
    if (l2.length) svg('text', { x: x + bw / 2, y: H - m.b + 30, 'text-anchor': 'middle' }, root, l2.join(' '));
  });
  return root;
}

// Horizontal bars. rows: {label, value, color, valueLabel, tip}.
export function hbars(host, rows, opts = {}) {
  const W = opts.width || host.clientWidth || 400, rh = opts.rowH || 30, lw = opts.labelW || 150;
  const H = Math.max(1, rows.length * rh);
  const root = svg('svg', { width: W, height: H, viewBox: `0 0 ${W} ${H}` }, host);
  const max = Math.max(1, ...rows.map((r) => r.value));
  rows.forEach((r, i) => {
    const y = i * rh;
    svg('text', { x: 0, y: y + rh / 2 + 4, class: 'rowName' }, root, r.label);
    const w = Math.max(2, (r.value / max) * (W - lw - 110));
    const b = svg('rect', { x: lw, y: y + rh / 2 - 6, width: w, height: 12, rx: 3, fill: r.color || '#38bdf8' }, root);
    hover(b, r.tip || [[r.label, fmtTok(r.value)]]);
    svg('text', { x: lw + w + 8, y: y + rh / 2 + 4, class: 'rowValue' }, root, r.valueLabel || fmtTok(r.value));
  });
  return root;
}
