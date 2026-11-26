// Where the run graph draws everything (no DOM here: graph.js draws, tests read the same geometry).
//
// Every agent that has acted has its own row: the runtime supervisor and cheap triage on top (only when they
// act), the completion review, the adversary and the findings checker, then the coder, then its subagents
// (each under the agent that started it). Steps are evenly spaced, not to scale: every drawn step gets a
// column, and steps of other agents within a few seconds share one, so parallel work lines up. The rows
// spread over the graph area's height, and nodes and words grow up to 1.35x when there is room. A run that
// does not fit the width is laid out again a little smaller, never below the normal size; a wider one
// scrolls. "Fit" lays the whole run out in the width at once (no captions, columns as close as needed).

import { D } from './palette.js';

const FAM = 'Inter, system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif';
const ORDER = { runtime: 0, triage: 1, completion: 2, adversary: 3, checker: 4, coder: 5, revision: 6, subagent: 7 };
const SHARE_S = 3;        // steps of other agents within this many seconds may share a column
const K_MAX = 1.35;       // how much nodes and words may grow when there is room
const PITCH_MAX = 150;    // the largest distance between two rows
const CONTROLS = 50;      // room kept free at the bottom of the area for the floating controls
const FITS = {
  story: [{ k: 1.35, capw: 1 }, { k: 1.2, capw: 0.92 }, { k: 1.1, capw: 0.84 }, { k: 1, capw: 0.78 }, { k: 1, capw: 0.7, gap: 0.85, alt: 12 },
    { k: 1, capw: 0.64, gap: 0.85, alt: 0 }],
  hover: [{ k: 1.35, pitch: 1 }, { k: 1.25, pitch: 0.9 }, { k: 1.15, pitch: 0.8 }, { k: 1, pitch: 0.8 }, { k: 1, pitch: 0.7 }],
};
const ACTIVE = new Set(['work', 'nnfc', 'wait']);
const font = (weight, px) => `${weight} ${px.toFixed(2)}px ${FAM}`;

export const ROW_ORDER = ORDER;

export function rowColor(agent) {
  if (agent.role === 'runtime' || agent.role === 'triage') return D.warn;
  return agent.kind === 'reviewer' ? D.reviewer : D.worker;
}

// The colour of a step: its outcome where it has one, else its row's.
export function stepColor(step, agent) {
  return { worker: D.worker, ok: D.ok, fail: D.fail, warn: D.warn, muted: D.muted }[step.color] || (agent ? rowColor(agent) : D.muted);
}

// The way an escalation goes: the coder's failure up to the quick check (triage), the check up to Bello's
// supervisor, the supervisor back down to the coder. Its connectors carry small arrowheads, so the order reads
// without words.
export const ESCALATION = new Set(['trigger', 'escalate', 'intervene']);

// A small arrowhead (an open chevron, as a piece of the connector's own path) halfway along the connector's
// upright part, pointing the way it goes.
export function arrowOf(xf, yf, xt, yt, atSource, k = 1) {
  if (Math.abs(yt - yf) < 18 * k) return '';
  const x = atSource || Math.abs(xt - xf) < 1 ? xf : xt, dir = yt > yf ? 1 : -1, y = (yf + yt) / 2;
  const w = 3 * k, h = 2.6 * k;
  return `M${f1(x - w)} ${f1(y - dir * h)}L${f1(x)} ${f1(y + dir * h * 0.4)}L${f1(x + w)} ${f1(y - dir * h)}`;
}

export const isMilestone = (s) => !!s.milestone || (s.kind === 'batch' && !s.minor);

// A step's ring (or mark) at a size.
function radiusAt(s, k) {
  const R = 10.5 * k;
  return s.kind === 'end' ? R + 2 * k : isMilestone(s) ? R : (s.kind === 'compress' || s.kind === 'activity') ? 8 * k : s.kind === 'test' ? 4.6 * k : 5.6 * k;
}

// The sides a step's words may stand on, the one its row prefers first: never where its connector goes, nor above
// the top row or below the lowest one when no words stand there.
function sidesOf(base, s) {
  const { rowStep, vspan, MAIN, N, hasAbove, hasBelow } = base;
  const row = rowStep.get(s.id), sp = vspan.get(s.id);
  const up = sp && sp[0] < row, down = sp && sp[1] > row;
  const pref = row < MAIN ? ['above', 'below'] : ['below', 'above'];
  return pref.filter((sd) => !(sd === 'above' && up) && !(sd === 'below' && down)
    && !(sd === 'above' && row === 0 && !hasAbove) && !(sd === 'below' && row === N - 1 && !hasBelow));
}

