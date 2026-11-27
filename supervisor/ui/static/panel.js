// Details panel, opened on demand: a selected step (from the map or the terminal), an
// agent card, or the tokens-saved breakdown. Messages, tasks and verdicts are rendered as
// Markdown by markdown.js, which builds DOM nodes; long texts start folded behind
// "Show more", and the raw text stays one click away. Nothing here uses innerHTML.
// A described key step opens with the describer's summary and who wrote it; Bello's own
// title and the recorded text follow. A description or a subagent's name that arrives while
// the panel is open changes only text in place (the title, names); the summary shows the
// next time the step is opened, so nothing in an open panel moves.

import { COLORS, PILL, clamp, doingText, dur, el, isBusy, kTok, num, savingsRecorded, timeText } from './fmt.js';
import { icon } from './icons.js';
import { hasMarkup, renderMarkdown } from './markdown.js';
import { still } from './motion.js';
import { agentColor, agentName, displayName, roleColor, subagentOf } from './palette.js';
import { CHECK_KINDS, kTokShort, secs } from './story.js';
import { stepView } from './steppanel.js';
import { mascotPanel } from './mascot.js';

export class Panel {
  constructor(model, root, handlers) {
    this.model = model;
    this.root = root;
    this.handlers = handlers;
    this.mode = '';
    this.target = '';
    this.cache = new Map();
    this.renderedKey = '';
    this.mounted = '';   // the subject of the view in the panel
    for (const name of ['animationend', 'animationcancel']) {
      root.addEventListener(name, (event) => { if (event.target.parentNode === root) event.target.classList.remove('in'); });
    }
  }

  // The panel was closed: whatever it shows next is new to it, and details asked for before it closed are not put
  // into it when they come.
  close() {
    this.mode = '';
    this.mounted = '';
    this.renderedKey = '';
  }

  show(mode, target) {
    this.mode = mode;
    this.target = target || '';
    this.renderedKey = '';
    this.render(true);
    this.root.scrollTop = 0;
  }

  // Called after model changes; refreshes only what depends on live data.
  render(force) {
    if (this.mode === 'node') return this.renderNode(force);
    if (this.mode === 'agent') return this.renderAgent(force);
    if (this.mode === 'savings') return this.renderSavings(force);
    if (this.mode === 'mark') return this.renderMark(force);
    return undefined;
  }

  // The graph's story for this panel: the step that stands for a row, or a mark by its id.
  storyStep(id) {
    const story = this.handlers.story ? this.handlers.story() : null;
    if (!story) return null;
    return story.stepById.get(id) || story.stepForRow(id);
  }

  // A check that is still running: it says only that it checks, whatever its record holds.
  runningCheck(node, d) {
    const run = this.model.run;
    const t1 = d && d.t1 != null ? d.t1 : node.t1;
    return CHECK_KINDS.has(node.k) && t1 == null && !run.ended && !(run.alive === false) && !(run.replay && run.replay.finished);
  }

  // The lists the graph folds into one step: a batch's commands, a compaction series, results that came together.
  storyLists(node) {
    const step = this.storyStep(node.id);
    const out = [];
    if (!step) return out;
    const time = (sec) => (this.handlers.timeLabel ? this.handlers.timeLabel(sec) : '');
    const list = (label, items, kind) => el('div', { class: 'block', 'data-list': kind || null }, el('h3', { class: 'h3', text: label }),
      el('ul', { class: 'plist' }, ...items));
    if (step.kind === 'batch' && step.row === node.id) {
      // the batch's commands, each with its result, how long it ran and any wait for a free slot (this list
      // stands in for the record's own "Side by side" list, which says less)
      const story = this.handlers.story();
      const over = !!story && (story.ended || story.stopped);
      const result = (x) => x.result || (x.t1 == null ? (over ? 'no result' : 'running') : x.ok ? 'ok' : 'failed');
      out.push(list('Ran at the same time (' + step.members.length + ')', step.members.map((x) => el('li', { class: 'plistItem' },
        el('span', { class: 'plistTime', text: time(x.t) }),
        el('button', { type: 'button', class: 'plistText linkish', onclick: () => this.handlers.onJump(x.row) }, el('span', { text: x.title })),
        x.t1 != null && x.t1 - x.t >= 0.05 ? el('span', { class: 'plistNote', text: 'ran ' + secs(x.t1 - x.t) }) : '',
        x.waited ? el('span', { class: 'plistNote warn', text: 'waited ' + secs(x.waited) }) : '',
        el('span', { class: 'plistNote ' + (x.t1 == null ? 'warn' : x.ok ? 'ok' : 'bad'), text: result(x) }))), 'batch'));
    }
    if (step.kind === 'compress') {
      out.push(list(step.members.length > 1 ? 'Each compression: tokens before → after' : 'Tokens before → after', step.members.map((x) => el('li', { class: 'plistItem' },
        el('span', { class: 'plistTime', text: time(x.t) }),
        el('button', { type: 'button', class: 'plistText linkish', onclick: () => this.handlers.onJump(x.row) },
          el('span', { text: x.skipped ? 'Skipped: it would not have made the context smaller' : x.after == null ? 'Compressing…' : kTokShort(x.before) + ' → ' + kTokShort(x.after) })),
        x.t1 != null && x.t1 - x.t >= 1 ? el('span', { class: 'plistNote', text: secs(x.t1 - x.t) }) : ''))));
    }
    if (step.group && step.group.length > 1 && step.row === node.id) {
      const story = this.handlers.story();
      out.push(list('Results that came together', step.group.map((id) => story.stepById.get(id)).filter(Boolean).map((x) => el('li', { class: 'plistItem' },
        el('span', { class: 'plistTime', text: time(x.t) }),
        el('button', { type: 'button', class: 'plistText linkish', onclick: () => this.handlers.onJump(x.row) }, el('span', { text: x.title })),
        x.result ? el('span', { class: 'plistNote ok', text: x.result }) : ''))));
    }
    return out;
  }

