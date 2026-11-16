// Settings: a short list of display options, kept in this browser. They live in a cookie
// for the map's host (127.0.0.1), which the browser shares across ports, so every map that
// `bello ui` opens finds them again; the map server ignores the cookie. Where cookies are
// off they go to localStorage (kept per address), and where that is off too they last until
// the page closes. Every read and write is wrapped, and stored values are checked against a
// fixed list. They are display settings only: nothing in them is private.

import { el } from './fmt.js';

const COOKIE = 'bello_map_settings';
const STORAGE_KEY = 'bello.runMap.settings.v1';
const YEAR = 365 * 24 * 3600;

export const DEFAULTS = Object.freeze({
  supervision: true,
  subagents: true,
  triage: false,
  terminal: true,
  narration: true,
  density: 'compact',
  time: 'elapsed',
});

const FLAGS = ['supervision', 'subagents', 'triage', 'terminal', 'narration'];
const CHOICES = { density: ['compact', 'comfortable'], time: ['elapsed', 'clock'] };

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
  }

  get stored() { return !!this.where; }

  get(key) { return this.values[key]; }

  set(key, value) {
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

const OPTIONS = [
  { key: 'narration', name: 'Model descriptions',
    hint: 'Short plain titles and summaries for the key steps, names for the subagents and a short task title, written by a cheap model beside the run. Off: Bello\'s own titles everywhere.' },
  { key: 'supervision', name: 'Supervision steps on the map',
    hint: 'Runtime, completion review and adversary checks, in the left lane.' },
  { key: 'subagents', name: 'Subagents on the map',
    hint: 'The subagents\' key steps, each subagent in its own lane right of the coder.' },
  { key: 'triage', name: 'Triage steps on the map', needs: 'supervision',
    hint: 'The quick checks that decide whether the runtime should look. Most of them change nothing.' },
  { key: 'terminal', name: 'Terminal',
    hint: 'Every action of every agent, one line each, under the map.' },
  { key: 'density', name: 'Row density', choices: [['compact', 'Compact'], ['comfortable', 'Comfortable']],
    hint: 'Compact fits more steps on the screen; comfortable gives each step more room.' },
  { key: 'time', name: 'Time', choices: [['elapsed', 'Since the start'], ['clock', 'Clock time']],
    hint: 'Times as minutes since the run started, or as the time of day when it happened.' },
];

// The Settings screen. It replaces the map; the map icon brings the map back.
// ``describer`` gives the line about this run's descriptions.
export function renderSettings(root, settings, { onBack, describer }) {
  const list = el('div', { class: 'setList' });
  const sync = () => {
    for (const option of OPTIONS) {
      const row = list.querySelector('[data-key="' + option.key + '"]');
      if (!row) continue;
      if (option.choices) {
        for (const input of row.querySelectorAll('input')) input.checked = input.value === settings.get(option.key);
      } else {
        const input = row.querySelector('input');
        input.checked = !!settings.get(option.key);
        const off = option.needs && !settings.get(option.needs);
        input.disabled = !!off;
        row.classList.toggle('off', !!off);
      }
    }
  };
  for (const option of OPTIONS) {
    const hintId = 'set-' + option.key + '-hint';
    if (option.choices) {
      const group = el('fieldset', { class: 'setRow', 'data-key': option.key, 'aria-describedby': hintId },
        el('legend', { class: 'setName', text: option.name }),
        el('span', { class: 'setHint', id: hintId, text: option.hint }));
      const seg = el('div', { class: 'setSeg' });
      for (const [value, label] of option.choices) {
        const input = el('input', { type: 'radio', name: 'set-' + option.key, value });
        input.addEventListener('change', () => { if (input.checked) settings.set(option.key, value); });
        seg.appendChild(el('label', { class: 'setChoice' }, input, el('span', { text: label })));
      }
      group.appendChild(seg);
      list.appendChild(group);
    } else {
      const input = el('input', { type: 'checkbox', class: 'switch', role: 'switch', 'aria-describedby': hintId });
      input.addEventListener('change', () => settings.set(option.key, input.checked));
      const text = el('span', { class: 'setText' }, el('span', { class: 'setName', text: option.name }),
        el('span', { class: 'setHint', id: hintId, text: option.hint }));
      // The descriptions' row also says whether this run has any, from which model.
      if (option.key === 'narration') text.appendChild(el('span', { class: 'setHint setNarr', id: 'setNarr' }));
      list.appendChild(el('label', { class: 'setRow', 'data-key': option.key }, text, input));
    }
  }
  const note = el('p', { class: 'setNote' });
  const back = el('button', { type: 'button', class: 'btn', onclick: onBack }, 'Back to the map');
  root.replaceChildren(el('div', { class: 'settings' },
    el('h1', { class: 'setTitle', text: 'Settings' }), list, note, back));
  const refresh = () => {
    sync();
    const line = list.querySelector('#setNarr');
    const text = describer ? describer() : '';
    if (line && line.textContent !== text) line.textContent = text;
    const port = location.port;
    note.textContent = settings.where === 'cookie'
      ? 'Kept in this browser in a cookie for ' + (location.hostname || 'this address') + ', so every map you open with bello ui '
        + 'finds them again, whatever its port. The map server ignores it.'
      : settings.where === 'local'
        ? 'Kept in this browser for this address only (cookies are off).' + (port ? ' bello ui picks a new port on each start: start it with --port ' + port + ' to find them again.' : '')
        : 'This browser does not keep them: they last until the page is closed.';
  };
  refresh();
  return refresh;
}