// The rows: every agent that has acted, in a fixed order; a subagent under the agent that started it, the
// one that hands its result back first nearest its parent (so their lines never cross).
export function rowsOf(story) {
  const byId = story.stepById;
  const spawnT = new Map();
  for (const l of story.links) if (l.kind === 'spawn' && byId.has(l.from) && byId.has(l.to)) spawnT.set(byId.get(l.to).agent, byId.get(l.from).t);
  const mergeAt = new Map();
  story.steps.forEach((s, i) => { if (s.kind === 'merge' && s.from && !mergeAt.has(s.from)) mergeAt.set(s.from, i); });
  const acted = story.agents.filter((a) => a.acted && a.role !== 'bello' && ORDER[a.role] != null);
  const subs = acted.filter((a) => a.role === 'subagent');
  const subOrder = (a, b) => ((spawnT.get(a.id) ?? a.first ?? 0) - (spawnT.get(b.id) ?? b.first ?? 0))
    || ((mergeAt.get(a.id) ?? 1e9) - (mergeAt.get(b.id) ?? 1e9)) || ((a.first ?? 0) - (b.first ?? 0));
  const rows = acted.filter((a) => a.role !== 'subagent').sort((a, b) => (ORDER[a.role] - ORDER[b.role]) || ((a.first ?? 0) - (b.first ?? 0)));
  // subagents follow their parent (depth first); one whose parent has no row goes after the coder's group
  const placed = new Set();
  const out = [];
  const visit = (agent, depth) => {
    out.push({ agent, depth });
    placed.add(agent.id);
    for (const child of subs.filter((s) => s.parent === agent.id && !placed.has(s.id)).sort(subOrder)) visit(child, depth + 1);
  };
  for (const agent of rows) visit(agent, 0);
  for (const sub of subs.filter((s) => !placed.has(s.id)).sort(subOrder)) visit(sub, 1);
  return out;
}

export function layoutGraph(story, opts) {
  const fitAll = !!opts.fit;
  const hover = fitAll || opts.captions === 'hover';
  const fits = FITS[hover ? 'hover' : 'story'];
  const maxFit = opts.phone ? 0 : fits.length - 1;
  const base = prepare(story, hover);
  const room = opts.width - opts.headWidth + 1;
  let geometry = null;
  for (let level = 0; level <= maxFit; level++) {
    const G = heightAt(base, opts, hover, fits[level]);
    // A size at which the bare columns are already wider than the area cannot fit, so it is not laid out:
    // a long run would otherwise be laid out at every size on every update, only to end at the last one.
    if (!fitAll && level < maxFit && leastWidth(base, G, hover, fits[level]) > room) continue;
    geometry = layoutAt(story, opts, hover, fitAll, level, base, G);
    if (fitAll || geometry.svgW <= room) break;
  }
  return geometry;
}

// What no size changes: the rows, the steps that are drawn, the links and the columns.
function prepare(story, hover) {
  const byId = story.stepById;
  const steps = story.steps;
  const rowList = rowsOf(story);
  const rows = rowList.map((r) => r.agent);
  const RI = new Map(rows.map((a, i) => [a.id, i]));
  const MAIN = RI.has('coder') ? RI.get('coder') : RI.has('revision') ? RI.get('revision') : Math.max(0, rows.length - 1);
  const rowOf = (s) => {
    if (s.agent === 'bello') return s.lane && RI.has(s.lane) ? RI.get(s.lane) : (rows.length ? MAIN : null);
    return RI.has(s.agent) ? RI.get(s.agent) : null;
  };
  const rowStep = new Map(steps.map((s) => [s.id, rowOf(s)]));
  const drawn = steps.filter((s) => !s.hidden && rowStep.get(s.id) != null);
  const drawnSet = new Set(drawn.map((s) => s.id));
  const stepsOfRow = rows.map(() => []);
  for (const s of steps) { const r = rowStep.get(s.id); if (r != null) stepsOfRow[r].push(s); }

  // ---- links: where each connector's vertical part stands -------------------------------------------
  // Into the coder's row from another row, the vertical stands at the target (the line comes along its own
  // row, then turns into the coder's); out of the coder's row, and between two other rows, at the source.
  const links = [];
  for (const l of story.links) {
    const f = byId.get(l.from), t = byId.get(l.to);
    if (!f || !t) continue;
    const rf = rowStep.get(f.id), rt = rowStep.get(t.id);
    if (rf == null || rt == null) continue;
    if (!drawnSet.has(f.id) && !drawnSet.has(t.id)) continue;
    const atTarget = (rt === MAIN && rf !== MAIN) || f.hidden;
    links.push({ l, f, t, rf, rt, at: atTarget ? t : f });
  }
  const vspan = new Map();
  for (const k of links) {
    if (k.rf === k.rt || k.at.hidden) continue;
    const lo = Math.min(k.rf, k.rt), hi = Math.max(k.rf, k.rt), o = vspan.get(k.at.id);
    vspan.set(k.at.id, o ? [Math.min(o[0], lo), Math.max(o[1], hi)] : [lo, hi]);
  }
  const linked = new Map();
  const addPeer = (a, b) => { if (!linked.has(a)) linked.set(a, new Set()); linked.get(a).add(b); };
  for (const k of links) {
    // a step never shares a column with a step it is linked to, nor with a row its link turns into
    addPeer(k.f.id, 'step:' + k.t.id); addPeer(k.t.id, 'step:' + k.f.id);
    addPeer(k.f.id, 'row:' + k.rt); addPeer(k.t.id, 'row:' + k.rf);
  }

  // ---- columns ------------------------------------------------------------------------------------------
  const cols = [];
  const colOf = new Map();
  for (const s of drawn) {
    const r = rowStep.get(s.id), sp = vspan.get(s.id), peers = linked.get(s.id);
    let c = cols[cols.length - 1];
    let ok = !!c && s.t - c.t0 <= SHARE_S;
    if (ok) {
      for (const o of c.steps) {
        const ro = rowStep.get(o.id), so = vspan.get(o.id), po = linked.get(o.id);
        if (ro === r) { ok = false; break; }
        if ((peers && (peers.has('step:' + o.id) || peers.has('row:' + ro))) || (po && (po.has('step:' + s.id) || po.has('row:' + r)))) { ok = false; break; }
        if ((so && r > so[0] && r < so[1]) || (sp && ro > sp[0] && ro < sp[1])) { ok = false; break; }
        if (sp && so && Math.max(sp[0], so[0]) < Math.min(sp[1], so[1])) { ok = false; break; }
      }
    }
    if (!ok) { c = { t0: s.t, steps: [] }; cols.push(c); }
    c.steps.push(s);
    colOf.set(s.id, cols.length - 1);
  }
  // the columns' times, and whether they only go up (then a moment's place is found by halving)
  const colT = cols.map((c) => c.t0);
  let colsOrdered = true;
  for (let i = 1; i < colT.length && colsOrdered; i++) if (!(colT[i] >= colT[i - 1])) colsOrdered = false;

  const N = rows.length;
  const hasAbove = !hover && drawn.some((s) => rowStep.get(s.id) === 0 && s.captioned);
  const hasBelow = !hover && drawn.some((s) => rowStep.get(s.id) === N - 1 && s.captioned);
  const base = { rowList, rows, RI, MAIN, rowStep, drawn, drawnSet, stepsOfRow, links, vspan, cols, colOf, colT, colsOrdered, N, hasAbove, hasBelow,
    spans: new Map() };
  // the steps of the top row with words above them: the mascot sitting on one lifts its words over its head
  // (graph.js liftCaption), and the graph keeps room for that under the time ruler (heightAt)
  base.topAbove = hover ? [] : drawn.filter((s) => rowStep.get(s.id) === 0 && s.captioned && !['activity', 'compress', 'substart'].includes(s.kind)
    && !(s.kind === 'end' && MAIN === 0) && sidesOf(base, s)[0] === 'above');
  return base;
}

