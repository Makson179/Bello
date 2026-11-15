// Details panel: "Right now" (default), a selected node, an agent card, or the
// savings breakdown. Every value is rendered with textContent.

import { COLORS, PILL, clamp, clock, doingText, dur, el, hexA, isBusy, isStopped, kTok, num, savingsRecorded } from './fmt.js';
import { icon } from './icons.js';
import { agentColor } from './tree.js';

export class Panel {
  constructor(model, root, handlers) {
    this.model = model;
    this.root = root;
    this.handlers = handlers;
    this.mode = 'now';
    this.target = '';
    this.cache = new Map();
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
    return this.renderNow(force);
  }

  closeButton() {
    return el('button', { type: 'button', class: 'closeBtn btBtn', 'aria-label': 'Close details', onclick: () => this.handlers.onClose() }, icon('close', 16));
  }

  // ---- Right now --------------------------------------------------------------
  renderNow(force) {
    const model = this.model;
    const agents = [...model.agents.values()].filter((a) => !a.hidden);
    const key = 'now|' + agents.map((a) => a.id + a.state + a.doing).join('|') + '|' + (model.run.status || '') + '|' + isStopped(model.run) + '|' + !!model.run.ended;
    if (!force && key === this.renderedKey) return;
    this.renderedKey = key;
    const list = el('div', { class: 'nowList' });
    const ranked = agents.map((a) => ({ a, rank: isBusy(model.run, a) ? 0 : (a.state === 'closed' ? 2 : 1) }))
      .sort((x, y) => x.rank - y.rank || (x.a.order || 0) - (y.a.order || 0));
    for (const { a, rank } of ranked.slice(0, 40)) {
      const color = COLORS[a.role] || COLORS.system;
      const busy = rank === 0;
      const item = el('button', { type: 'button', class: 'nowItem btBtn', onclick: () => this.handlers.onAgent(a.id) });
      if (busy) item.style.borderColor = hexA(color, 0.45); else item.style.opacity = '0.7';
      const dot = el('span', { class: 'chipDot' });
      if (busy) dot.style.background = color; else dot.style.border = '1.5px solid ' + color;
      item.append(dot, el('span', { class: 'chipText' }, el('span', { class: 'nowName', text: a.name }), el('span', { class: 'nowStatus', text: doingText(model.run, a) })));
      list.appendChild(item);
    }
    const stack = el('div', { class: 'stack' },
      el('div', { class: 'block', style: { gap: '4px' } }, el('h2', { class: 'h2', text: 'Right now' }),
        el('p', { class: 'hint', text: 'Click any node in the tree to see what happened there.' })),
      list);
    if (isStopped(model.run)) {
      stack.insertBefore(el('p', { class: 'partialNote', text: model.run.alive === false
        ? 'The controller of this run is not running, so nothing is happening right now: this is the last recorded state. Resume the run with bello to continue it.'
        : 'The recording ends here, before the run finished: this is its last recorded state.' }), list);
    }
    const notes = model.run.notes || [];
    for (const note of notes) stack.appendChild(el('p', { class: 'partialNote', text: note }));
    stack.appendChild(this.legend());
    this.root.replaceChildren(stack);
  }

  legend() {
    const row = (sample, text) => el('div', { class: 'legendRow' }, el('span', { class: 'legendIcon' }, sample), text);
    const s = (style) => { const span = el('span'); Object.assign(span.style, style); return span; };
    return el('div', { class: 'legend' },
      el('h3', { class: 'h3', text: 'How to read the tree' }),
      row(s({ width: '10px', height: '10px', borderRadius: '50%', background: '#5EC8FF' }), 'An action of the coder or a subagent'),
      row(s({ width: '11px', height: '11px', borderRadius: '50%', border: '2px solid #A99BFF', boxSizing: 'border-box' }), 'A message between agents'),
      row(s({ width: '10px', height: '10px', borderRadius: '2px', background: '#FFB547', transform: 'rotate(45deg)' }), 'Supervision: triage, runtime, completion, adversary'),
      row(s({ width: '18px', height: '18px', borderRadius: '50%', border: '2px solid #5EC8FF', boxSizing: 'border-box' }), 'Where an agent is right now'),
      row(s({ width: '5px', height: '18px', borderRadius: '3px', background: '#5EC8FF', opacity: '.6' }), 'Branch thickness is the context size; it thins after NNFC'),
      row(s({ width: '18px', height: '2px', borderTop: '2px dotted #5EC8FF', opacity: '.8' }), 'Dotted branch: the agent was waiting'),
    );
  }

  // ---- Node -------------------------------------------------------------------
  async renderNode(force) {
    const node = this.model.byId.get(this.target) || this.findMember(this.target);
    if (!node) { this.renderedKey = ''; this.root.replaceChildren(el('p', { class: 'hint', text: 'This node is not part of the current map.' })); return; }
    const key = 'node|' + node.id + '|' + (node._v || 0);
    if (!force && key === this.renderedKey) return;
    this.renderedKey = key;
    let detail = this.cache.get(key);
    if (!detail) {
      try {
        detail = await this.handlers.fetchNode(node.id);
      } catch (err) {
        detail = { error: String(err && err.message || err) };
      }
      this.cache.set(key, detail);
      if (this.cache.size > 300) this.cache.delete(this.cache.keys().next().value);
      if (this.renderedKey !== key) return;
    }
    this.root.replaceChildren(this.nodeView(node, detail));
  }

