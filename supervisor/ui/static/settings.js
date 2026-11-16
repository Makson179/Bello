// Settings: a short list of display options kept in this browser's localStorage.
// Every read and write is wrapped, so the page works the same where storage is off
// (the options then last until the page is closed). Nothing is sent to the server.

import { el } from './fmt.js';

const STORAGE_KEY = 'bello.runMap.settings.v1';

export const DEFAULTS = Object.freeze({
  supervision: true,
  subagents: true,
  triage: false,
  terminal: true,
  narration: true,
  density: 'compact',
  time: 'elapsed',
});

const CHOICES = { density: ['compact', 'comfortable'], time: ['elapsed', 'clock'] };

// Only known keys with known values survive; anything else falls back to the default.
export function clean(raw) {
  const out = Object.assign({}, DEFAULTS);
  if (!raw || typeof raw !== 'object') return out;
  for (const key of ['supervision', 'subagents', 'triage', 'terminal', 'narration']) if (typeof raw[key] === 'boolean') out[key] = raw[key];
  for (const key of Object.keys(CHOICES)) if (CHOICES[key].includes(raw[key])) out[key] = raw[key];
  return out;
}

function storage() {
  try { return window.localStorage || null; } catch (err) { return null; }
}

export class Settings {
  constructor() {
    this.listeners = new Set();
    this.stored = false;
    let raw = null;
    try {
      const store = storage();
      const text = store ? store.getItem(STORAGE_KEY) : null;
      raw = text ? JSON.parse(text) : null;
      this.stored = !!store;
    } catch (err) { raw = null; }
    this.values = clean(raw);
  }

  get(key) { return this.values[key]; }

  set(key, value) {
    const next = clean(Object.assign({}, this.values, { [key]: value }));
    if (next[key] === this.values[key]) return;
    this.values = next;
    try {
      const store = storage();
      if (store) { store.setItem(STORAGE_KEY, JSON.stringify(this.values)); this.stored = true; }
    } catch (err) { this.stored = false; }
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
    // The browser keeps them per address, and `bello ui` picks a new port on each start.
    const port = location.port;
    note.textContent = settings.stored
      ? 'Kept in this browser for this address.' + (port ? ' bello ui picks a new port on each start: start it with --port ' + port + ' to find them again.' : '')
      : 'This browser does not keep them: they last until the page is closed.';
  };
  refresh();
  return refresh;
}