// ---- height: the rows spread over the area; nodes and words grow when there is room -------------------
function heightAt(base, opts, hover, FIT) {
  const { N, hasAbove, hasBelow } = base;
  const avail = Math.max(200, opts.height - 10);
  // The mascot sitting on a step of the top row lifts the step's words over its head (graph.js liftCaption): they rise
  // from the room the top row's words have (as tall as words may be at this size, whatever they say) by as much as the
  // mascot is tall, and the time ruler stays 8 px clear of them. The room for that is part of the layout, the same
  // whatever step the mascot is on and whatever the words say: none without the mascot (opts.lift: its height at a
  // size), on hover, or with no words above the top row.
  const lift = !hover && opts.lift && base.topAbove.length ? opts.lift : null;
  const geo = (k, lines) => {
    const R = 10.5 * k, LH = 14.5 * k, TH = 12.5 * k;
    const capH = lines * LH + TH;
    const above = 16 + (hover ? R + 22 : (hasAbove ? capH + R + 14 : R + 24));
    // the lowest row's name (up to three lines, centred on its row) stays clear of the controls below it
    const bottom = CONTROLS + Math.max(opts.phone ? 0 : 34, hover ? R + 6 : hasBelow ? capH + R + 10 : R + 10);
    const need = lift ? Math.max(...base.topAbove.map((s) => radiusAt(s, k))) + lift(k) + 3 + capH + 8 : 0;
    const head = headroom(need, above, bottom, N, avail), top = above + head;
    const minPitch = hover ? 2 * R + 26 : R + capH + 18;
    const pitch = N > 1 ? (avail - top - bottom) / (N - 1) : Infinity;
    return { k, lines, R, LH, TH, capH, top, head, bottom, minPitch, pitch, avail };
  };
  let G = null;
  for (let k = Math.min(FIT.k, K_MAX); k >= 1 - 1e-9 && !G; k -= 0.05) {
    for (const lines of hover ? [0] : [3, 2]) {
      const g = geo(k, lines);
      if (g.pitch >= g.minPitch * 1.08) { G = g; break; }
    }
  }
  if (!G) { G = geo(1, hover ? 0 : 2); G.pitch = G.minPitch; }  // many agents: the smallest rows, and the area scrolls down
  if (!hover && G.lines === 2) {
    const g3 = geo(G.k, 3);  // three caption lines (narrower captions) when the rows leave room for them
    if (Math.min(g3.pitch, PITCH_MAX) >= g3.R + g3.capH + 10) G = g3;
  }
  return G;
}