  findMember(id) {
    const hash = id.indexOf('#');
    if (hash < 0) return null;
    const parent = this.model.byId.get(id.slice(0, hash));
    if (!parent || !parent.g || !parent.g.m) return null;
    return parent.g.m.find((m) => m.id === id) || null;
  }

  nodeView(node, d) {
    const model = this.model;
    const color = agentColor(model, node.a);
    const stack = el('div', { class: 'stack node' });
    const label = el('span', { class: 'agentLabel', style: { color } }, el('span', { class: 'chipDot', style: { background: color } }), d.agentName || '', el('span', { class: 'kindLabel', text: d.kindLabel || '' }));
    stack.appendChild(el('div', { class: 'panelHead' }, label, this.closeButton()));
    stack.appendChild(el('h2', { class: 'ptitle', text: d.title || node.t }));
    const meta = el('div', { class: 'pmeta' });
    const start = model.run.started;
    const t0 = d.t0 != null ? d.t0 : node.t0;
    const t1 = d.t1 != null ? d.t1 : node.t1;
    const running = t1 == null && (d.status === 'running' || node.st === 'run');
    if (t0 != null && start != null) meta.appendChild(el('span', { text: clock(t0 - start) + (running ? ' → now' : (t1 != null && t1 > t0 ? ' → ' + clock(t1 - start) : '')) }));
    if (t0 != null) {
      const nowT = model.run.clock || (Date.now() / 1000);
      if (running) meta.appendChild(el('span', { text: dur(nowT - t0) + ' so far' }));
      else if (t1 != null && t1 > t0) meta.appendChild(el('span', { text: dur(t1 - t0) }));
    }
    const statusText = d.statusText || (running ? 'in progress' : 'done');
    const statusColor = d.statusColor ? (PILL[d.statusColor] || d.statusColor) : (running ? '#FFD08A' : '#7BE3AA');
    meta.appendChild(el('span', { style: { color: statusColor }, text: statusText }));
    stack.appendChild(meta);
    if (d.error) stack.appendChild(el('p', { class: 'partialNote', text: 'Could not load the details: ' + d.error }));
    if (d.text) stack.appendChild(el('p', { class: 'ptext', text: d.text }));
    for (const block of d.blocks || []) {
      const view = this.block(block);
      if (view) stack.appendChild(view);
    }
    if (d.titleSource) stack.appendChild(el('p', { class: 'hint', style: { fontSize: '11.5px' }, text: 'Title: ' + d.titleSource }));
    return stack;
  }

