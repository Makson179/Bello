// Settings: a short list of display options, kept in this browser. They live in a cookie
// for the map's host (127.0.0.1), which the browser shares across ports, so every map that
// `bello ui` opens finds them again; the map server ignores the cookie. Where cookies are
// off they go to localStorage (kept per address), and where that is off too they last until
// the page closes. Every read and write is wrapped, and stored values are checked against a
// fixed list. They are display settings only: nothing in them is private.
//
// The graph's captions ("story" or "hover"), the mascot switch and the New Year look are each viewer's own
// choice: they are kept in localStorage only, never in the shared cookie.

import { el } from './fmt.js';
import { LOOKS } from './festive.js';
import { hatSeason } from './mascot.js';
import { inRows } from './view.js';

const COOKIE = 'bello_map_settings';
const STORAGE_KEY = 'bello.runMap.settings.v1';
const YEAR = 365 * 24 * 3600;

export const DEFAULTS = Object.freeze({
  terminal: true,
  narration: true,
  time: 'elapsed',
});

const FLAGS = ['terminal', 'narration'];
const CHOICES = { time: ['elapsed', 'clock'] };
const CAPTIONS_KEY = 'bello.runMap.captions.v1';
export const CAPTIONS = ['story', 'hover'];

// The viewer's captions choice, from localStorage (wrapped: storage can be off or full).
function readCaptions() {
  try {
    const store = window.localStorage;
    const value = store ? store.getItem(CAPTIONS_KEY) : null;
    return CAPTIONS.includes(value) ? value : 'story';
  } catch (err) { return 'story'; }
}

function writeCaptions(value) {
  try {
    const store = window.localStorage;
    if (store) store.setItem(CAPTIONS_KEY, value);
    return !!store;
  } catch (err) { return false; }
}

// The New Year mood (mascot.js Holiday) in its season: the look this viewer picked (festive.js LOOKS), the dots unless
// they picked another, and no snow where they had turned the mood off (M, 2026-12-15). A link may ask for a look, or for
// none of it (?holiday=off), for this page only.
const HOLIDAY_KEY = 'bello.runMap.holiday.v2';
const HOLIDAY_DEFAULT = 'dots';
const isLook = (value) => Object.prototype.hasOwnProperty.call(LOOKS, value);
function readHoliday() {
  try {
    const asked = new URLSearchParams(window.location.search).get('holiday');
    if (asked === 'off' || isLook(asked)) return asked;
    const store = window.localStorage, kept = store ? store.getItem(HOLIDAY_KEY) : null;
    return kept === 'off' ? 'none' : isLook(kept) ? kept : HOLIDAY_DEFAULT;
  } catch (err) { return HOLIDAY_DEFAULT; }
}
function writeHoliday(look) {
  try { const store = window.localStorage; if (store) store.setItem(HOLIDAY_KEY, look); } catch (err) { /* kept until the page closes */ }
}

// The same mood on the tree has one look, a winter's night, and one switch of its own (a viewer who wanted no snow in the
// rows has none on the tree either, until they turn it on here).
const WINTER_KEY = 'bello.runMap.winter.v1';
function readWinter() {
  try {
    if (new URLSearchParams(window.location.search).get('holiday') === 'off') return false;
    const store = window.localStorage, kept = store ? store.getItem(WINTER_KEY) : null;
    return kept ? kept !== 'off' : readHoliday() !== 'none';
  } catch (err) { return true; }
}
function writeWinter(on) {
  try { const store = window.localStorage; if (store) store.setItem(WINTER_KEY, on ? 'on' : 'off'); } catch (err) { /* kept until the page closes */ }
}

// The mascot switch: shown unless this viewer turned it off.
const MASCOT_KEY = 'bello.runMap.mascot.v1';
function readMascot() {
  try { const store = window.localStorage; return !(store && store.getItem(MASCOT_KEY) === 'off'); } catch (err) { return true; }
}
function writeMascot(on) {
  try { const store = window.localStorage; if (store) store.setItem(MASCOT_KEY, on ? 'on' : 'off'); } catch (err) { /* kept until the page closes */ }
}

// Only known keys with known values survive; anything else falls back to the default.
export function clean(raw) {
  const out = Object.assign({}, DEFAULTS);
  if (!raw || typeof raw !== 'object') return out;
  for (const key of FLAGS) if (typeof raw[key] === 'boolean') out[key] = raw[key];
  for (const key of Object.keys(CHOICES)) if (CHOICES[key].includes(raw[key])) out[key] = raw[key];
  return out;
}

function storage() {
  try { return window.localStorage || null; } catch (err) { return null; }
}

// The settings cookie's value, or null. Other cookies are never touched.
export function readCookie() {
  try {
    for (const part of String(document.cookie || '').split(';')) {
      const text = part.trim();
      if (!text.startsWith(COOKIE + '=')) continue;
      const value = text.slice(COOKIE.length + 1);
      if (value.length > 2000) return null;
      return JSON.parse(decodeURIComponent(value));
    }
  } catch (err) { /* a damaged cookie means the defaults */ }
  return null;
}