// The room that puts the top row `need` px below the time ruler, the rows placed as layoutAt places them (the ruler
// where it is without the room, the rows lower, as far as the room left below them allows; else the rows come closer
// together): the least that does, found by halving (the distance only grows with the room). `above` is the top's
// own room, `bottom` the bottom's.
function headroom(need, above, bottom, N, avail) {
  const distance = (head) => {
    const top = above + head, pitch = N > 1 ? Math.min((avail - top - bottom) / (N - 1), PITCH_MAX) : PITCH_MAX;
    const spare = Math.max(0, avail - top - bottom - (N > 1 ? (N - 1) * pitch : 0));
    const y0 = top + spare / 2 + Math.min(head, spare) / 2;
    return y0 - Math.max(11, y0 - (top - 2));
  };
  if (!(need > 0) || distance(0) >= need) return 0;
  // (with the rows at the top of the area and the ruler at its least height, this much is always enough)
  let lo = 0, hi = Math.max(0, need - above + 11);
  while (hi - lo > 0.01) { const mid = (lo + hi) / 2; if (distance(mid) >= need) hi = mid; else lo = mid; }
  return hi;
}

// The distance between two columns that nothing pushes apart.
const pitchOf = (G, hover, FIT) => (hover ? 2 * G.R + 16 * G.k * (FIT.pitch || 1) : 22 * G.k);

// The least width a size can come out at: its columns one pitch apart, nothing moved right. (A hair less
// than the sum, so that rounding can never make a size that does fit look too wide.)
function leastWidth(base, G, hover, FIT) {
  return Math.ceil(12 * G.k + G.R + Math.max(0, base.cols.length - 1) * pitchOf(G, hover, FIT) + G.R + 16 + 8 - 0.01);
}

