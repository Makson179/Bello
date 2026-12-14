// Formatting helpers and the design's color tokens (DESIGN.md "Colors and type").

export const BG = '#0D0F12';

export const COLORS = {
  task: '#E8EBEF',
  coder: '#5EC8FF',
  revision: '#5EC8FF',
  subagent: '#A99BFF',
  runtime: '#FFB547',
  triage: '#9AA3B2',
  completion: '#63DB98',
  adversary: '#FF7A8C',
  checker: '#FF7A8C',
  bello: '#63DB98',
  system: '#9AA3B2',
};

export const PILL = {
  ok: '#7BE3AA',
  run: '#FFD08A',
  fail: '#FF8E9C',
  distill: '#73D9CB',
  nnfc: '#5EC8FF',
  muted: '#9AA3B2',
  runtime: '#FFB547',
  completion: '#63DB98',
  adversary: '#FF7A8C',
  subagent: '#A99BFF',
  coder: '#5EC8FF',
  warn: '#FFD08A',
};

export function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }

// An agent counts as busy only while the run can still move.
const BUSY_STATES = new Set(['working', 'waiting']);
export function isBusy(run, agent) {
  return !!agent && BUSY_STATES.has(agent.state) && run.alive !== false && !run.ended;
}

// Nothing moves although the run did not end: its controller is gone, or a replay
// reached the end of a recording that stops before the run's outcome.
export function isStopped(run) { return !run.ended && (run.alive === false || !!(run.replay && run.replay.finished)); }

// A replay paused by the person (Pause, or opened with --until): nothing moves until Play.
export function isPausedReplay(run) { return !!(run.replay && !run.replay.playing && !run.replay.finished && !run.ended); }

const SETTLED_STATES = new Set(['done', 'closed']);
export function isSettled(agent) { return !!agent && SETTLED_STATES.has(agent.state); }

// Whether any part of the savings was recorded (otherwise the total reads as a dash).
export function savingsRecorded(run, savings) {
  const parts = (savings && savings.parts) || [];
  return !parts.length || run.activity !== false || parts.some((p) => p.recorded && !p.off && (p.tokens > 0 || p.key !== 'triage'));
}

// What an agent does, as the "Now" popover and the agent card say it.
export function doingText(run, agent) {
  const doing = (agent && agent.doing) || '';
  if (!isStopped(run) || isSettled(agent)) return doing;
  return doing ? 'Stopped. Last: ' + doing : 'Stopped';
}

export function hexA(hex, a) {
  const n = parseInt(String(hex).slice(1), 16);
  return 'rgba(' + ((n >> 16) & 255) + ', ' + ((n >> 8) & 255) + ', ' + (n & 255) + ', ' + a + ')';
}

export function clock(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const mm = String(m).padStart(2, '0') + ':' + String(s).padStart(2, '0');
  return h ? h + ':' + mm : mm;
}

export function dur(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  if (sec < 1) return '<1s';
  if (sec < 60) return sec + 's';
  if (sec < 3600) { const m = Math.floor(sec / 60), s = sec % 60; return m + 'm ' + String(s).padStart(2, '0') + 's'; }
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60);
  return h + 'h ' + String(m).padStart(2, '0') + 'm';
}

// A run's length in words: "45 s", "1 min 20 s", "12 min", "2 h 5 min".
export function humanDur(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  if (sec < 1) return 'less than a second';
  if (sec < 60) return sec + ' s';
  if (sec < 3600) { const m = Math.floor(sec / 60), s = sec % 60; return m + ' min' + (s ? ' ' + s + ' s' : ''); }
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60);
  return h + ' h' + (m ? ' ' + m + ' min' : '');
}

// A step's time as the settings ask: time since the run started, or the clock time.
export function timeText(model, t0) {
  if (t0 == null) return '';
  if (model.timeMode === 'clock') return wallTime(t0);
  const start = model.run.started;
  return start == null ? '' : clock(t0 - start);
}

export function kTok(n) {
  if (n == null || !isFinite(n)) return '–';
  if (n >= 1e6) return (n / 1e6).toFixed(1) + 'M';
  return n >= 1000 ? (n / 1000).toFixed(1) + 'k' : String(Math.round(n));
}

export function num(n) {
  if (n == null || !isFinite(n)) return '–';
  return Math.round(n).toLocaleString('en-US');
}

export function wallTime(epoch) {
  if (!epoch) return '';
  const d = new Date(epoch * 1000);
  return d.toLocaleString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
}

// Small DOM builder: el('span', {class: 'x', style: {left: '4px'}}, 'text', child)
export function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const key of Object.keys(attrs)) {
      const value = attrs[key];
      if (value == null || value === false) continue;
      if (key === 'class') node.className = value;
      else if (key === 'style') Object.assign(node.style, value);
      else if (key === 'text') node.textContent = value;
      else if (key.startsWith('on') && typeof value === 'function') node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? '' : String(value));
    }
  }
  for (const child of children) {
    if (child == null || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

export function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); return node; }

// Design variants for M to choose from (2026-12-14), behind flags in the page's address that combine
// (?deco=b&card=a&open=c): `deco` the New Year dress (a to d), `card` the card the Saved badge opens (a to d), `open` how
// that card meets the badge (a to c). Without a flag the page is as it is. Read once, as the page loads, and put on
// <html> as classes (deco-b, card-a, open-c) for the style sheets.
export const VARIANT = (() => {
  let asked = null;
  try { asked = new URLSearchParams(window.location.search); } catch (err) { asked = null; }
  const pick = (key, allowed) => { const v = asked ? asked.get(key) : null; return v && v.length === 1 && allowed.includes(v) ? v : ''; };
  const out = Object.freeze({ deco: pick('deco', 'abcd'), card: pick('card', 'abcd'), open: pick('open', 'abc') });
  if (typeof document !== 'undefined' && document.documentElement) {
    for (const key of Object.keys(out)) if (out[key]) document.documentElement.classList.add(key + '-' + out[key]);
  }
  return out;
})();