  // ---- An activity mark: an agent's actions between two of its steps --------------------------
  renderMark(force) {
    const step = this.storyStep(this.target);
    const key = 'mark|' + this.target + '|' + (step ? step.count : '') + '|' + this.model.timeMode;
    if (!force && key === this.renderedKey) return;
    this.renderedKey = key;
    if (!step || step.kind !== 'activity') {
      this.mount(el('div', { class: 'stack' }, el('div', { class: 'panelHead' }, el('span'), this.closeButton()),
        el('p', { class: 'hint', text: 'These actions are not part of the current graph.' })));
      return;
    }
    const model = this.model;
    const agent = model.agents.get(step.agent);
    const time = (sec) => (this.handlers.timeLabel ? this.handlers.timeLabel(sec) : '');
    const stack = el('div', { class: 'stack node' });
    const kind = [subagentOf(model, agent), 'Activity'].filter(Boolean).join(' · ');
    stack.appendChild(el('div', { class: 'panelHead' }, el('span', { class: 'headLine' },
      this.head(agent ? displayName(model, agent) : step.agentName, agent ? roleColor(agent.role) : COLORS.system, agent ? () => this.handlers.onAgent(agent.id) : null),
      el('span', { class: 'kindLabel', text: kind })), this.closeButton()));
    stack.appendChild(el('h2', { class: 'ptitle', text: step.title }));
    stack.appendChild(el('div', { class: 'pmeta' }, el('span', { text: time(step.t) + (step.t1 != null && step.t1 - step.t >= 1 ? ' → ' + time(step.t1) : '') }),
      step.t1 != null && step.t1 - step.t >= 1 ? el('span', { text: dur(step.t1 - step.t) }) : ''));
    stack.appendChild(el('p', { class: 'pexplain', text: step.explain }));
    stack.appendChild(el('div', { class: 'block' }, el('h3', { class: 'h3', text: 'What it did here' }),
      el('ul', { class: 'plist' }, ...step.list.map((x) => el('li', { class: 'plistItem' },
        el('span', { class: 'plistTime', text: time(x.t) }),
        el('button', { type: 'button', class: 'plistText linkish', onclick: () => this.handlers.onJump(x.row), title: x.bello && x.bello !== x.title ? x.bello : null },
          el('span', { text: x.title })),
        x.fail ? el('span', { class: 'plistNote bad', text: 'failed' }) : '')))));
    this.mount(stack);
  }

  head(label, color, onLabel) {
    const dot = el('span', { class: 'chipDot', style: { background: color } });
    const text = el('span', { class: 'agentText', text: label });
    const name = onLabel
      ? el('button', { type: 'button', class: 'agentLabel linkish', style: { color }, onclick: onLabel, title: 'Open the agent card' }, dot, text)
      : el('span', { class: 'agentLabel', style: { color } }, dot, text);
    return name;
  }

  closeButton() {
    return el('button', { type: 'button', class: 'closeBtn btBtn', 'aria-label': 'Close the details (Esc)', title: 'Close (Esc)',
      onclick: () => this.handlers.onClose() }, icon('close', 16));
  }

  // A view of another subject comes in with a short fade, unless the panel itself is just fading in with it.
  // The same subject drawn again (its details came or changed) takes the old view's place as it is, so nothing
  // in an open panel flashes.
  // After the view is in the page: fold long blocks behind "Show more".
  mount(view) {
    const subject = this.mode + '|' + this.target;
    const opening = !!this.root.getAnimations && this.root.getAnimations().length > 0;
    view.classList.toggle('in', subject !== this.mounted && !opening && !still());
    this.mounted = subject;
    this.root.replaceChildren(view);
    mascotPanel(this.root, this.mode, this.target);  // the mascot's line at the top when it sits on this step
    for (const box of this.root.querySelectorAll('.fold.short')) box.classList.remove('short');
    requestAnimationFrame(() => {
      for (const box of this.root.querySelectorAll('.fold')) {
        const body = box.querySelector('.foldBody');
        const more = box.querySelector('.moreBtn');
        if (!body || !more) continue;
        const long = body.scrollHeight > body.clientHeight + 8;
        more.hidden = !long;
        if (!long) box.classList.add('short');
      }
    });
  }