  block(b) {
    const h = (text) => el('h3', { class: 'h3', text });
    if (b.type === 'quote') return el('div', { class: 'block' }, h(b.label), el('p', { class: 'quote', text: b.text }));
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
        const card = el('button', { type: 'button', class: 'cardBtn btBtn', onclick: () => s.node ? this.handlers.onJump(s.node) : this.handlers.onAgent(s.agent) },
          el('span', { class: 'cardName' }, el('span', { class: 'chipDot', style: { background: COLORS.subagent } }), s.name || '', el('span', { class: 'cardModel', text: s.model || '' })),
          el('span', { class: 'cardText', text: s.task || 'Task not recorded by this Bello version.' }));
        wrap.appendChild(card);
      }
      return wrap;
    }
    if (b.type === 'command') {
      const job = el('div', { class: 'job' }, el('code', { class: 'jobCmd', text: '$ ' + (b.cmd || '') }));
      if (b.result) job.appendChild(el('span', { class: 'jobResult', style: { color: PILL[b.resultColor] || '#C9CED6' }, text: b.result }));
      if (b.cwd) job.appendChild(el('span', { class: 'jobNote mono', style: { fontSize: '11.5px' }, text: 'in ' + b.cwd }));
      if (b.note) job.appendChild(el('span', { class: 'jobNote', text: b.note }));
      return el('div', { class: 'block' }, h(b.label || 'Command'), job);
    }
    if (b.type === 'output') return el('div', { class: 'block' }, h(b.label || 'Output, last lines'), el('pre', { class: 'quote mono', style: { fontSize: '12px' }, text: b.text }));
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
        if (b.reason) job.appendChild(el('span', { class: 'jobNote', style: { color: '#C9CED6', fontSize: '13px' }, text: b.reason }));
        wrap.append(h(b.label || 'Decision'), job);
      }
      if (b.message) wrap.append(h(b.messageLabel || 'Message to the coder'), el('p', { class: 'quote', text: b.message }));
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
      if (b.ctx != null && b.ctxLimit) wrap.appendChild(el('span', { class: 'hint', style: { fontSize: '12px' }, text: 'The mark is the ' + kTok(b.ctxLimit) + ' threshold where NNFC compresses the context.' }));
      return wrap;
    }
    if (b.type === 'links') {
      const wrap = el('div', { class: 'block' }, h('Connected'));
      for (const l of b.items || []) {
        const color = agentColor(this.model, l.agent);
        wrap.appendChild(el('button', { type: 'button', class: 'linkBtn btBtn', onclick: () => this.handlers.onJump(l.node) },
          el('span', { class: 'linkDir', text: l.dir }), el('span', { class: 'chipDot', style: { background: color } }), el('span', { class: 'linkTitle', text: l.title })));
      }
      return wrap;
    }
    if (b.type === 'members') {
      const wrap = el('div', { class: 'block' }, h(b.label || 'Steps in this group'));
      const list = el('ul', { class: 'checklist' });
      for (const m of b.items || []) list.appendChild(el('li', null, el('span', { class: 'st', style: { color: '#8C95A2' }, text: m.clock || '' }), el('span', { text: m.title })));
      wrap.appendChild(list);
      return wrap;
    }
    if (b.type === 'text') return el('div', { class: 'block' }, b.label ? h(b.label) : null, el('p', { class: 'ptext', text: b.text }));
    if (b.type === 'packet') {
      const wrap = el('div', { class: 'block' }, h(b.label || 'Review packet'));
      const out = el('pre', { class: 'quote mono', style: { fontSize: '11.5px', display: 'none' } });
      const button = el('button', { type: 'button', class: 'tbtn btBtn', style: { alignSelf: 'flex-start' } }, 'Show the review packet');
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
    if (!agent) { this.root.replaceChildren(el('p', { class: 'hint', text: 'This agent is not part of the current map.' })); return; }
    const run = this.model.run;
    const key = 'agent|' + agent.id + '|' + agent.state + '|' + agent.doing + '|' + agent.nodes + '|' + agent.ctx + '|' + isStopped(run) + '|' + !!run.ended;
    if (!force && key === this.renderedKey) return;
    this.renderedKey = key;
    let detail = this.cache.get('a|' + agent.id + '|' + agent.taskVersion);
    if (!detail) {
      try { detail = await this.handlers.fetchAgent(agent.id); } catch (err) { detail = {}; }
      this.cache.set('a|' + agent.id + '|' + agent.taskVersion, detail);
      if (this.renderedKey !== key) return;
    }
    const color = COLORS[agent.role] || COLORS.system;
    const busy = isBusy(run, agent);
    const stack = el('div', { class: 'stack node' });
    stack.appendChild(el('div', { class: 'panelHead' },
      el('span', { class: 'agentLabel', style: { color } }, el('span', { class: 'chipDot', style: { background: color } }), 'Agent'), this.closeButton()));
    stack.appendChild(el('h2', { class: 'ptitle', text: agent.name }));
    stack.appendChild(el('p', { class: 'ptext', text: detail.roleText || agent.roleText || '' }));
    stack.appendChild(el('div', { class: 'nowCard' }, el('span', { class: 'nowCardLabel', text: 'Now' }), el('span', { style: { fontSize: '13.5px', lineHeight: '1.5', color: busy ? '#F2F4F7' : '#A9B1BC' }, text: doingText(run, agent) })));
    stack.appendChild(el('div', { class: 'grid2' },
      el('span', { class: 'gk', text: 'Model' }), el('span', { class: 'gv mono', text: agent.model || 'not recorded' }),
      el('span', { class: 'gk', text: 'Engine' }), el('span', { class: 'gv', text: agent.engine || 'not recorded' }),
      el('span', { class: 'gk', text: 'Effort' }), el('span', { class: 'gv', text: agent.effort || 'not recorded' }),
      el('span', { class: 'gk', text: 'Context now' }), el('span', { class: 'gv mono', text: agent.ctx != null ? num(agent.ctx) + ' tok' : 'not recorded' }),
      el('span', { class: 'gk', text: 'Nodes so far' }), el('span', { class: 'gv', text: String(agent.nodes || 0) })));
    if (agent.ctx != null) stack.appendChild(this.gauge(agent.ctx, agent.ctxLimit, color));
    for (const block of detail.blocks || []) { const v = this.block(block); if (v) stack.appendChild(v); }
    if (detail.task) stack.appendChild(el('div', { class: 'block' }, el('h3', { class: 'h3', text: detail.taskLabel || 'Task' }), el('p', { class: 'quote', text: detail.task })));
    // Where it is now while the run moves; otherwise (finished, stopped, sleeping) its last step.
    const marker = this.model.markers()[agent.id];
    const live = marker && marker.node && !marker.stopped && !run.ended;
    const target = live ? marker.node : this.model.lastNodeOf(agent.id);
    if (target) {
      stack.appendChild(el('button', { type: 'button', class: 'tbtn btBtn', style: { alignSelf: 'flex-start' }, onclick: () => this.handlers.onJump(target) }, live ? 'Show where it is now' : 'Show its last step'));
    }
    this.root.replaceChildren(stack);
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
      if (part.formula) lines.appendChild(el('span', { class: 'jobNote mono', style: { fontSize: '11.5px' }, text: part.formula }));
      stack.appendChild(el('div', { class: 'block' }, el('h3', { class: 'h3', text: part.label }), lines));
    }
    this.root.replaceChildren(stack);
  }
}