function layoutAt(story, opts, hover, fitAll, level, base, G) {
  const FIT = FITS[hover ? 'hover' : 'story'][level];
  const label = opts.timeLabel || clockText;  // elapsed time or the time of day, as the page's setting says
  const live = !story.ended && !story.stopped;
  const measure = opts.measure;
  const { rowList, rows, RI, MAIN, rowStep, drawn, drawnSet, stepsOfRow, links, vspan, cols, colOf, colT, N } = base;
  const avail = G.avail;
  const k = G.k;
  const pitch = Math.min(G.pitch, PITCH_MAX);
  const blockH = N > 1 ? (N - 1) * pitch : 0;
  const spare = Math.max(0, avail - G.top - G.bottom - blockH);
  // the room for the top row's lifted words (G.head) is between the time ruler and the row: the ruler stays where it
  // is without it and the rows go down, as far as the room left below them allows
  const y0 = G.top + spare / 2 + Math.min(G.head, spare) / 2;
  const yOf = (r) => y0 + r * pitch;
  const totalH = Math.max(opts.height, Math.ceil(y0 + blockH + G.bottom));
  const R = G.R, r0 = 5.6 * k;
  const F = { cap: font(400, 11.5 + 2 * (k - 1)), capM: font(500, 11.5 + 2 * (k - 1)), time: font(400, 10 + 1.6 * (k - 1)),
    tag: font(400, 10.5 + 1.6 * (k - 1)) };
  const FS = { cap: 11.5 + 2 * (k - 1), time: 10 + 1.6 * (k - 1), tag: 10.5 + 1.6 * (k - 1) };
  const radius = (s) => radiusAt(s, k);

  // ---- words: caption blocks (story) and the marks' counts ------------------------------------------------
  const CAPW = (G.lines === 3 ? 128 : 160) * Math.min(k, 1.2) * (FIT.capw || 1);
  // As few balanced lines as fit the width, never cut (wider first); a "·" stays with the word before it.
  const wrapTokens = (tokens, maxW, f, maxLines) => {
    const lines = [];
    let line = '';
    for (const tk of tokens) {
      const tryLine = line ? line + ' ' + tk : tk;
      if (!line || measure(tryLine, f) <= maxW) { line = tryLine; continue; }
      lines.push(line);
      line = tk;
      if (lines.length === maxLines) return null;
    }
    if (line) lines.push(line);
    return lines.length <= maxLines ? lines : null;
  };
  const balanced = (text, f) => {
    const full = measure(text, f);
    if (full <= CAPW * 0.8) return [text];
    const tokens = [];
    for (const w of String(text).split(/\s+/).filter(Boolean)) { if (w === '·' && tokens.length) tokens[tokens.length - 1] += ' ·'; else tokens.push(w); }
    const most = Math.max(2, G.lines);
    for (let n = 2; n <= most; n++) {
      for (let w = Math.max(60, Math.ceil(full / n)); w <= CAPW + (n === most ? 14 : 0); w += 3) {
        const r = wrapTokens(tokens, w, f, n);
        if (r) return r;
      }
    }
    for (let w = CAPW; w <= CAPW * 1.8; w += 6) { const r = wrapTokens(tokens, w, f, most); if (r) return r; }
    return wrapTokens(tokens, 1e9, f, 1);
  };
  // A story step's title: one line if it is short, else two lines as even as they come in a measure up to 1.6 times
  // the usual one, and only a title longer than that wraps as other words do.
  const storyLines = (text, f) => {
    const full = measure(text, f), wide = CAPW * 1.6;
    if (full <= CAPW * 0.8) return [text];
    const tokens = String(text).split(/\s+/).filter(Boolean);
    for (let w = Math.max(60, Math.ceil(full / 2)); w <= wide; w += 3) { const r = wrapTokens(tokens, w, f, 2); if (r) return r; }
    return balanced(text, f);
  };
  const blocks = new Map();
  const inlines = new Map();
  for (const s of drawn) {
    const row = rowStep.get(s.id);
    if (s.kind === 'activity') {
      const text = String(s.count);
      inlines.set(s.id, { text, w: measure(text, F.tag), dx: 12 * k });
      continue;
    }
    if (s.kind === 'compress') {
      const text = hover && (s.count || 0) >= 2 ? '×' + s.count : '';
      inlines.set(s.id, { text, w: text ? measure(text, F.tag) : 0, dx: text ? 10 * k + 2 : 2 });
      continue;  // the compression mark is its arrows only: its words are in its hover card and details
    }
    if (hover || s.kind === 'substart') continue;  // a subagent's name is in the left column
    // Only the steps that tell the story have words, their title and its time, in at most two lines where there is
    // room; every other step says itself on hover and in the panel.
    if (!s.captioned) continue;
    const lines = storyLines(s.caption, isMilestone(s) ? F.capM : F.cap);
    const color = isMilestone(s) ? D.captionStrong : D.caption, weight = isMilestone(s) ? 500 : 400;
    const time = label(s.kind === 'verdict' && s.live && s.start != null ? s.start : s.t), tag = s.tag || null;
    const lw = lines.map((ln) => measure(ln, weight === 500 ? F.capM : F.cap));
    const tw = (time ? measure(time, F.time) : 0) + (time && tag ? 7 : 0) + (tag ? measure(tag, F.tag) : 0);
    blocks.set(s.id, { lines, time, tag, color, weight, w: Math.ceil(Math.max(0, ...lw, tw)), h: lines.length * G.LH + (time || tag ? G.TH : 0),
      lo: -Math.min(radius(s), 6), end: s.kind === 'end' && row === MAIN });
  }
  const sidesFor = (s) => sidesOf(base, s);
  const bandOf = (row, sd) => (sd === 'above' ? row - 0.5 : row + 0.5);

  // ---- x: compact columns, moved right only as far as words and connectors need ------------------------
  const GAP = 10 * k * (FIT.gap || 1), VGAP = 8 * k, ALT = FIT.alt ?? 30;
  const PITCH = pitchOf(G, hover, FIT);
  const X = [];
  const ends = new Map();
  const endOf = (key) => (ends.has(key) ? ends.get(key) : -1e9);
  const bump = (key, v) => ends.set(key, Math.max(endOf(key), v));
  const side = new Map();
  let capRight = 0, liftRight = 0;
  const left0 = 12 * k + R;
  for (let ci = 0; ci < cols.length; ci++) {
    const col = cols[ci];
    let x = ci === 0 ? left0 : X[ci - 1] + PITCH;
    const choices = [];
    for (const s of col.steps) {
      const row = rowStep.get(s.id), r = radius(s);
      x = Math.max(x, endOf('row:' + row) + GAP + r);
      // a ring larger than the gap above a small step's words (the end) stays clear of the words beside its row
      if (r > r0 + 6 * k) for (const b of [row - 0.5, row + 0.5]) x = Math.max(x, endOf('band:' + b) + 4 * k + r);
      const sp = vspan.get(s.id);
      if (sp) {
        for (let b = sp[0] + 0.5; b < sp[1]; b += 1) x = Math.max(x, endOf('band:' + b) + VGAP);
        for (let l = sp[0] + 1; l < sp[1]; l++) x = Math.max(x, endOf('row:' + l) + VGAP);
      }
      const blk = blocks.get(s.id);
      if (blk && blk.end) { for (const b of [row - 0.5, row + 0.5]) x = Math.max(x, endOf('band:' + b) + GAP); continue; }
      if (blk) choices.push({ s, blk, row, sides: sidesFor(s) });
    }
    const need = (ch, sd) => endOf('band:' + bandOf(ch.row, sd)) + GAP - ch.blk.lo;
    for (const ch of choices) {
      if (!ch.sides.length) { ch.side = null; continue; }
      if (ch.sides.length === 1) { ch.side = ch.sides[0]; x = Math.max(x, need(ch, ch.side)); continue; }
      const a = Math.max(x, need(ch, ch.sides[0])), b = Math.max(x, need(ch, ch.sides[1]));
      // the steps that tell the story keep their side (all the supervisor's words above its row, say), however far
      // their column has to move for it; other words take the other side when that saves room
      ch.side = ch.s.captioned || a <= b + ALT ? ch.sides[0] : ch.sides[1];
      x = Math.max(x, need(ch, ch.side));
    }
    X[ci] = x;
    for (const ch of choices) {
      if (!ch.side) continue;
      side.set(ch.s.id, ch.side);
      bump('band:' + bandOf(ch.row, ch.side), x + ch.blk.lo + ch.blk.w);
      capRight = Math.max(capRight, x + ch.blk.lo + ch.blk.w);
      if (ch.row === 0 && ch.side === 'above') liftRight = Math.max(liftRight, x + ch.blk.lo + ch.blk.w);
    }
    for (const s of col.steps) {
      const row = rowStep.get(s.id), inl = inlines.get(s.id), blk = blocks.get(s.id);
      bump('row:' + row, x + radius(s) + (inl ? inl.dx + inl.w : 0));
      if (blk && blk.end) {  // the end's words sit right of its ring, across its row
        side.set(s.id, 'right');
        const right = x + radius(s) + 8 + blk.w;
        for (const key of ['row:' + row, 'band:' + (row - 0.5), 'band:' + (row + 0.5)]) bump(key, right);
        capRight = Math.max(capRight, right);
      }
    }
  }
  // Fit: the whole run in the width at once; columns closer than their nodes overlap rather than scroll.
  if (fitAll && X.length > 1) {
    const room = Math.max(200, opts.width - opts.headWidth - 40);
    const width = X[X.length - 1] + R + 16;
    if (width > room) {
      const scale = (room - left0 - R - 16) / Math.max(1, X[X.length - 1] - left0);
      for (let i = 0; i < X.length; i++) X[i] = left0 + (X[i] - left0) * scale;
      ends.clear();
      for (let ci = 0; ci < cols.length; ci++) for (const s of cols[ci].steps) bump('row:' + rowStep.get(s.id), X[ci] + radius(s));
    }
  }
  // x of a moment between columns: where an agent starts or stops working, and hidden steps
  const xt = (t) => {
    if (!cols.length) return left0;
    if (t <= colT[0]) return X[0];
    let i = 1;  // the first column that starts after the moment
    if (base.colsOrdered) {
      let hi = cols.length;
      while (i < hi) { const mid = (i + hi) >> 1; if (t < colT[mid]) hi = mid; else i = mid + 1; }
    } else {
      while (i < cols.length && !(t < colT[i])) i++;
    }
    if (i < cols.length) { const f = (t - colT[i - 1]) / Math.max(1e-6, colT[i] - colT[i - 1]); return X[i - 1] + (X[i] - X[i - 1]) * f; }
    return X[X.length - 1] + Math.min(PITCH, Math.max(0, t - colT[colT.length - 1]) * 2);
  };
  const xs = new Map();
  for (const s of drawn) xs.set(s.id, X[colOf.get(s.id)]);
  for (const kx of links) {  // hidden steps stand where their connector turns
    if (kx.t.hidden && !xs.has(kx.t.id) && xs.has(kx.f.id) && kx.at === kx.f) xs.set(kx.t.id, xs.get(kx.f.id));
    if (kx.f.hidden && !xs.has(kx.f.id) && xs.has(kx.t.id)) xs.set(kx.f.id, Math.min(xs.get(kx.t.id), Math.max(xt(kx.f.t), xs.get(kx.t.id) - 40 * k)));
  }
  const xOf = (s) => (xs.has(s.id) ? xs.get(s.id) : xt(s.t));

  // ---- now (live): one thin line just after the latest column, and what comes next -----------------------
  const lastX = X.length ? X[X.length - 1] : left0;
  let rowRight = -1e9;
  for (const [key, v] of ends) if (key.startsWith('row:')) rowRight = Math.max(rowRight, v);
  // words over the top row that the mascot lifts rise to the height of now's time under the ruler: now stands far
  // enough right of them for its time to stay clear (measured as its widest digits, so it does not move each second)
  const clockHalf = live && liftRight && opts.lift ? measure(label(story.now).replace(/\d/g, '0'), F.time) / 2 : 0;
  const nowX = live ? Math.max(lastX + 30 * k, rowRight + 14, hover ? 0 : capRight + 12, clockHalf ? liftRight + 4 + clockHalf : 0) : null;
  const nextText = live && story.next ? 'next: ' + story.next : '';
  const nextW = nextText ? measure(nextText, F.tag) : 0;
  let contentRight = Math.max(lastX + R + 16, rowRight + 8, capRight + 8);
  if (live) contentRight = Math.max(contentRight, nowX + 14 + nextW);
  const svgW = Math.max(opts.width - opts.headWidth, Math.ceil(contentRight + 8));

  // ---- the agents' lines: solid while working, dashed while waiting for others, nothing while idle --------
  const styleOf = (a, ta, tb) => {
    if (!a.segs || !a.segs.length) return 'solid';
    const lo = Math.min(ta, tb), hi = Math.max(ta, tb);
    if (hi - lo < 0.5) return 'solid';
    // only the stretches that can overlap the span are read: those that start before its end and, of
    // those, from the first one on that ends after its start
    const span = spanOf(base, a, story.now);
    let from = 0, to = a.segs.length;
    if (span) {
      let lo2 = 0, hi2 = to;
      while (lo2 < hi2) { const mid = (lo2 + hi2) >> 1; if (span.t0[mid] >= hi) hi2 = mid; else lo2 = mid + 1; }
      to = lo2;
      lo2 = 0; hi2 = to;
      while (lo2 < hi2) { const mid = (lo2 + hi2) >> 1; if (span.end[mid] > lo) hi2 = mid; else lo2 = mid + 1; }
      from = lo2;
    }
    let act = 0, wait = 0;
    for (let i = from; i < to; i++) {
      const g = a.segs[i];
      if (!ACTIVE.has(g.type)) continue;
      const o = Math.min(hi, g.t1 == null ? story.now : g.t1) - Math.max(lo, g.t0);
      if (o <= 0) continue;
      act += o;
      if (g.type === 'wait') wait += o;
    }
    if (act < 0.1 * (hi - lo)) return 'none';
    return wait >= 0.4 * (hi - lo) ? 'dashed' : 'solid';
  };
  const lineSegs = [];
  for (const a of rows) {
    const row = RI.get(a.id), y = yOf(row), color = rowColor(a);
    const pts = [];
    for (const s of stepsOfRow[row]) if (drawnSet.has(s.id) || xs.has(s.id)) pts.push({ x: xOf(s), t: s.t });
    const act = a.segs.filter((g) => ACTIVE.has(g.type) && g.t0 <= story.now);
    const known = new Set(pts.map((p) => p.t.toFixed(2)));
    for (const g of act) {
      for (const tt of [g.t0, g.t1 == null ? null : Math.min(g.t1, story.now)]) {
        if (tt == null || known.has(tt.toFixed(2))) continue;
        known.add(tt.toFixed(2));
        pts.push({ x: Math.min(xt(tt), lastX + PITCH), t: tt, edge: true });
      }
    }
    if (act.length) {
      const t0 = act[0].t0, t1 = Math.min(story.now, act[act.length - 1].t1 == null ? story.now : act[act.length - 1].t1);
      if (!pts.length || t0 < pts.reduce((m, p) => Math.min(m, p.t), Infinity) - 0.5) pts.push({ x: xt(t0), t: t0 });
      if (live && ACTIVE.has(a.nowType)) pts.push({ x: nowX - 2, t: story.now });
      else if (t1 > pts.reduce((m, p) => Math.max(m, p.t), -Infinity) + 0.5) pts.push({ x: Math.min(xt(t1), lastX + PITCH), t: t1 });
    }
    pts.sort((p, q) => (p.t - q.t) || (p.x - q.x));
    let pieces = [];
    for (let i = 0; i + 1 < pts.length; i++) {
      const p = pts[i], q = pts[i + 1];
      let st = styleOf(a, p.t, q.t);
      if (st === 'none' && row === MAIN && i === 0 && !p.edge) st = 'solid';  // the coder's line starts at the task
      const x1 = Math.min(p.x, q.x), x2 = Math.max(p.x, q.x);
      if (x2 - x1 >= 0.5) pieces.push({ x1, x2, st });
    }
    const merge = () => {
      const merged = [];
      for (const pc of pieces) {
        const last = merged[merged.length - 1];
        if (last && last.st === pc.st && pc.x1 - last.x2 < 1) last.x2 = Math.max(last.x2, pc.x2);
        else merged.push({ ...pc });
      }
      pieces = merged;
    };
    merge();
    for (let i = 0; i < pieces.length; i++) {  // a piece shorter than a node takes its longer neighbour's style
      const pc = pieces[i];
      if (pc.x2 - pc.x1 >= 16 * k || pc.st === 'none') continue;
      const nb = [pieces[i - 1], pieces[i + 1]].filter((z) => z && z.st !== 'none').sort((u, v) => (v.x2 - v.x1) - (u.x2 - u.x1))[0];
      if (nb) pc.st = nb.st;
    }
    merge();
    for (const pc of pieces) if (pc.st !== 'none') lineSegs.push({ agent: a.id, x1: pc.x1, x2: pc.x2, y, color, dashed: pc.st === 'dashed' });
  }

  // ---- connectors: right angles with rounded corners, only where something passes between agents -------
  const RR = 8 * k;
  const connectors = [];
  for (const kx of links) {
    const xf = xOf(kx.f), xt2 = xOf(kx.t), yf = yOf(kx.rf), yt = yOf(kx.rt);
    const other = kx.rf !== MAIN ? rows[kx.rf] : rows[kx.rt];
    const color = kx.l.kind === 'skipped' ? D.link : rowColor(other);
    const dir = yt > yf ? 1 : -1;
    let d, vx;
    if (kx.rf === kx.rt) { d = `M${f1(xf)} ${f1(yf)}H${f1(xt2)}`; vx = null; }
    else if (kx.at === kx.f) {  // down or up at the source, then along the target's row
      vx = xf;
      d = Math.abs(xt2 - xf) < 1 ? `M${f1(xf)} ${f1(yf)}V${f1(yt)}`
        : `M${f1(xf)} ${f1(yf)}V${f1(yt - dir * RR)}Q${f1(xf)} ${f1(yt)} ${f1(xf + RR * Math.sign(xt2 - xf))} ${f1(yt)}H${f1(xt2)}`;
    } else {                    // along the source's row, then down or up into the target
      vx = xt2;
      d = Math.abs(xt2 - xf) < 1 ? `M${f1(xt2)} ${f1(yf)}V${f1(yt)}`
        : `M${f1(xf)} ${f1(yf)}H${f1(xt2 - RR * Math.sign(xt2 - xf))}Q${f1(xt2)} ${f1(yf)} ${f1(xt2)} ${f1(yf + dir * RR)}V${f1(yt)}`;
    }
    const arrow = ESCALATION.has(kx.l.kind) && kx.rf !== kx.rt;
    if (arrow) d += arrowOf(xf, yf, xt2, yt, kx.at === kx.f, k);
    connectors.push({ from: kx.f.id, to: kx.t.id, kind: kx.l.kind, d, color, dashed: !!kx.l.dashed, arrow,
      vx, vy0: Math.min(yf, yt), vy1: Math.max(yf, yt), hy: kx.at === kx.f ? yt : yf, hx0: Math.min(xf, xt2), hx1: Math.max(xf, xt2),
      id: kx.l.id, xf, yf, xt: xt2, yt, rf: kx.rf, rt: kx.rt, atSource: kx.at === kx.f, rr: RR });
  }

  // ---- nodes, marks and captions --------------------------------------------------------------------------
  const nodes = drawn.map((s) => {
    const row = rowStep.get(s.id);
    return { step: s, id: s.id, row, col: colOf.get(s.id), x: xOf(s), y: yOf(row), r: radius(s), color: stepColor(s, rows[row]), rowColor: rowColor(rows[row]),
      inline: inlines.get(s.id) || null };
  });
  const captions = [];
  for (const n of nodes) {
    const blk = blocks.get(n.id), sd = side.get(n.id);
    if (!blk || !sd) continue;
    const x0 = sd === 'right' ? n.x + n.r + 8 : n.x + blk.lo;
    const top = sd === 'right' ? n.y - blk.h / 2 : sd === 'above' ? n.y - n.r - 6 * k - blk.h : n.y + n.r + 6 * k;
    captions.push({ id: n.id, side: sd, x0, y0: top, x1: x0 + blk.w, y1: top + blk.h, lines: blk.lines, time: blk.time, tag: blk.tag,
      color: blk.color, weight: blk.weight });
  }

  // ---- the time ruler: the clock where a column starts, every ~120 px --------------------------------------
  const ruler = [];
  let lastLabel = -1e9, lastText = '';
  const rulerY = Math.max(11, y0 - (hover ? R + 18 : G.top - 2));
  for (let ci = 0; ci < cols.length; ci++) {
    const text = label(cols[ci].t0);
    if (X[ci] - lastLabel < 120 * Math.min(k, 1.15) || text === lastText) continue;  // never the same time twice
    ruler.push({ x: X[ci], y: rulerY, t: cols[ci].t0, text });
    lastLabel = X[ci];
    lastText = text;
  }

  let now = null;
  if (live) {
    // (its top and its time just under the ruler, the room for lifted words included)
    const ya = Math.max(14, yOf(0) - (hover ? R + 14 : Math.min(G.capH + R + G.head, yOf(0) - 20))), yb = yOf(Math.max(0, N - 1)) + R + 10;
    const cuts = captions.filter((c) => c.x0 <= nowX && c.x1 >= nowX).map((c) => [c.y0 - 2, c.y1 + 2]).sort((p, q) => p[0] - q[0]);
    now = { x: nowX, ya, yb, cuts, label: label(story.now), next: nextText ? { x: nowX + 10, y: yOf(MAIN), text: nextText } : null };
  }

  const nameSize = opts.phone ? 11 : Math.min(13.5, 12.5 + (k - 1) / 0.35);
  return {
    level, hover, fit: fitAll, k, R, pitch, lines: G.lines, head: G.head, FS, rows: rowList.map((r, i) => ({ agent: r.agent, depth: r.depth, y: yOf(i), color: rowColor(r.agent) })),
    nodes, captions, connectors, lineSegs, ruler, now, cols: cols.map((c, i) => ({ t0: c.t0, x: X[i], steps: c.steps.map((s) => s.id) })),
    svgW, totalH, contentRight, nameSize, headWidth: opts.headWidth, main: MAIN,
  };
}

// An agent's stretches as two rows of numbers, for finding the ones that overlap a span: where each
// starts, and the latest end so far. Null when they are not in the order of their starts (then all are read).
function spanOf(base, agent, now) {
  if (base.spans.has(agent.id)) return base.spans.get(agent.id);
  const n = agent.segs.length;
  const t0 = new Float64Array(n), end = new Float64Array(n);
  let ordered = true, latest = -Infinity;
  for (let i = 0; i < n && ordered; i++) {
    const g = agent.segs[i];
    const e = g.t1 == null ? now : g.t1;
    if (!(i === 0 || g.t0 >= t0[i - 1]) || !(g.t0 === g.t0) || !(e === e)) ordered = false;
    t0[i] = g.t0;
    latest = Math.max(latest, e);
    end[i] = latest;
  }
  const span = ordered ? { t0, end } : null;
  base.spans.set(agent.id, span);
  return span;
}

export const f1 = (v) => (Math.round(v * 10) / 10).toString();

export function clockText(sec) {
  const s = Math.max(0, Math.floor(sec + 1e-6));
  const h = Math.floor(s / 3600);
  const mm = String(Math.floor((s % 3600) / 60)).padStart(2, '0');
  const ss = String(s % 60).padStart(2, '0');
  return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}