  // A block of text that can be long: Markdown (or plain/monospace), folded when long,
  // with a "Raw text" toggle when the Markdown view differs from the raw text.
  textBlock(label, text, { mono = false, note = '', title = '' } = {}) {
    let source = String(text == null ? '' : text);
    // A message that opens with the step's own title as a heading: the heading is already above.
    if (title && !mono) {
      const first = /^\s*#{1,6}\s+(.+?)\s*#*\s*\n/.exec(source);
      if (first && first[1].replace(/[*_`]/g, '').trim().toLowerCase() === title.trim().toLowerCase()) source = source.slice(first[0].length);
    }
    const rich = !mono && hasMarkup(source);
    const body = el('div', { class: 'foldBody' + (mono ? ' mono' : '') });
    const fill = (raw) => {
      if (mono || raw) body.replaceChildren(el('pre', { class: 'rawText' + (mono ? ' out' : ''), text: source }));
      else body.replaceChildren(rich ? renderMarkdown(source) : plainParagraphs(source));
    };
    fill(false);
    const box = el('div', { class: 'fold' }, body);
    const tools = el('div', { class: 'foldTools' });
    const more = el('button', { type: 'button', class: 'moreBtn', 'aria-expanded': 'false' }, 'Show more');
    more.addEventListener('click', () => {
      const open = box.classList.toggle('open');
      more.textContent = open ? 'Show less' : 'Show more';
      more.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
    tools.appendChild(more);
    if (rich) {
      const raw = el('button', { type: 'button', class: 'moreBtn', 'aria-pressed': 'false' }, 'Raw text');
      raw.addEventListener('click', () => {
        const on = raw.getAttribute('aria-pressed') !== 'true';
        raw.setAttribute('aria-pressed', on ? 'true' : 'false');
        raw.textContent = on ? 'Formatted' : 'Raw text';
        fill(on);
        box.classList.remove('short');
        requestAnimationFrame(() => {
          const long = body.scrollHeight > body.clientHeight + 8 || box.classList.contains('open');
          more.hidden = !long;
          if (!long) box.classList.add('short');
        });
      });
      tools.appendChild(raw);
    }
    box.appendChild(tools);
    const wrap = el('div', { class: 'block' });
    if (label) wrap.appendChild(el('h3', { class: 'h3', text: label }));
    wrap.appendChild(box);
    if (note) wrap.appendChild(el('p', { class: 'hint small', text: note }));
    return wrap;
  }

  // ---- Node -------------------------------------------------------------------
  async renderNode(force) {
    const node = this.model.node(this.target);
    if (!node) {
      this.renderedKey = '';
      this.mount(el('div', { class: 'stack' }, el('div', { class: 'panelHead' }, el('span'), this.closeButton()),
        el('p', { class: 'hint', text: 'This step is not part of the current map.' })));
      return;
    }
    const run = this.model.run;
    // The task's details hold the run's facts, which change without the row changing.
    const facts = node.k === 'task' ? [run.status, run.generation, run.restarts, run.rateLimit, run.version, run.activity, run.warnings, run.unreadable].join(',') : '';
    const key = 'node|' + this.model.epoch + '|' + node.id + '|' + (node._v || 0) + '|' + this.model.timeMode + '|' + facts;
    if (!force && key === this.renderedKey) { this.patchLive(node); return; }
    this.renderedKey = key;
    // The task's panel also shows PROGRESS.md and DECISIONS.md, which grow: opening it again reads them again.
    const cacheKey = 'node|' + this.model.epoch + '|' + node.id + '|' + (node._v || 0) + '|' + facts + (node.k === 'task' ? '|' + (run.lastTs || '') : '');
    let detail = this.cache.get(cacheKey);
    if (!detail) {
      try {
        detail = await this.handlers.fetchNode(node.id);
      } catch (err) {
        detail = { error: String(err && err.message || err) };
      }
      this.cache.set(cacheKey, detail);
      if (this.cache.size > 300) this.cache.delete(this.cache.keys().next().value);
      if (this.renderedKey !== key) return;
    }
    this.mount(this.nodeView(node, detail));
  }

  // The describer's part of a node view: its summary and a muted line with who wrote it
  // and Bello's own title. Empty when the step has no description or the setting hides it.
  narrParts(node, d) {
    const model = this.model;
    const narr = model.narrOf(node);
    const box = el('div', { class: 'narr' });
    if (!narr) return box;
    if (narr.s) box.appendChild(el('p', { class: 'nsum', text: narr.s }));
    const by = model.describedBy(narr);
    // Bello's own title as it is, start-order names included: the template stays one look away.
    const bello = (d && d.title) || node.t || '';
    const note = [by ? 'Described by ' + by : 'Described by a model', narr.t && bello && narr.t !== bello ? 'Bello\'s title: ' + bello : '']
      .filter(Boolean).join(' · ');
    box.appendChild(el('p', { class: 'nnote', text: note }));
    return box;
  }

  nodeTitle(node, d) {
    if (node.k === 'task') return 'Task';
    const narr = this.model.narrOf(node);
    return narr && narr.t ? narr.t : this.model.named((d && d.title) || node.t || '');
  }

  // The title's tooltip: who wrote the title shown, and Bello's own when it is the describer's.
  titleTip(node, d) {
    const narr = node.k === 'task' ? null : this.model.narrOf(node);
    if (narr && narr.t) return 'Title by ' + (this.model.describedBy(narr) || 'a model') + '. Bello\'s title: ' + ((d && d.title) || node.t || '');
    return d && d.titleSource ? 'Title: ' + d.titleSource : '';
  }

  // Names and descriptions that arrive while this step is open change text in place: the title,
  // the agent's name, linked steps and spawned subagents. A summary that was not there when the
  // step opened is not inserted (it would push the panel down); it shows when the step opens again.
  patchLive(node) {
    if (this.shownId !== node.id) return;  // the view on screen is still the previous step's
    const model = this.model;
    const stamp = model.showNarr + '|' + model.narr.v;
    if (stamp === this.narrStamp) return;
    this.narrStamp = stamp;
    const set = (element, text) => { if (element && element.textContent !== text) element.textContent = text; };
    const h2 = this.root.querySelector('.ptitle');
    if (h2 && !this.runningCheck(node, this.shownDetail)) {
      set(h2, this.nodeTitle(node, this.shownDetail));
      const tip = this.titleTip(node, this.shownDetail);
      if (tip) h2.title = tip; else h2.removeAttribute('title');
    }
    const owner = model.agents.get(node.a);
    if (owner) set(this.root.querySelector('.panelHead .agentText'), model.agentLabel(owner));
    for (const link of this.root.querySelectorAll('.linkTitle[data-node]')) {
      const other = model.node(link.dataset.node);
      if (other) set(link, model.title(other));
    }
    for (const name of this.root.querySelectorAll('.cardLabel[data-agent]')) {
      const agent = model.agents.get(name.dataset.agent);
      if (agent) set(name, model.agentLabel(agent));
    }
    const said = this.root.querySelector('[data-role="named"] .foldBody');
    if (said && this.shownDetail && this.shownDetail.text) set(said, model.named(this.shownDetail.text));
    const summary = this.root.querySelector('.narr .nsum');
    const narr = model.narrOf(node);
    if (summary && narr && narr.s) set(summary, narr.s);
  }

  nodeView(node, d) {
    // A step: the Summary / Details panel (steppanel.js). The task and a check still running keep the view below.
    if (node.k !== 'task' && !this.runningCheck(node, d)) {
      this.shownId = node.id;
      this.shownDetail = d;
      this.narrStamp = this.model.showNarr + '|' + this.model.narr.v;
      return stepView(this, node, d);
    }
    const model = this.model;
    const color = agentColor(model, node.a);
    const stack = el('div', { class: 'stack node' });
    const agent = model.agents.get(node.a);
    const label = this.head(agent ? model.agentLabel(agent) : (d.agentName || agentName(model, node.a)), color,
      agent ? () => this.handlers.onAgent(agent.id) : null);
    const kind = [subagentOf(model, agent), d.kindLabel || ''].filter(Boolean).join(' · ');
    stack.appendChild(el('div', { class: 'panelHead' }, el('span', { class: 'headLine' }, label, el('span', { class: 'kindLabel', text: kind })),
      this.closeButton()));
    const checking = this.runningCheck(node, d);
    const step = this.storyStep(node.id);
    const title = checking ? (agent ? displayName(model, agent) : 'The check') + ': checking…' : this.nodeTitle(node, d);
    this.shownId = node.id;
    this.shownDetail = d;
    this.narrStamp = model.showNarr + '|' + model.narr.v;
    // Where the title came from (a template, the agent's words, the command line, the describer) is a tooltip.
    stack.appendChild(el('h2', { class: 'ptitle', text: title, title: checking ? null : this.titleTip(node, d) || null }));
    if (!checking) stack.appendChild(this.narrParts(node, d));
    if (step && step.explain && step.row === node.id) stack.appendChild(el('p', { class: 'pexplain', text: step.explain }));
    if (node.sub && node.k !== 'spawned') stack.appendChild(el('p', { class: 'psub', text: node.sub }));
    const meta = el('div', { class: 'pmeta' });
    const t0 = d.t0 != null ? d.t0 : node.t0;
    const t1 = d.t1 != null ? d.t1 : node.t1;
    const running = t1 == null && (d.status === 'running' || node.st === 'run');
    const lasted = t1 != null && t0 != null && t1 - t0 >= 1;
    if (t0 != null) meta.appendChild(el('span', { text: timeText(model, t0) + (running ? ' → now' : (lasted ? ' → ' + timeText(model, t1) : '')) }));
    if (t0 != null) {
      const nowT = model.run.clock || (Date.now() / 1000);
      if (running) meta.appendChild(el('span', { text: dur(nowT - t0) + ' so far' }));
      else if (lasted) meta.appendChild(el('span', { text: dur(t1 - t0) }));
    }
    // "done" says nothing about a moment (a start, a message, a result arriving); progress and trouble do.
    const statusText = checking ? 'running' : d.statusText || (running ? 'in progress' : 'done');
    if (running || lasted || (statusText !== 'done' && statusText !== 'noted')) {
      const statusColor = d.statusColor ? (PILL[d.statusColor] || d.statusColor) : (running ? '#FFD08A' : '#7BE3AA');
      meta.appendChild(el('span', { style: { color: statusColor }, text: statusText }));
    }
    stack.appendChild(meta);
    if (d.error) stack.appendChild(el('p', { class: 'partialNote', text: 'Could not load the details: ' + d.error }));
    if (d.text) {
      // Bello's own sentence about a subagent ("The result of Subagent 2 arrived.") takes its new name;
      // an agent's words are never changed.
      const block = this.textBlock('', node.ra ? model.named(d.text) : d.text);
      if (node.ra) block.dataset.role = 'named';
      stack.appendChild(block);
    }
    const lists = checking ? [] : this.storyLists(node);
    for (const view of lists) stack.appendChild(view);
    const batchListed = lists.some((view) => view.dataset.list === 'batch');
    for (const block of d.blocks || []) {
      // A running check's record may already hold its outcome: only its steps so far are shown.
      if (checking && !['members', 'partial', 'kv', 'packet', 'output'].includes(block.type)) continue;
      if (batchListed && block.type === 'members') continue;
      const view = this.block(block, title);
      if (view) stack.appendChild(view);
    }
    return stack;
  }

  block(b, title = '') {
    const h = (text) => el('h3', { class: 'h3', text });
    if (b.type === 'quote') {
      const note = b.note || (b.more ? 'The first ' + num((b.text || '').length) + ' of ' + num(b.more) + ' characters: Bello keeps a preview.' : '');
      return this.textBlock(b.label, b.text, { note, title });
    }
    if (b.type === 'partial') return el('p', { class: 'partialNote', text: b.text });
    if (b.type === 'files') {
      const files = el('div', { class: 'files' });
      for (const name of b.items || []) files.appendChild(el('span', { class: 'file', text: name }));
      if (b.more) files.appendChild(el('span', { class: 'file', text: '+' + b.more + ' more' }));
      return el('div', { class: 'block' }, h(b.label || 'Files'), files);
    }
    if (b.type === 'spawns') {
      const wrap = el('div', { class: 'block' }, h(b.label || 'Spawned subagents'));
      for (const s of b.items || []) {
        const agent = this.model.agents.get(s.agent);
        const card = el('button', { type: 'button', class: 'cardBtn btBtn', onclick: () => this.handlers.onAgent(s.agent) },
          el('span', { class: 'cardName' }, el('span', { class: 'chipDot', style: { background: COLORS.subagent } }),
            el('span', { class: 'cardLabel', 'data-agent': s.agent, text: (agent ? this.model.agentLabel(agent) : s.name) || '' }),
            agent && this.model.agentNamed(agent) ? el('span', { class: 'ptag', text: agent.name }) : null,
            el('span', { class: 'cardModel', text: s.model || '' })),
          el('span', { class: 'cardText', text: (agent && agent.subtitle) || s.task || 'Task not recorded by this Bello version.' }));
        wrap.appendChild(card);
      }
      return wrap;
    }
    if (b.type === 'command') {
      const job = el('div', { class: 'job' }, el('code', { class: 'jobCmd', text: '$ ' + (b.cmd || '') }));
      if (b.result) job.appendChild(el('span', { class: 'jobResult', style: { color: PILL[b.resultColor] || '#C9CED6' }, text: b.result }));
      if (b.cwd) job.appendChild(el('span', { class: 'jobNote mono', text: 'in ' + b.cwd }));
      if (b.note) job.appendChild(el('span', { class: 'jobNote', text: b.note }));
      return el('div', { class: 'block' }, h(b.label || 'Command'), job);
    }
    if (b.type === 'output') return this.textBlock(b.label || 'Output, last lines', b.text, { mono: true, note: b.note || '' });
    if (b.type === 'bars') {
      const top = b.a || 0, bottom = b.b || 0;
      const pct = top > 0 ? clamp(bottom / top * 100, 0, 100) : 0;
      const color = PILL[b.color] || '#73D9CB';
      const fill = el('div', { class: 'barFill', style: { width: pct.toFixed(1) + '%', background: color } });
      return el('div', { class: 'block wide' }, h(b.label),
        el('div', { class: 'block', style: { gap: '6px' } },
          el('div', { class: 'barRow' }, el('span', { text: b.aLabel }), el('span', { class: 'barNum', text: num(top) + ' ' + (b.unit || 'tok') })),
          el('div', { class: 'bar full' }),
          el('div', { class: 'barRow' }, el('span', { text: b.bLabel }), el('span', { class: 'barNum', style: { color }, text: num(bottom) + ' ' + (b.unit || 'tok') })),
          el('div', { class: 'bar' }, fill),
          b.note ? el('span', { class: 'barNote', style: { color }, text: b.note }) : null));
    }
    if (b.type === 'decision') {
      const wrap = el('div', { class: 'block' });
      if (b.decision || b.reason) {
        const job = el('div', { class: 'job' });
        if (b.decision) job.appendChild(el('span', { class: 'jobResult', style: { color: PILL[b.color] || '#C9CED6' }, text: b.decision }));
        wrap.append(h(b.label || 'Decision'), job);
        if (b.reason) wrap.appendChild(this.textBlock('', b.reason));
      }
      if (b.message) wrap.appendChild(this.textBlock(b.messageLabel || 'Message to the coder', b.message));
      return wrap;
    }
    if (b.type === 'checklist') {
      const list = el('ul', { class: 'checklist' });
      for (const item of b.items || []) list.appendChild(el('li', null, el('span', { class: 'st', style: { color: PILL[item.color] || '#9AA3B2' }, text: item.status || '•' }), el('span', { text: item.text })));
      return el('div', { class: 'block' }, h(b.label), list);
    }
    if (b.type === 'kv') {
      const grid = el('div', { class: 'grid2' });
      for (const [k, v, mono] of b.items || []) grid.append(el('span', { class: 'gk', text: k }), el('span', { class: 'gv' + (mono ? ' mono' : ''), text: v == null ? '–' : String(v) }));
      return el('div', { class: 'block wide' }, b.label ? h(b.label) : null, grid);
    }
    if (b.type === 'agent') {
      const color = COLORS[b.role] || COLORS.system;
      const grid = el('div', { class: 'grid2' },
        el('span', { class: 'gk', text: 'Model' }), el('span', { class: 'gv mono', text: b.model || 'not recorded' }),
        el('span', { class: 'gk', text: 'Effort' }), el('span', { class: 'gv', text: b.effort || 'not recorded' }),
        el('span', { class: 'gk', text: 'Context' }), el('span', { class: 'gv mono', text: b.ctx != null ? num(b.ctx) + ' tok' : 'not recorded' }));
      const wrap = el('div', { class: 'block wide' }, h('Agent at this step'), grid);
      if (b.ctx != null) wrap.appendChild(this.gauge(b.ctx, b.ctxLimit, color));
      if (b.ctx != null && b.ctxLimit) wrap.appendChild(el('span', { class: 'hint small', text: 'The mark is the ' + kTok(b.ctxLimit) + ' threshold where NNFC compresses the context.' }));
      return wrap;
    }
    if (b.type === 'links') {
      const wrap = el('div', { class: 'block' }, h('Connected'));
      for (const l of b.items || []) {
        const color = agentColor(this.model, l.agent);
        const other = this.model.node(l.node);
        wrap.appendChild(el('button', { type: 'button', class: 'linkBtn btBtn', onclick: () => this.handlers.onJump(l.node) },
          el('span', { class: 'linkDir', text: l.dir }), el('span', { class: 'chipDot', style: { background: color } }),
          el('span', { class: 'linkTitle', 'data-node': l.node, text: other ? this.model.title(other) : l.title })));
      }
      return wrap;
    }
    if (b.type === 'members') {
      const wrap = el('div', { class: 'block' }, h(b.label || 'Steps'));
      const list = el('ul', { class: 'checklist' });
      for (const m of b.items || []) {
        const when = m.ts != null ? timeText(this.model, m.ts) : (m.clock || '');
        list.appendChild(el('li', null, el('span', { class: 'st', style: { color: '#8C95A2' }, text: when }), el('span', { text: m.title })));
      }
      wrap.appendChild(list);
      return wrap;
    }
    if (b.type === 'text') return this.textBlock(b.label || '', b.text);
    if (b.type === 'packet') {
      const wrap = el('div', { class: 'block' }, h(b.label || 'Review packet'));
      const out = el('pre', { class: 'rawText out', style: { display: 'none' } });
      const button = el('button', { type: 'button', class: 'btn', style: { alignSelf: 'flex-start' } }, 'Show the review packet');
      button.addEventListener('click', async () => {
        if (out.style.display !== 'none') { out.style.display = 'none'; button.textContent = 'Show the review packet'; return; }
        button.textContent = 'Loading…';
        try {
          const record = await this.handlers.fetchWake(b.offset);
          out.textContent = JSON.stringify(record.packet, null, 1);
          out.style.display = 'block';
          button.textContent = 'Hide the review packet';
        } catch (err) { button.textContent = 'Not available'; }
      });
      wrap.append(button, out);
      return wrap;
    }
    return null;
  }

  gauge(value, limit, color) {
    const scale = limit ? limit * 1.25 : Math.max(value, 1) * 1.25;
    const bar = el('div', { class: 'bar' }, el('div', { class: 'barFill', style: { width: clamp(value / scale * 100, 0, 100).toFixed(1) + '%', background: color } }));
    if (limit) bar.appendChild(el('span', { class: 'barMark', style: { left: (limit / scale * 100).toFixed(1) + '%' } }));
    return bar;
  }

  // ---- Agent card ---------------------------------------------------------------
  async renderAgent(force) {
    const agent = this.model.agents.get(this.target);
    if (!agent) {
      this.mount(el('div', { class: 'stack' }, el('div', { class: 'panelHead' }, el('span'), this.closeButton()),
        el('p', { class: 'hint', text: 'This agent is not part of the current map.' })));
      return;
    }
    const run = this.model.run;
    const where = this.model.markers()[agent.id];
    const key = 'agent|' + this.model.epoch + '|' + agent.id + '|' + agent.subtitle + '|' + agent.taskVersion + '|' + (agent.ctx != null)
      + '|' + (run.alive === false) + '|' + !!run.ended + '|' + !!(run.replay && run.replay.finished) + '|' + !!(where && where.node && !where.stopped);
    if (!force && key === this.renderedKey) { this.patchAgent(agent); return; }
    this.renderedKey = key;
    let detail = this.cache.get('a|' + agent.id + '|' + agent.taskVersion);
    if (!detail) {
      try { detail = await this.handlers.fetchAgent(agent.id); } catch (err) { detail = {}; }
      this.cache.set('a|' + agent.id + '|' + agent.taskVersion, detail);
      if (this.renderedKey !== key) return;
    }
    const color = roleColor(agent.role);
    const busy = isBusy(run, agent);
    const stack = el('div', { class: 'stack node' });
    stack.appendChild(el('div', { class: 'panelHead' }, this.head(agent.role === 'subagent' ? 'Agent · ' + subagentOf(this.model, agent) : 'Agent', color), this.closeButton()));
    // A subagent named by the describer keeps its start-order name as a tag ("Subagent 2") next to the new name.
    const h2 = el('h2', { class: 'ptitle' }, el('span', { class: 'pname', 'data-live': 'name', text: this.model.agentLabel(agent) }),
      el('span', { class: 'ptag', 'data-live': 'tag', text: this.agentTag(agent) }));
    this.labelHeading(h2, agent);
    stack.appendChild(h2);
    if (agent.subtitle) stack.appendChild(el('p', { class: 'psub', text: agent.subtitle }));
    stack.appendChild(el('p', { class: 'nnote', 'data-live': 'named', text: this.namedNote(agent) }));
    stack.appendChild(el('p', { class: 'ptext', text: detail.roleText || agent.roleText || '' }));
    stack.appendChild(el('div', { class: 'nowCard' }, el('span', { class: 'nowCardLabel', text: 'Now' }),
      el('span', { class: 'nowCardText' + (busy ? ' busy' : ''), 'data-live': 'doing', text: doingText(run, agent) })));
    stack.appendChild(el('div', { class: 'grid2' },
      el('span', { class: 'gk', text: 'Model' }), el('span', { class: 'gv mono', 'data-live': 'model', text: agent.model || 'not recorded' }),
      el('span', { class: 'gk', text: 'Engine' }), el('span', { class: 'gv', 'data-live': 'engine', text: agent.engine || 'not recorded' }),
      el('span', { class: 'gk', text: 'Effort' }), el('span', { class: 'gv', 'data-live': 'effort', text: agent.effort || 'not recorded' }),
      el('span', { class: 'gk', text: 'Context now' }), el('span', { class: 'gv mono', 'data-live': 'ctx', text: agent.ctx != null ? num(agent.ctx) + ' tok' : 'not recorded' }),
      el('span', { class: 'gk', text: 'Steps so far' }), el('span', { class: 'gv', 'data-live': 'nodes', text: String(agent.nodes || 0) })));
    if (agent.ctx != null) stack.appendChild(this.gauge(agent.ctx, agent.ctxLimit, color));
    for (const block of detail.blocks || []) { const v = this.block(block); if (v) stack.appendChild(v); }
    if (detail.task) stack.appendChild(this.textBlock(detail.taskLabel || 'Task', detail.task));
    // Where it is now while the run moves; otherwise (finished, stopped, sleeping) its last step.
    const marker = this.model.markers()[agent.id];
    const live = marker && marker.node && !marker.stopped && !run.ended;
    const target = live ? marker.node : this.model.lastNodeOf(agent.id);
    if (target) {
      stack.appendChild(el('button', { type: 'button', class: 'btn', style: { alignSelf: 'flex-start' }, onclick: () => this.handlers.onJump(target) },
        live ? 'Show where it is now' : 'Show its last step'));
    }
    this.mount(stack);
  }

  // A subagent the describer named says what it is beside its name: "Subagent 1", the word itself.
  agentTag(agent) { return this.model.agentNamed(agent) ? agent.name : ''; }

  // The heading's accessible name keeps the name and the tag apart: "Slug function (Subagent 1)".
  labelHeading(h2, agent) {
    const tag = this.agentTag(agent);
    if (tag) h2.setAttribute('aria-label', this.model.agentLabel(agent) + ' (' + tag + ')'); else h2.removeAttribute('aria-label');
  }

  namedNote(agent) {
    if (!this.model.agentNamed(agent)) return agent.role === 'subagent' ? 'Bello names subagents in the order they start.' : '';
    const by = this.model.describedBy(this.model.narr.agents.get(agent.id));
    return (by ? 'Named by ' + by : 'Named by a model') + ' · Bello calls it ' + agent.name;
  }

  // Live values of an open card change in place, so its folds, focus and scroll stay.
  patchAgent(agent) {
    const run = this.model.run;
    const set = (name, text) => { const node = this.root.querySelector('[data-live="' + name + '"]'); if (node && node.textContent !== text) node.textContent = text; };
    set('name', this.model.agentLabel(agent));
    set('tag', this.agentTag(agent));
    set('named', this.namedNote(agent));
    const h2 = this.root.querySelector('.ptitle');
    if (h2) this.labelHeading(h2, agent);
    set('doing', doingText(run, agent));
    const doing = this.root.querySelector('[data-live="doing"]');
    if (doing) doing.classList.toggle('busy', isBusy(run, agent));
    set('model', agent.model || 'not recorded');
    set('engine', agent.engine || 'not recorded');
    set('effort', agent.effort || 'not recorded');
    set('ctx', agent.ctx != null ? num(agent.ctx) + ' tok' : 'not recorded');
    set('nodes', String(agent.nodes || 0));
    const fill = this.root.querySelector('.stack > .bar .barFill');
    if (fill && agent.ctx != null) {
      const scale = agent.ctxLimit ? agent.ctxLimit * 1.25 : Math.max(agent.ctx, 1) * 1.25;
      fill.style.width = clamp(agent.ctx / scale * 100, 0, 100).toFixed(1) + '%';
    }
  }

  // ---- Savings ------------------------------------------------------------------
  renderSavings(force) {
    const s = this.model.savings || {};
    const key = 'sav|' + JSON.stringify(s);
    if (!force && key === this.renderedKey) return;
    this.renderedKey = key;
    const stack = el('div', { class: 'stack node' });
    stack.appendChild(el('div', { class: 'panelHead' }, el('span', { class: 'agentLabel', style: { color: '#7BE3AA' } }, 'Tokens saved'), this.closeButton()));
    stack.appendChild(el('h2', { class: 'ptitle', text: savingsRecorded(this.model.run, s) ? num(s.total || 0) + ' tokens' : 'Nothing recorded' }));
    stack.appendChild(el('p', { class: 'ptext', text: 'Recorded numbers only. A part that had to be estimated says so, with its formula. A part with nothing recorded says "not recorded".' }));
    for (const part of s.parts || []) {
      const lines = el('div', { class: 'job' },
        el('span', { class: 'jobResult', style: { color: part.recorded && !part.off ? '#7BE3AA' : '#A9B1BC' },
          text: part.off ? 'off' : part.recorded ? num(part.tokens) + ' tok' + (part.estimate ? ' (estimate)' : '') : 'not recorded' }),
        el('span', { class: 'jobNote', text: part.text || '' }));
      if (part.formula) lines.appendChild(el('span', { class: 'jobNote mono', text: part.formula }));
      stack.appendChild(el('div', { class: 'block' }, el('h3', { class: 'h3', text: part.label }), lines));
    }
    this.mount(stack);
  }
}

// Plain text as paragraphs: blank lines separate them, single newlines stay line breaks.
function plainParagraphs(text) {
  const frag = document.createDocumentFragment();
  for (const chunk of String(text).split(/\n\s*\n/)) {
    if (!chunk.trim()) continue;
    const p = el('p', { class: 'mdP' });
    chunk.split('\n').forEach((line, i) => { if (i) p.appendChild(el('br')); p.appendChild(document.createTextNode(line)); });
    frag.appendChild(p);
  }
  return frag;
}

