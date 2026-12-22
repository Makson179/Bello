// Stroke icons, 24x24 viewBox, drawn at 15px (DESIGN.md "Label"). The first set is
// copied from the prototype; the rest follow the same style for kinds the product adds.

const SVG_NS = 'http://www.w3.org/2000/svg';

// Each icon: list of [tag, attributes].
const ICONS = {
  task: [['path', { d: 'M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z' }], ['path', { d: 'M14 3v5h5' }], ['path', { d: 'M9 13h6' }], ['path', { d: 'M9 17h6' }]],
  // The eye is supervision watching the coder; reads are an open book.
  watch: [['path', { d: 'M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z' }], ['circle', { cx: 12, cy: 12, r: 3 }]],
  read: [['path', { d: 'M2 4h6a4 4 0 0 1 4 4v13a3 3 0 0 0-3-3H2z' }], ['path', { d: 'M22 4h-6a4 4 0 0 0-4 4v13a3 3 0 0 1 3-3h7z' }]],
  spawn: [['circle', { cx: 12, cy: 5, r: 2 }], ['circle', { cx: 6, cy: 19, r: 2 }], ['circle', { cx: 18, cy: 19, r: 2 }], ['path', { d: 'M12 7v4' }], ['path', { d: 'M6 17v-1a3 3 0 0 1 3-3h6a3 3 0 0 1 3 3v1' }]],
  spawned: [['path', { d: 'M7 5v14l11-7z' }]],
  write: [['path', { d: 'M12 20h9' }], ['path', { d: 'M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z' }]],
  exec: [['polyline', { points: '4 17 10 11 4 5' }], ['line', { x1: 12, y1: 19, x2: 20, y2: 19 }]],
  recv: [['path', { d: 'M12 4v11' }], ['polyline', { points: '7 10 12 15 17 10' }], ['path', { d: 'M5 20h14' }]],
  send: [['path', { d: 'M7 17 17 7' }], ['polyline', { points: '8 7 17 7 17 16' }]],
  think: [['path', { d: 'M21 15a2 2 0 0 1-2 2H8l-5 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z' }]],
  nnfc: [['polyline', { points: '4 14 10 14 10 20' }], ['polyline', { points: '20 10 14 10 14 4' }], ['line', { x1: 14, y1: 10, x2: 21, y2: 3 }], ['line', { x1: 3, y1: 21, x2: 10, y2: 14 }]],
  ready: [['path', { d: 'M5 22V4' }], ['path', { d: 'M5 4h12l-2 4 2 4H5' }]],
  // A run that stopped without an end Bello recorded.
  stop: [['rect', { x: 6, y: 6, width: 12, height: 12, rx: 2 }]],
  // The findings checker: a funnel, what passes through it reaches the coder.
  funnel: [['path', { d: 'M3 4h18l-7 8.5V19l-4 2v-8.5z' }]],
  done: [['circle', { cx: 12, cy: 12, r: 9 }], ['polyline', { points: '8 12.5 11 15.5 16 9.5' }]],
  web: [['circle', { cx: 12, cy: 12, r: 9 }], ['path', { d: 'M3 12h18' }], ['path', { d: 'M12 3a14 14 0 0 1 0 18' }], ['path', { d: 'M12 3a14 14 0 0 0 0 18' }]],
  triage: [['path', { d: 'M3 4h18l-7 8v6l-4 2v-8z' }]],
  alert: [['path', { d: 'M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z' }], ['line', { x1: 12, y1: 9, x2: 12, y2: 13 }], ['line', { x1: 12, y1: 17, x2: 12.01, y2: 17 }]],
  review: [['path', { d: 'M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z' }], ['polyline', { points: '9 12 11 14 15 10' }]],
  attack: [['circle', { cx: 12, cy: 12, r: 9 }], ['line', { x1: 12, y1: 2, x2: 12, y2: 6 }], ['line', { x1: 12, y1: 18, x2: 12, y2: 22 }], ['line', { x1: 2, y1: 12, x2: 6, y2: 12 }], ['line', { x1: 18, y1: 12, x2: 22, y2: 12 }]],
  // Product additions in the same style.
  search: [['circle', { cx: 11, cy: 11, r: 7 }], ['line', { x1: 21, y1: 21, x2: 16.65, y2: 16.65 }]],
  list: [['path', { d: 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z' }]],
  tool: [['path', { d: 'M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.6 2.6-2.4-.6-.6-2.4z' }]],
  plan: [['line', { x1: 10, y1: 6, x2: 21, y2: 6 }], ['line', { x1: 10, y1: 12, x2: 21, y2: 12 }], ['line', { x1: 10, y1: 18, x2: 21, y2: 18 }], ['polyline', { points: '3 6 4.5 7.5 7 5' }], ['polyline', { points: '3 12 4.5 13.5 7 11' }], ['polyline', { points: '3 18 4.5 19.5 7 17' }]],
  error: [['circle', { cx: 12, cy: 12, r: 9 }], ['line', { x1: 15, y1: 9, x2: 9, y2: 15 }], ['line', { x1: 9, y1: 9, x2: 15, y2: 15 }]],
  restart: [['polyline', { points: '1 4 1 10 7 10' }], ['path', { d: 'M3.5 15a9 9 0 1 0 2.1-9.4L1 10' }]],
  goal: [['circle', { cx: 12, cy: 12, r: 9 }], ['circle', { cx: 12, cy: 12, r: 5 }], ['circle', { cx: 12, cy: 12, r: 1 }]],
  approval: [['path', { d: 'M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z' }], ['path', { d: 'M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6' }], ['line', { x1: 12, y1: 17, x2: 12.01, y2: 17 }]],
  deny: [['circle', { cx: 12, cy: 12, r: 9 }], ['line', { x1: 5.6, y1: 5.6, x2: 18.4, y2: 18.4 }]],
  partial: [['circle', { cx: 12, cy: 12, r: 9, 'stroke-dasharray': '3 3' }], ['line', { x1: 12, y1: 8, x2: 12, y2: 12 }], ['line', { x1: 12, y1: 16, x2: 12.01, y2: 16 }]],
  report: [['path', { d: 'M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z' }], ['path', { d: 'M14 3v5h5' }], ['polyline', { points: '9 15 11 17 15 13' }]],
  return: [['polyline', { points: '9 14 4 9 9 4' }], ['path', { d: 'M20 20v-7a4 4 0 0 0-4-4H4' }]],
  revision: [['circle', { cx: 6, cy: 6, r: 2 }], ['circle', { cx: 6, cy: 18, r: 2 }], ['circle', { cx: 18, cy: 8, r: 2 }], ['path', { d: 'M6 8v8' }], ['path', { d: 'M18 10a6 6 0 0 1-6 6H8' }]],
  reasoning: [['path', { d: 'M9 18h6' }], ['path', { d: 'M10 22h4' }], ['path', { d: 'M12 2a7 7 0 0 0-4 12.7V16h8v-1.3A7 7 0 0 0 12 2z' }]],
  gap: [['circle', { cx: 12, cy: 12, r: 9 }], ['polyline', { points: '12 7 12 12 15 14' }]],
  unknown: [['circle', { cx: 12, cy: 12, r: 9 }], ['path', { d: 'M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6' }], ['line', { x1: 12, y1: 17, x2: 12.01, y2: 17 }]],
  close: [['line', { x1: 6, y1: 6, x2: 18, y2: 18 }], ['line', { x1: 18, y1: 6, x2: 6, y2: 18 }]],
  play: [['path', { d: 'M7 4v16l13-8z', fill: 'currentColor', stroke: 'none' }]],
  pause: [['rect', { x: 6, y: 4, width: 4, height: 16, rx: 1, fill: 'currentColor', stroke: 'none' }], ['rect', { x: 14, y: 4, width: 4, height: 16, rx: 1, fill: 'currentColor', stroke: 'none' }]],
  chevron: [['polyline', { points: '9 6 15 12 9 18' }]],
  down: [['polyline', { points: '6 9 12 15 18 9' }]],
  up: [['polyline', { points: '6 15 12 9 18 15' }]],
  arrowDown: [['line', { x1: 12, y1: 5, x2: 12, y2: 19 }], ['polyline', { points: '19 12 12 19 5 12' }]],
  // The rail of the tree view: the map, and the settings.
  share: [['circle', { cx: 18, cy: 5, r: 3 }], ['circle', { cx: 6, cy: 12, r: 3 }], ['circle', { cx: 18, cy: 19, r: 3 }], ['path', { d: 'm8.6 13.5 6.8 4' }], ['path', { d: 'm15.4 6.5-6.8 4' }]],
  sliders: [['path', { d: 'M4 6h10M18 6h2M4 12h2M10 12h10M4 18h10M18 18h2' }], ['circle', { cx: 16, cy: 6, r: 2 }], ['circle', { cx: 8, cy: 12, r: 2 }], ['circle', { cx: 16, cy: 18, r: 2 }]],
  // The run graph: results of a command, Smart Execution, a review that did not happen, follow, the graph.
  ok: [['path', { d: 'M5 12.5l4.5 4.5L19 7.5' }]],
  fail: [['path', { d: 'M7 7l10 10 M17 7L7 17' }]],
  batch: [['path', { d: 'M12 3l9 5-9 5-9-5z' }], ['path', { d: 'M3 13l9 5 9-5' }]],
  skip: [['path', { d: 'M5 12h14' }], ['path', { d: 'M15 8l4 4-4 4' }]],
  bolt: [['path', { d: 'M13 2L4 14h7l-1 8 9-12h-7z' }]],
  // A switch from a subscription to the API fallback: a card.
  billing: [['rect', { x: 2, y: 5, width: 20, height: 14, rx: 2 }], ['line', { x1: 2, y1: 10, x2: 22, y2: 10 }], ['line', { x1: 6, y1: 15, x2: 10, y2: 15 }]],
  follow: [['path', { d: 'M12 3v3 M12 18v3 M3 12h3 M18 12h3' }], ['circle', { cx: 12, cy: 12, r: 4 }]],
  minus: [['path', { d: 'M5 12h14' }]],
  plus: [['path', { d: 'M12 5v14 M5 12h14' }]],
  terminal: [['path', { d: 'M4 7l5 5-5 5 M12 18h8' }]],
  graph: [['path', { d: 'M4 7a2 2 0 1 0 4 0a2 2 0 1 0 -4 0 M16 17a2 2 0 1 0 4 0a2 2 0 1 0 -4 0 M16 6a2 2 0 1 0 4 0a2 2 0 1 0 -4 0 M8 7h8 M7.5 8.5l9 7' }]],
  // The left column: the map, help and settings.
  map: [['polygon', { points: '1 6 1 22 8 18 16 22 23 18 23 2 16 6 8 2 1 6' }], ['line', { x1: 8, y1: 2, x2: 8, y2: 18 }], ['line', { x1: 16, y1: 6, x2: 16, y2: 22 }]],
  help: [['circle', { cx: 12, cy: 12, r: 9.5 }], ['path', { d: 'M9.3 9.3a2.8 2.8 0 1 1 3.9 2.6c-.7.3-1.2 1-1.2 1.8v.6' }], ['line', { x1: 12, y1: 17.2, x2: 12.01, y2: 17.2 }]],
  gear: [['circle', { cx: 12, cy: 12, r: 3 }], ['path', { d: 'M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z' }]],
};

export function icon(name, size = 15) {
  const parts = ICONS[name] || ICONS.unknown;
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('width', size);
  svg.setAttribute('height', size);
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '2');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('aria-hidden', 'true');
  for (const [tag, attrs] of parts) {
    const child = document.createElementNS(SVG_NS, tag);
    for (const key of Object.keys(attrs)) child.setAttribute(key, attrs[key]);
    svg.appendChild(child);
  }
  return svg;
}

export function hasIcon(name) { return Object.prototype.hasOwnProperty.call(ICONS, name); }