// Only the settings, as encoded JSON (no characters a cookie cannot carry); true when the browser kept it.
function writeCookie(values) {
  try {
    const text = encodeURIComponent(JSON.stringify(clean(values)));
    document.cookie = COOKIE + '=' + text + '; Path=/; Max-Age=' + YEAR + '; SameSite=Strict';
    return JSON.stringify(clean(readCookie())) === JSON.stringify(clean(values)) && readCookie() !== null;
  } catch (err) { return false; }
}

// Whether this browser keeps cookies for this page (a short-lived probe, removed at once).
function cookiesWork() {
  try {
    document.cookie = 'bello_map_probe=1; Path=/; Max-Age=10; SameSite=Strict';
    const works = String(document.cookie || '').split(';').some((part) => part.trim() === 'bello_map_probe=1');
    document.cookie = 'bello_map_probe=; Path=/; Max-Age=0; SameSite=Strict';
    return works;
  } catch (err) { return false; }
}

function readStorage() {
  try {
    const store = storage();
    const text = store ? store.getItem(STORAGE_KEY) : null;
    return text ? JSON.parse(text) : null;
  } catch (err) { return null; }
}

export class Settings {
  constructor() {
    this.listeners = new Set();
    // Where they are kept: 'cookie', 'local' (this address only) or '' (until the page closes).
    this.where = '';
    let raw = readCookie();
    if (raw) this.where = 'cookie';
    else {
      raw = readStorage();
      this.values = clean(raw);
      // Settings kept by an older page in localStorage move to the cookie once.
      if (raw ? writeCookie(this.values) : cookiesWork()) {
        this.where = 'cookie';
        if (raw) { try { storage().removeItem(STORAGE_KEY); } catch (err) { /* kept there too; harmless */ } }
      } else this.where = storage() ? 'local' : '';
    }
    this.values = clean(raw);
    this.captions = readCaptions();
    this.mascot = readMascot();
    this.holiday = readHoliday();
    this.winter = hatSeason() && readWinter();
  }

  get stored() { return !!this.where; }

  get(key) { return key === 'captions' ? this.captions : key === 'mascot' ? this.mascot : key === 'holiday' ? this.holiday : key === 'winter' ? this.winter : this.values[key]; }

  set(key, value) {
    if (key === 'holiday') {
      if (!(value === 'off' || isLook(value)) || value === this.holiday) return;
      this.holiday = value;
      if (value !== 'off') writeHoliday(value);
      for (const fn of this.listeners) fn(key, value);
      return;
    }
    if (key === 'mascot' || key === 'winter') {
      if (!!value === this[key]) return;
      this[key] = !!value;
      (key === 'mascot' ? writeMascot : writeWinter)(this[key]);
      for (const fn of this.listeners) fn(key, value);
      return;
    }
    if (key === 'captions') {
      if (!CAPTIONS.includes(value) || value === this.captions) return;
      this.captions = value;
      this.captionsKept = writeCaptions(value);
      for (const fn of this.listeners) fn(key, value);
      return;
    }
    const next = clean(Object.assign({}, this.values, { [key]: value }));
    if (next[key] === this.values[key]) return;
    this.values = next;
    // Another map (another port) may have changed other settings since this page loaded:
    // write this one change on top of what the cookie holds now.
    const current = this.where === 'cookie' ? readCookie() : null;
    const merged = current ? clean(Object.assign({}, clean(current), { [key]: next[key] })) : this.values;
    if (writeCookie(merged)) { this.where = 'cookie'; this.values = merged; }
    else {
      try {
        const store = storage();
        if (store) { store.setItem(STORAGE_KEY, JSON.stringify(this.values)); this.where = 'local'; } else this.where = '';
      } catch (err) { this.where = ''; }
    }
    for (const fn of this.listeners) fn(key, value);
  }

  on(fn) { this.listeners.add(fn); return () => this.listeners.delete(fn); }
}

const GRAPH_OPTIONS = [
  { key: 'captions', name: 'Captions', choices: [['story', 'Story'], ['hover', 'On hover']],
    hint: 'Story: the steps that tell the story are written on the graph, with their times. On hover: no words on the graph; '
      + 'hover a step to read it, click it to open it. Kept for you in this browser.' },
  { key: 'mascot', name: 'Show the mascot',
    hint: 'A tiny Bello that roams the graph and goes to each step Bello itself takes. Kept for you in this browser.' },
  // only from November 15 to January 15 (the mascot's hat season)
  ...(hatSeason() ? [{ key: 'holiday', name: 'New Year mood', wide: true,
    choices: [['full', 'Full'], ['quiet', 'Quieter'], ['dots', 'Dots'], ['none', 'No snow']],
    hint: 'From November 15 to January 15: warm lights along the top, and the snow you pick. Full: flakes, small trees and '
      + 'snow on the panels. Quieter: fewer, smaller flakes. Dots: a few small dots. No snow: the lights only. Nothing moves '
      + 'while the page is hidden or less motion is asked for. Kept for you in this browser.' }] : []),
];
const PAGE_OPTIONS = [
  { key: 'narration', name: 'Model descriptions',
    hint: 'Plain titles and summaries for the key steps, names for the subagents and a short task title, written by a cheap model beside the run. Off: Bello\'s own titles everywhere.' },
  { key: 'terminal', name: 'Terminal', hint: 'Every action of every agent under the graph.' },
  { key: 'time', name: 'Time', choices: [['elapsed', 'Since the start'], ['clock', 'Clock time']],
    hint: 'Minutes since the run started, or the time of day.' },
];

// The same settings in the words of the tree. (Its New Year mood has one look: a switch.)
const WINTER = { key: 'winter', name: 'New Year mood', hint: 'From November 15 to January 15: snow on the tree, a night sky with northern lights, and a red hat.' };
const TREE_WORDS = {
  captions: { hint: 'Story: the steps that tell the story have words beside them. On hover: no words; hover a step to read it.' },
  mascot: { hint: 'A small Bello that runs and jumps along the tree to the step that matters now.' },
  narration: { hint: 'Plain titles and summaries for the key steps, names for the subagents and a short task title, written by a cheap model beside the run. Off: Bello\'s own titles everywhere.' },
  terminal: { hint: 'Every action of every agent, under the tree.' },
};
const worded = (options) => (inRows ? options : options.map((o) => (o.key === 'holiday' ? WINTER : { ...o, ...TREE_WORDS[o.key] })));

// The settings dialog behind the gear. ``describer`` gives the line about this run's descriptions.
export function renderSettings(root, settings, { onClose, describer }) {
  const sections = [];
  const rows = [];
  const switchRow = (option) => {
    const hintId = 'set-' + option.key + '-hint';
    const input = el('input', { type: 'checkbox', class: 'switch', role: 'switch', 'aria-describedby': hintId });
    input.addEventListener('change', () => settings.set(option.key, input.checked));
    const text = el('span', { class: 'setText' }, el('span', { class: 'setName', text: option.name }),
      el('span', { class: 'setHint', id: hintId, text: option.hint }));
    if (option.key === 'narration') text.appendChild(el('span', { class: 'setHint setNarr', id: 'setNarr' }));
    const row = el('label', { class: 'setRow', 'data-key': option.key }, text, input);
    rows.push([option, row]);
    return row;
  };
  const choiceRow = (option) => {
    const hintId = 'set-' + option.key + '-hint';
    const group = el('fieldset', { class: 'setRow choice' + (option.wide ? ' wide' : ''), 'data-key': option.key, 'aria-describedby': hintId },
      el('legend', { class: 'setName', text: option.name }), el('span', { class: 'setHint', id: hintId, text: option.hint }));
    const seg = el('div', { class: 'setSeg' });
    for (const [value, label] of option.choices) {
      const input = el('input', { type: 'radio', name: 'set-' + option.key, value });
      input.addEventListener('change', () => { if (input.checked) settings.set(option.key, value); });
      seg.appendChild(el('label', { class: 'setChoice' }, input, el('span', { text: label })));
    }
    group.appendChild(seg);
    rows.push([option, group]);
    return group;
  };
  sections.push(el('h2', { class: 'setTitle', text: inRows ? 'Show on the graph' : 'On the tree', tabindex: '-1' }));
  for (const option of worded(GRAPH_OPTIONS)) sections.push(option.choices ? choiceRow(option) : switchRow(option));
  sections.push(el('h3', { class: 'setSub', text: 'Page' }));
  for (const option of worded(PAGE_OPTIONS)) sections.push(option.choices ? choiceRow(option) : switchRow(option));
  const note = el('p', { class: 'setNote' });
  const head = el('div', { class: 'setHead' }, el('span', { class: 'setHeadTitle', text: 'Settings' }),
    el('button', { type: 'button', class: 'closeBtn small', 'aria-label': 'Close settings', onclick: onClose }, '×'));
  root.replaceChildren(el('div', { class: 'settings' }, head, ...sections, note));
  const refresh = () => {
    for (const [option, row] of rows) {
      if (option.choices) {
        for (const input of row.querySelectorAll('input')) input.checked = input.value === settings.get(option.key);
      } else {
        row.querySelector('input').checked = !!settings.get(option.key);
      }
    }
    const line = root.querySelector('#setNarr');
    const text = describer ? describer() : '';
    // (a model's name stays in one piece)
    if (line && line.textContent !== text) line.replaceChildren(...text.split(/(\S+-\S+)/).map((part, i) => (i % 2 ? el('span', { class: 'setModel', text: part }) : part)));
    const port = location.port;
    note.textContent = settings.where === 'cookie' && !inRows ? 'Kept in this browser, for every map you open.' : settings.where === 'cookie'
      ? 'Kept in this browser in a cookie for ' + (location.hostname || 'this address') + ', so every map you open with bello ui '
        + 'finds them again, whatever its port. The map server ignores it.'
      : settings.where === 'local'
        ? 'Kept in this browser for this address only (cookies are off).' + (port ? ' bello ui picks a new port on each start: start it with --port ' + port + ' to find them again.' : '')
        : 'This browser does not keep them: they last until the page is closed.';
  };
  refresh();
  return refresh;
}
