// The step panel: what one step of the run did, in two tabs.
//
//   Summary (shown first): plain words for someone who does not program: the headline, what happened, what
//     came out of it and why it matters, and at most three key facts (no commands, file paths, code, token
//     counts or model names).
//   Details: everything technical: each command with a plain label (its raw command line shows when the line
//     is opened), output, files, the log distiller's saving and context compression in plain words, the model
//     and effort, the wake number, the review packet, the recorded text, who described the step and Bello's
//     own title.
// Previous / next buttons along the story stay below both tabs. The plain texts come from the describer
// (narration "p", describer-v2) when it wrote them; otherwise the page derives them here from the data the
// panel already has, so a run described by describer-v1, or not at all, reads plainly too. Nothing here
// animates or asks for frames.

import { PILL, counted, dur, el, num, timeText } from './fmt.js';
import { agentColor, subagentOf, displayName } from './palette.js';
import { secs } from './story.js';

// ---- Commands in plain words ----------------------------------------------------------------
const COMMAND_RULES = [
  [/\b(unittest|pytest|py\.test|tox|nox|jest|vitest|mocha|go test|cargo test|npm (run )?test)\b/i, 'Ran the tests'],
  [/\b(check\.py|lint|ruff|flake8|pylint|mypy|pyright|eslint|black|prettier|tsc)\b/i, 'Ran the code checks'],
  [/\bgit (diff|show)\b/i, 'Looked at the changes'],
  [/\bgit status\b/i, 'Checked which files changed'],
  [/\bgit log\b/i, 'Looked at the history of changes'],
  [/\bgit (add|commit|apply|checkout|restore|stash)\b/i, 'Saved or restored changes'],
  [/\b(pip|npm|yarn|pnpm|uv|poetry) (install|add|sync)\b/i, 'Installed what the code needs'],
  [/^(read|cat|sed|head|tail|less|more|nl|cut|wc|jq)\b/i, 'Read a file'],
  [/^(grep|rg|ag|find|fd)\b/i, 'Searched the files'],
  [/^(ls|tree|stat)\b/i, 'Listed files'],
  [/shell loop|^for\b|^while\b/i, 'Ran a few commands in a row'],
  [/^(python3?|node)\s+-(c|e)\b/i, 'Ran a short script'],
  [/^(python3?|node|bash|sh)\b/i, 'Ran a program'],
  [/^(edit|write|apply_patch|patch)\b/i, 'Changed a file'],
];

export function commandLabel(text) {
  const cmd = String(text || '').replace(/^(re)?run\s+/i, '').replace(/\s·\s.*$/, '').trim();
  for (const [pattern, label] of COMMAND_RULES) if (pattern.test(cmd)) return label;
  return 'Ran a command';
}

// "exit 0 · 413 of 413 pass" -> { ok: true, word: 'worked' }; a title "Run git diff · exit 0" too.
function resultOf(text, ok) {
  const s = String(text || '');
  const code = /exit (\d+)/.exec(s);
  if (code) return { ok: code[1] === '0', word: code[1] === '0' ? 'worked' : 'failed' };
  if (ok === true) return { ok: true, word: 'worked' };
  if (ok === false) return { ok: false, word: 'failed' };
  return { ok: null, word: '' };
}

// Every command a step stands for: a single command block, a batch's members, a check's "What it ran" list.
function commandsOf(d, step, over) {
  const out = [];
  for (const b of d.blocks || []) {
    if (b.type === 'command') {
      const r = resultOf(b.result, b.resultColor === 'ok' ? true : b.resultColor === 'bad' ? false : null);
      out.push({ raw: b.cmd || '', label: commandLabel(b.cmd), ok: r.ok, word: r.word, note: b.result || '' });
    }
  }
  if (step && step.kind === 'batch' && step.members) {
    for (const x of step.members) {
      const r = x.t1 == null ? { ok: null, word: over ? 'no result' : 'running' } : resultOf(x.result, !!x.ok);
      const bello = x.bello || x.title || '';
      out.push({ raw: String(bello).replace(/^(re)?run\s+/i, ''), label: commandLabel(bello), plain: x.title !== bello && plainEnough(x.title) ? x.title : '', ok: r.ok, word: r.word,
        note: x.t1 != null && x.t1 - x.t >= 0.05 ? 'took ' + secs(x.t1 - x.t) : '', waited: x.waited || 0, row: x.row });
    }
  } else {
    for (const b of d.blocks || []) {
      if (b.type !== 'members' || !/ran/i.test(b.label || '')) continue;
      for (const m of b.items || []) {
        const r = resultOf(m.title);
        out.push({ raw: String(m.title || '').replace(/^(re)?run\s+/i, '').replace(/\s·\s.*$/, ''), label: commandLabel(m.title),
          ok: r.ok, word: r.word, note: '' });
      }
    }
  }
  return out;
}

// Consecutive commands with the same label as one line: "Ran the code checks (5 times)".
function grouped(commands) {
  const out = [];
  for (const c of commands) {
    const last = out[out.length - 1];
    if (last && last.label === c.label) { last.n += 1; last.ok = last.ok === false || c.ok === false ? false : last.ok && c.ok; }
    else out.push({ label: c.label, n: 1, ok: c.ok });
  }
  return out;
}

// ---- Plain texts derived in the page (a fallback for steps the describer did not write them for) ----
const TESTS = /(\d+) of (\d+) pass/i;
const TESTS_TEXT = /(\d+) tests?(?:,| passed| pass|\)|:)?\s*(?:OK|pass)/i;

function testsOf(d) {
  for (const b of d.blocks || []) {
    const m = b.type === 'command' ? TESTS.exec(b.result || '') : null;
    if (m) return { passed: +m[1], total: +m[2] };
  }
  const m = TESTS.exec(d.text || '');
  if (m) return { passed: +m[1], total: +m[2] };
  const n = /\((\d+) tests?\)|(\d+) tests? (?:pass|OK)/i.exec(d.text || '');
  if (n && /\bOK\b|pass/i.test(d.text || '')) return { passed: +(n[1] || n[2]), total: +(n[1] || n[2]) };
  const q = (d.blocks || []).find((b) => b.type === 'quote');
  const t = TESTS_TEXT.exec((q && q.text) || d.text || '');
  return t ? { passed: +t[1], total: +t[1] } : null;
}

function blockOf(d, type) { return (d.blocks || []).find((b) => b.type === type) || null; }

// The words a plain summary may not have: commands, paths, code, model names, token counts.
const TECHNICAL = /`|\/|\.(py|js|ts|md|json|jsonl|txt)\b|\b(python3?|git|unittest|pytest|npm|nfkd|stdlib|tok(ens)?|claude|sonnet|haiku|gpt|codex)\b|\b[a-z]+_[a-z_]+\b|\(\)/i;
const plainEnough = (text) => !!text && !TECHNICAL.test(text);

function who(model, node) {
  const agent = model.agents.get(node.a);
  if (!agent) return 'The agent';
  if (agent.role === 'subagent') return 'The helper "' + model.agentLabel(agent) + '"';
  if (agent.role === 'completion') return 'The reviewer';
  if (agent.role === 'adversary') return 'The adversary';
  if (agent.role === 'coder') return 'The coder';
  return displayName(model, agent);
}

// ---- A small action in the words of its record (no model call): what it did, what came out ----------------------
const SMALL = new Set(['list', 'read', 'write', 'search', 'exec', 'web', 'think', 'send']);
// a line of a listing: one file or folder name, no spaces
const LISTED = /^[\w.@+\-/]+\/?$/;

// What a shell command line did, in words, part by part ("listed minisql", "printed minisql/errors.py",
// "searched SPEC.md for "Internal layout""); what a pipe feeds into only shortens the output and is left out.
export function shellWords(line) {
  const out = [];
  // a here-document's body is the script it feeds in, not commands of the line: only its first line stays
  const text = String(line || '').replace(/<<-?\s*['"]?(\w+)['"]?[^\n]*\n[\s\S]*?(\n\s*\1\s*(?=\n|$)|$)/g, (m) => m.split('\n')[0]);
  for (let part of text.split(/\s*(?:;|&&|\|\||\n)\s*/)) {
    part = part.replace(/^(do|then|else)\s+/, '');
    const stage = part.split(/\s+\|\s+|\|/)[0].trim();
    const words = stage.match(/"[^"]*"|'[^']*'|\S+/g) || [];
    if (!words.length) continue;
    const name = words[0].replace(/^.*\//, ''), unq = (w) => w.replace(/^["']|["']$/g, '');
    const to = words.findIndex((w) => /^>>?$/.test(w) || /^>>?\S/.test(w));
    const target = to < 0 ? '' : unq(words[to].replace(/^>>?/, '') || words[to + 1] || '');
    const args = words.slice(1, to < 0 ? undefined : to).filter((w) => !/^-/.test(w) && !/[<>]/.test(w)).map(unq)
      .filter((w) => w && !/^\d+$/.test(w)).map((w) => (/^\$/.test(w) ? 'each file' : w));
    const files = (list) => listWords(list.slice(0, 2)) + (list.length > 2 ? ' and ' + (list.length - 2) + ' more' : '');
    if (['cd', 'echo', 'true', 'done', 'fi', 'esac', 'set', 'export'].includes(name)) continue;
    if (name === 'for') { const i = words.indexOf('in'); out.push('went through ' + (i > 0 && words.length > i + 1 ? files(words.slice(i + 1).map(unq)) : 'a list') + ' one by one'); continue; }
    if (name === 'while' || name === 'if') { out.push(name === 'while' ? 'ran a loop' : 'checked a condition'); continue; }
    if (target && (name === 'cat' || name === 'echo' || name === 'printf' || name === 'tee')) { out.push('wrote ' + target); continue; }
    if (name === 'ls') out.push('listed ' + (args.length ? files(args) : 'the folder'));
    else if (name === 'cat') out.push('printed ' + (args.length ? files(args) : 'a file'));
    else if (name === 'head' || name === 'tail') out.push('printed the ' + (name === 'head' ? 'start' : 'end') + ' of ' + (args[0] || 'a file'));
    else if (name === 'grep' || name === 'rg') out.push('searched ' + (args.length > 1 ? files(args.slice(1)) : 'the files') + (args[0] ? ' for "' + args[0] + '"' : ''));
    else if (name === 'sed' || name === 'nl') out.push('printed lines of ' + (args[args.length - 1] || 'a file'));
    else if (name === 'find') out.push('looked for files' + (args[0] && args[0] !== '.' ? ' in ' + args[0] : ''));
    else if (name === 'wc') out.push('counted the ' + (/\s-c\b/.test(stage) ? 'characters' : /\s-l\b/.test(stage) ? 'lines' : 'lines and words') + ' of ' + (args.length ? files(args) : 'files'));
    else if (name === 'rm') out.push('removed ' + (args.length ? files(args) : 'a file'));
    else if (name === 'mkdir') out.push('made the folder ' + (args[0] || ''));
    else if (/^python3?$/.test(name) && /\s-m\s+(unittest|pytest)\b/.test(stage)) out.push('ran the tests');
    else if (/^python3?$/.test(name) && (/\s-c\s/.test(stage) || /\s-(\s|$)/.test(stage + ' ') || !args.length)) out.push('ran a short Python script');
    else if (/^python3?$/.test(name)) out.push('ran ' + args[0]);
    else if (name === 'pytest' || (name === 'npm' && /^(test|t)$/.test(args[0] || ''))) out.push('ran the tests');
    else if (name === 'npm' && args[0] === 'run' && args[1]) out.push('ran the ' + args[1] + ' script');
    else if (['node', 'bash', 'sh', 'ruby', 'perl', 'deno', 'bun'].includes(name) && args[0]) out.push('ran ' + args[0]);
    else out.push('ran ' + name);
  }
  return [...new Set(out)];
}

// A message as plain words: no Markdown marks, one line, clipped at a word.
function plainWords(text, n) {
  const t = String(text || '').replace(/`+/g, '').replace(/\*\*|__/g, '').replace(/^\s*[-*]\s+/gm, '').replace(/\s+/g, ' ').trim();
  if (t.length <= n) return t;
  const cut = t.slice(0, n), at = cut.lastIndexOf(' ');
  return (at > n * 0.6 ? cut.slice(0, at) : cut).replace(/[\s,;:.-]+$/, '') + '…';
}

function clipLine(text, n = 160) { text = String(text || '').trim(); return text.length > n ? text.slice(0, n - 1).trimEnd() + '…' : text; }

// A small action's Summary from its record: which files a listing showed, which file was read and how long it
// is, which file was written, what a command was for, its result and its error, what a message said; and plainly
// what the record does not keep.
function smallAction(someone, node, d, commands) {
  const out = { summary: '', facts: [], record: true };
  const said = (d.blocks || []).find((b) => b.type === 'quote' && b.text);
  const files = blockOf(d, 'files'), block = blockOf(d, 'command');
  // a newer Bello records the start of an output as well as its end
  const outputs = (d.blocks || []).filter((b) => b.type === 'output'), head = outputs.find((b) => b.part === 'head'), output = outputs.find((b) => b.part !== 'head');
  const names = files && files.items ? files.items : [];
  const fileList = () => listWords(names.slice(0, 3)) + (names.length > 3 || files.more ? ' and ' + (names.length - 3 + (files.more || 0)) + ' more' : '');
  const parts = [];
  if ((node.k === 'think' || node.k === 'send') && said) {
    parts.push(someone + ' said: "' + plainWords(said.text, 600) + '"');
  } else if (node.k === 'read' && names.length && !block) {
    const n = files.chars;
    parts.push(someone + ' read ' + fileList() + (n ? ' (' + num(n) + ' characters' + (names.length > 1 ? ' in all' : '') + ').' : '.'));
    if (!n) parts.push('Bello’s record does not say how long ' + (names.length > 1 ? 'they are.' : 'it is.'));
    if (n) out.facts.push(num(n) + ' characters read');
  } else if (node.k === 'write' && names.length && !block) {
    const kinds = files.changes || [], lines = (files.lines || []).filter(Boolean), created = files.created || [];
    const made = created.length ? created.filter(Boolean).length : kinds.filter((k) => k === 'add').length;
    const known = created.length || kinds.length;
    const how = !known ? '' : made === names.length ? (names.length > 1 ? ' (new files)' : ' (a new file)')
      : !made ? (names.length > 1 ? ' (files that were already there)' : ' (a file that was already there)') : '';
    const plus = lines.reduce((n, l) => n + l[0], 0), minus = lines.reduce((n, l) => n + l[1], 0);
    const counted = lines.length ? ' (+' + num(plus) + '/−' + num(minus) + ' line' + (plus + minus === 1 ? '' : 's') + (names.length > 1 ? ' in all' : '') + ')' : '';
    if (counted && made === names.length) parts.push(someone + ' made ' + (names.length > 1 ? 'the new files ' : 'the new file ') + fileList() + ' (+' + num(plus) + ' line' + (plus === 1 ? '' : 's') + (names.length > 1 ? ' in all' : '') + ').');
    else parts.push(someone + ' wrote ' + fileList() + (counted || how) + '.');
    if (!lines.length) parts.push('Bello’s record keeps no count of the lines it changed.');
    if (lines.length) out.facts.push(minus ? '+' + num(plus) + ' / −' + num(minus) + ' lines' : '+' + num(plus) + ' lines');
    if (known) out.facts.push(made === names.length ? 'New file' + (names.length > 1 ? 's' : '') : !made ? 'Changed' : made + ' new, ' + (names.length - made) + ' changed');
  } else if (block) {
    const did = shellWords(block.cmd), c = commands[0] || {};
    parts.push(someone + ' ' + (did.length ? listWords(did) : (c.label || 'Ran a command').replace(/^./, (x) => x.toLowerCase())) + '.');
    if (/…$/.test(String(block.cmd || '').trim())) parts.push('Bello’s record keeps only the start of the command line.');
    const lines = output && output.text ? String(output.text).split('\n').map((l) => l.trim()).filter(Boolean) : [];
    const first = head && head.text ? String(head.text).split('\n').map((l) => l.trim()).filter(Boolean) : [];
    // a listing: the whole kept end, or the run of names the output starts with (an ls before other commands)
    const leading = first.slice(0, first.findIndex((l) => !LISTED.test(l)) < 0 ? first.length : first.findIndex((l) => !LISTED.test(l)));
    const listing = lines.length >= 2 && lines.every((l) => LISTED.test(l)) ? lines : /(^|[;&|\s])ls\b/.test(block.cmd || '') && leading.length >= 2 ? leading : null;
    out.code = String(block.cmd || '');
    if (c.ok === false) {
      const err = [...lines].reverse().find((l) => /error|exception|failed|not found|no such|denied|traceback/i.test(l)) || lines[lines.length - 1];
      parts.push('It failed' + (block.result ? ' (' + block.result + ')' : '') + (err ? ': "' + clipLine(err) + '"' : '; Bello’s record keeps no output of it') + '.');
      out.facts.push('Failed');
    } else if (listing) {
      const shown = listing.filter((l) => l !== '__pycache__' && l !== '__pycache__/');
      parts.push('It worked. The listing showed ' + shown.length + ' entr' + (shown.length === 1 ? 'y' : 'ies') + ': ' + listWords(shown.slice(0, 8)) + (shown.length > 8 ? ' and ' + (shown.length - 8) + ' more' : '') + '.');
      out.facts.push(counted(shown.length, 'entry', 'entries'));
    } else {
      parts.push(c.ok === true ? 'It worked.' : 'Its result is not recorded.');
      if (node.k === 'list' && /\bls\b/.test(block.cmd || '') && !head) {
        parts.push(lines.length ? 'Bello’s record keeps only the last lines of its output, and they come from a later part of the command, so which files it listed is not recorded.'
          : 'Bello’s record keeps no output of it, so which files it listed is not recorded.');
      } else if (lines.length) parts.push('The last line of its output: "' + clipLine(lines[lines.length - 1]) + '".');
      else parts.push('Bello’s record keeps no output of it.');
    }
  } else if (said) {
    parts.push(someone + ' said: "' + plainWords(said.text, 600) + '"');
  } else return null;
  out.summary = parts.join(' ');
  return out;
}

function derive(model, node, d, step, commands) {
  const tests = testsOf(d);
  const decision = blockOf(d, 'decision');
  const bars = (d.blocks || []).filter((b) => b.type === 'bars');
  const files = blockOf(d, 'files');
  const kind = step ? step.kind : node.k;
  const out = { summary: '', outcome: '', why: '', facts: [], story: [] };
  const someone = who(model, node);
  const allOk = commands.length > 0 && commands.every((c) => c.ok === true);
  const failed = commands.filter((c) => c.ok === false).length;
  const open = commands.filter((c) => c.ok == null).length;  // no result (yet)
  if (kind === 'test' || (tests && commands.length === 1)) {
    const all = tests && tests.passed === tests.total;
    out.summary = someone + ' ran the project\'s automatic tests, small programs that check the code does what the task asks.';
    out.outcome = tests ? (all ? (tests.total === 1 ? 'The test passed.' : 'All ' + num(tests.total) + ' tests passed.') : num(tests.passed) + ' of ' + num(tests.total) + ' tests passed; the others still fail.')
      : (allOk ? 'The tests ran without errors.' : failed ? 'Some tests failed.' : 'The result was not recorded.');
    out.why = all ? 'Passing tests are the run\'s main proof that the code works.' : 'The failing tests show what is still left to do.';
    if (tests) out.facts.push((all ? counted(tests.total, 'test') + ' passed' : num(tests.passed) + ' of ' + num(tests.total) + ' passed'));
    out.record = !!tests;
    out.story = ['Started the project\'s automatic tests.', 'Read the result.'];
  } else if (kind === 'batch') {
    const g = grouped(commands);
    const kinds = commands.map((c) => (/^(\w+) check/i.exec(c.plain || '') || [])[1]).filter(Boolean).map((w) => w.toLowerCase());
    const what = kinds.length === commands.length ? commands.length + ' code checks (' + listWords(kinds) + ')'
      : g.length === 1 ? g[0].label.replace(/^Ran /, '').toLowerCase() + ', ' + commands.length + ' runs' : commands.length + ' commands';
    out.summary = someone + ' ran ' + what + ' at the same time. Bello ran them side by side instead of one after another, which saves waiting time.';
    out.outcome = allOk ? 'All ' + commands.length + ' passed.' : failed ? failed + ' of them failed.' : open + ' of them had no result yet.';
    out.why = allOk ? 'The code passed its checks, so the coder could go on.' : failed ? 'A failed run means the coder has something to fix.' : '';
    // the key facts from Bello's own batch record (how many, most at once, how many waited), never the model's
    out.facts.push(...batchFacts(d, commands));
    const waited = commands.filter((c) => c.waited).length;
    out.record = true;
    out.story = [someone + ' asked for ' + commands.length + ' checks in one go.', 'Bello started them side by side' + (waited ? '; ' + waited + ' waited a moment for a free slot.' : '.'), ...commands.filter((c) => c.plain).map((c) => c.plain + '.')];
  } else if (node.k === 'review') {
    const accept = decision && /accept|pass|ok/i.test(decision.decision || '');
    const g = grouped(commands);
    const checked = [...new Set(g.map((x) => x.label))].map((x) => (x === 'Ran a few commands in a row' ? 'ran a few more commands' : x === 'Read a file' ? 'read the files' : x.charAt(0).toLowerCase() + x.slice(1)));
    out.summary = someone + ', a separate AI agent, checked the finished work against the task' + (checked.length ? ': it ' + listWords(checked) + '.' : '.');
    out.outcome = decision ? (accept ? 'It accepted the work.' : 'It sent the work back to the coder with what to fix.') : '';
    out.why = accept ? 'The work is checked against the task; next, the adversary tries to break it.' : 'The coder has to fix what the reviewer found before the run can finish.';
    // the key facts from Bello's record of the review: its decision, which attempt, the tests it ran
    const attempt = kvValue(d, 'Attempt');
    if (decision) out.facts.push(accept ? 'Accepted' : 'Sent back');
    if (attempt != null && Number(attempt) > 0) out.facts.push(Number(attempt) === 1 ? 'First attempt' : 'Attempt ' + attempt);
    if (tests) out.facts.push(tests.passed === tests.total ? counted(tests.total, 'test') + ' passed' : num(tests.passed) + ' of ' + num(tests.total) + ' tests passed');
    else if (files && files.items) out.facts.push(counted(files.items.length + (files.more || 0), 'file') + ' checked');
    out.record = !!decision;
    out.story = ['Read the task and the finished work.', ...g.map((x) => x.label + (x.n > 1 ? ' (' + x.n + ' times)' : '') + '.')];
  } else if (kind === 'verdict' || decision) {
    // the adversary, the findings checker, triage and the supervisor stepping in: no review verdict and no reviewer's
    // reason; what Bello's record decided is a fact, and the describer's own facts go first
    const said = decision && { intervene: 'Stepped in', escalate: 'Supervisor woken', noop: 'No action needed', restart: 'Restarted',
      deny: 'Denied' }[String(decision.decision || '')];
    out.summary = (step && step.explain) || '';
    if (said) out.facts.push(said);
    out.story = grouped(commands).map((x) => x.label + (x.n > 1 ? ' (' + x.n + ' times)' : '') + '.');
  } else if (node.k === 'recv' && node.ts === 'template:no-marker-reminder') {
    // Bello's one reminder after a coder turn without the readiness marker, in Bello's recorded words: not a helper's result
    out.summary = d.text || '';
  } else if (kind === 'merge' || node.k === 'recv') {
    const helper = model.agents.get((blockOf(d, 'links') || { items: [{}] }).items[0].agent);
    const name = helper ? model.agentLabel(helper) : 'a helper';
    out.summary = 'The helper "' + name + '" finished its part of the work and reported back to the coder.';
    out.outcome = tests ? (tests.total === 1 ? 'Its test passes.' : 'Its ' + num(tests.total) + ' tests pass.') : 'Its part is done.';
    out.why = 'The coder puts this part together with the other helpers\' parts.';
    out.facts.push('Part done');
    if (tests) out.facts.push(counted(tests.total, 'test') + ' passed');
    out.story = ['The helper "' + name + '" got one part of the task from the coder.', 'It wrote that part and tested it.', 'It sent its result back to the coder.'];
  } else if (SMALL.has(node.k) && (!step || step.kind !== 'batch') && smallAction(someone, node, d, commands)) {
    Object.assign(out, smallAction(someone, node, d, commands));
  } else if (commands.length) {
    const g = grouped(commands);
    out.summary = someone + ' ' + listWords(g.map((x) => x.label.charAt(0).toLowerCase() + x.label.slice(1))) + '.';
    out.outcome = failed ? 'It failed.' : allOk ? 'It worked.' : '';
    out.story = g.map((x) => x.label + '.');
  } else {
    out.summary = (step && step.explain) || '';
  }
  return out;
}

// A compression Bello skipped, in words: how large the memory was then, if the record says.
export function skippedText(text) {
  const m = /([\d][\d,.]*)\s*(k\b|tokens|tok\b)/i.exec(String(text || ''));
  const size = m ? (m[2].toLowerCase() === 'k' ? m[1] + 'k' : m[1]) + ' tokens' : '';
  return 'Once Bello left it as it was: ' + (size ? 'the memory held ' + size + ', and ' : '') + 'compressing it would not have made it smaller.';
}

// A batch's key facts from Bello's own record: the most at once, how many waited for a slot, and
// how they ended. An older Bello wrote no batch record: then the commands' own waits say it.
export function batchFacts(d, commands) {
  const queued = kvValue(d, 'Waited for a slot');
  const waited = queued != null ? Number(queued) || 0 : commands.filter((c) => c.waited).length;
  const recorded = kvValue(d, 'Most at once'), most = recorded != null ? Number(recorded) : commands.length - waited;
  const failed = commands.filter((c) => c.ok === false).length, open = commands.filter((c) => c.ok == null).length;
  // (the title says how many there were: the facts say how they ran)
  const facts = [most < commands.length ? most + ' at once' : 'all ' + commands.length + ' at once'];
  if (waited) facts.push(waited + ' waited for a free slot');
  facts.push(!failed && !open ? 'all passed' : failed ? failed + ' failed' : open + ' without a result');
  return facts;
}

// A value Bello recorded in one of the step's key-value blocks ("Most at once", "Attempt"), or null.
function kvValue(d, key) {
  for (const b of (d && d.blocks) || []) {
    if (b.type !== 'kv' || !b.items) continue;
    for (const [k, v] of b.items) if (k === key && v != null && v !== '') return v;
  }
  return null;
}

function listWords(items) {
  if (items.length <= 1) return items.join('');
  return items.slice(0, -1).join(', ') + ' and ' + items[items.length - 1];
}

// ---- The fact check (as supervisor/ui/narration.py check_facts) ------------------------------------
// A key fact that repeats or contradicts the title or a fact before it is dropped: the same count of the
// same thing ("413 tests passed" under "All 413 tests pass"), another count of it ("4 checks ran together"
// after "5 checks at once"), or nearly the same words.
const NUMBER_WORDS = { one: 1, two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7, eight: 8, nine: 9, ten: 10, eleven: 11, twelve: 12 };
const STOP = new Set(('a an the of at in on to and or by for with as is are was were be all every each it its '
  + 'their them this that than then so up out once again still only no not').split(' '));

function stem(word) {
  for (const suffix of ['ing', 'ed', 'es', 's']) {
    if (word.endsWith(suffix) && word.length - suffix.length >= 3 && !(suffix === 's' && word.endsWith('ss'))) return word.slice(0, -suffix.length);
  }
  return word;
}
const tokens = (text) => String(text || '').toLowerCase().replace(/,/g, '').match(/[a-z]+|\d+(?:\.\d+)?/g) || [];
const numberOf = (token) => (token in NUMBER_WORDS ? NUMBER_WORDS[token] : /^\d/.test(token) ? +token : null);

function counts(text) {
  const list = tokens(text);
  const out = [];
  list.forEach((token, at) => {
    const value = numberOf(token);
    if (value == null) return;
    const nouns = [];
    for (const word of list.slice(at + 1)) {
      if (numberOf(word) != null || STOP.has(word)) continue;
      nouns.push(stem(word));
      if (nouns.length === 2) break;
    }
    if (nouns.length) out.push(nouns);
  });
  return out;
}
const content = (text) => new Set(tokens(text).filter((w) => !STOP.has(w) && numberOf(w) == null).map(stem));

export function factClash(fact, other) {
  const theirs = counts(other);
  for (const nouns of counts(fact)) if (theirs.some((o) => o.some((n) => nouns.includes(n)))) return true;
  const mine = content(fact);
  if (!mine.size) return false;
  const shared = [...mine].filter((w) => content(other).has(w)).length;
  return shared / mine.size >= 0.75 && (shared >= 2 || mine.size === 1);
}

export function checkFacts(facts, title) {
  const kept = [];
  for (const fact of facts) {
    if (!fact || (title && factClash(fact, title)) || kept.some((k) => factClash(fact, k))) continue;
    kept.push(fact);
  }
  return kept.slice(0, 3);
}

// Whether a sentence (the outcome) only says again what one sentence of a text (the summary) says: nearly all of
// its words (two in three, small words left out, plurals as singulars) are in that one sentence. Returns that
// sentence's index, or -1.
const SENTENCES = /(?<=[.!?…])\s+/;
function stems(t) {
  return String(t || '').toLowerCase().replace(/[^a-z0-9 ]+/g, ' ').split(/\s+/).filter((w) => w && !STOP.has(w))
    .map((w) => (w.length > 3 && w.endsWith('s') && !w.endsWith('ss') ? w.slice(0, -1) : w));
}
function repeatOf(text, sentence) {
  const said = stems(sentence);
  if (!said.length) return -1;
  return String(text || '').split(SENTENCES).findIndex((part) => {
    const have = new Set(stems(part));
    return said.filter((w) => have.has(w)).length / said.length >= 2 / 3;
  });
}
export function repeats(text, sentence) { return repeatOf(text, sentence) >= 0; }

// The summary with the outcome after it, saying nothing twice: an outcome the summary already says is left out;
// one that says it with a number the summary's sentence lacks ("All 413 tests passed." after "Every test
// passed.") takes that sentence's place.
export function summaryText(summary, outcome) {
  summary = String(summary || '').trim(); outcome = String(outcome || '').trim();
  if (!outcome) return summary;
  const at = repeatOf(summary, outcome);
  if (at < 0) return [summary, outcome].filter(Boolean).join(' ');
  const parts = summary.split(SENTENCES);
  const digits = (t) => new Set(String(t).match(/\d[\d,.]*/g) || []);
  const theirs = digits(parts[at]);
  if (![...digits(outcome)].some((n) => !theirs.has(n))) return summary;
  parts.splice(at, 1);
  return [...parts, outcome].join(' ');
}

// ---- What the Summary tab says ------------------------------------------------------------------
// describer-v2's plain texts over the page's own, part by part. A step with only describer-v1 texts (or none):
// v1's summary is shown when it is plain; when it is full of technical words, the page's plain summary comes
// first and v1's follows it, so the describer's words stay on the Summary tab either way.
function plainOf(model, node, d, step, commands, title) {
  const base = derive(model, node, d, step, commands);
  const narr = model.narrOf(node);
  const p = narr && narr.p;
  let out;
  if (p) {
    out = {
      summary: p.summary || (narr.s && plainEnough(narr.s) ? narr.s : base.summary),
      // under the describer's own summary the page adds no general outcome or "why" of its own (the summary says
      // what came out), and a "why" that only says a sentence of the summary again is left out
      outcome: p.outcome || (p.summary ? '' : base.outcome),
      why: p.why && !(p.summary && repeats(p.summary, p.why)) ? p.why : (p.summary ? '' : base.why),
      // where Bello has its own record of the numbers (a batch, a test run, a review) the facts come from it
      facts: base.record || !(p.facts && p.facts.length) ? base.facts : p.facts, labels: p.commands || null, more: '', code: base.code || '',
    };
  } else if (narr && narr.s) {
    const plain = plainEnough(narr.s);
    out = { ...base, summary: plain || !base.summary ? narr.s : base.summary, more: plain || !base.summary ? '' : narr.s, labels: null };
  } else {
    out = { ...base, more: '', labels: null };
  }
  out.facts = checkFacts(out.facts || [], title);
  return out;
}

// ---- The view ----------------------------------------------------------------------------------
export function stepView(panel, node, d) {
  const model = panel.model;
  const step = panel.storyStep(node.id);
  const story = panel.handlers.story ? panel.handlers.story() : null;
  const commands = commandsOf(d, step, !!story && (story.ended || story.stopped));
  const title = panel.nodeTitle(node, d);
  const plain = plainOf(model, node, d, step, commands, title);
  if (plain.labels) plain.labels.forEach((label, i) => { if (commands[i] && label) { commands[i].label = label; commands[i].plain = ''; } });
  const stack = el('div', { class: 'stack node stepPanel' });
  const agent = model.agents.get(node.a);
  stack.appendChild(el('div', { class: 'panelHead' }, el('span', { class: 'headLine' },
    panel.head(agent ? model.agentLabel(agent) : (d.agentName || ''), agentColor(model, node.a), agent ? () => panel.handlers.onAgent(agent.id) : null),
    el('span', { class: 'kindLabel', text: [subagentOf(model, agent), d.kindLabel || ''].filter(Boolean).join(' · ') })), panel.closeButton()));
  stack.appendChild(el('h2', { class: 'ptitle', text: title }));
  stack.appendChild(metaLine(model, d, node));
  if (d.error) stack.appendChild(el('p', { class: 'partialNote', text: 'Could not load the details: ' + d.error }));
  stack.appendChild(tabs(summaryPart(plain), detailsPart(panel, node, d, step, commands)));
  stack.appendChild(neighbours(panel, step));
  return stack;
}

function metaLine(model, d, node) {
  const t0 = d.t0 != null ? d.t0 : node.t0;
  const t1 = d.t1 != null ? d.t1 : node.t1;
  const lasted = t0 != null && t1 != null && t1 - t0 >= 1;
  const meta = el('div', { class: 'pmeta spMeta' });
  if (t0 != null) meta.appendChild(el('span', { text: timeText(model, t0) + (lasted ? ' → ' + timeText(model, t1) : '') }));
  if (lasted) meta.appendChild(el('span', { text: dur(t1 - t0) }));
  // Progress and trouble are said; "done" is not (as the task panel's line).
  const status = d.statusText || (t1 == null && node.st === 'run' ? 'in progress' : 'done');
  if (status !== 'done' && status !== 'noted') meta.appendChild(el('span', { style: { color: d.statusColor ? (PILL[d.statusColor] || d.statusColor) : '#FFD08A' }, text: status }));
  return meta;
}

function summaryPart(plain) {
  const box = el('div', { class: 'spSummary', role: 'tabpanel' });
  // the outcome after the summary, saying nothing twice
  const text = summaryText(plain.summary, plain.outcome);
  if (text) box.appendChild(el('p', { class: 'spLead', text }));
  if (plain.why) box.appendChild(el('p', { class: 'spWhy', text: plain.why }));
  if (plain.code) box.appendChild(el('pre', { class: 'spCode', text: plain.code }));
  if (plain.more) box.appendChild(el('p', { class: 'spMore', text: plain.more }));
  if (plain.facts.length) {
    box.appendChild(el('div', { class: 'spChips' }, ...plain.facts.map((f) => el('span', { class: 'spChip' + (/fail|sent back/i.test(f) ? ' bad' : ''), text: f }))));
  }
  if (!box.childNodes.length) box.appendChild(el('p', { class: 'spWhy', text: 'Nothing more was recorded for this step. Its details are on the Details tab.' }));
  return box;
}

// Two tabs, Summary first. Switching shows one, hides the other; no animation.
function tabs(summary, details) {
  const wrap = el('div', { class: 'spTabs' });
  const bar = el('div', { class: 'spTabBar', role: 'tablist' });
  const pages = [summary, details];
  const buttons = ['Summary', 'Details'].map((name, i) => el('button', { type: 'button', class: 'spTab', role: 'tab',
    'data-tab': name.toLowerCase(), onclick: () => pick(i) }, name));
  function pick(i) {
    buttons.forEach((b, j) => { b.setAttribute('aria-selected', i === j ? 'true' : 'false'); b.tabIndex = i === j ? 0 : -1; });
    pages.forEach((page, j) => { page.hidden = i !== j; });
  }
  bar.addEventListener('keydown', (event) => {
    if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return;
    const i = buttons.indexOf(document.activeElement);
    if (i < 0) return;
    const j = (i + (event.key === 'ArrowRight' ? 1 : buttons.length - 1)) % buttons.length;
    pick(j);
    buttons[j].focus();
    event.preventDefault();
  });
  bar.append(...buttons);
  wrap.append(bar, summary, details);
  pick(0);
  return wrap;
}

// "log 751 B → 635 B" (the story step's distill) -> "751 B to 635 B".
function distillWords(text) {
  const m = /^log\s+(.+?)\s*→\s*(.+)$/.exec(String(text || ''));
  return m ? m[1] + ' to ' + m[2] : '';
}

// Everything technical: the Details tab.
function detailsPart(panel, node, d, step, commands) {
  const model = panel.model;
  const inner = el('div', { class: 'spDetails', role: 'tabpanel' });
  if (commands.length) {
    const list = el('ul', { class: 'spCmds' });
    for (const c of commands) {
      const raw = el('code', { class: 'spRaw', text: '$ ' + c.raw });
      const line = el('details', { class: 'spCmd' }, el('summary', null,
        el('span', { class: 'spCmdLabel', text: c.plain || c.label }),
        c.word ? el('span', { class: 'spCmdResult ' + (c.ok ? 'ok' : c.ok === false ? 'bad' : c.word === 'running' ? 'warn' : ''), text: c.word }) : '',
        c.note ? el('span', { class: 'spCmdNote', text: c.note }) : '',
        c.waited ? el('span', { class: 'spCmdNote warn', text: 'waited ' + secs(c.waited) + ' for a free slot' }) : ''),
      raw,
      c.row ? el('button', { type: 'button', class: 'spCmdOpen linkish', onclick: () => panel.handlers.onJump(c.row) }, 'Open this command\'s step') : '');
      // A batch member's own record holds its whole command line: read when the line is opened, once.
      if (c.row && panel.handlers.fetchNode) {
        line.addEventListener('toggle', async () => {
          if (!line.open || line.dataset.full) return;
          line.dataset.full = '1';
          try {
            const detail = await panel.handlers.fetchNode(c.row);
            const cmd = ((detail.blocks || []).find((b) => b.type === 'command') || {}).cmd;
            if (cmd) raw.textContent = '$ ' + cmd;
          } catch (_) { /* the short form stays */ }
        });
      }
      list.appendChild(el('li', null, line));
    }
    inner.appendChild(section(commands.length === 1 ? 'Command' : 'Commands (' + commands.length + ')', list));
  }
  const distilled = distillWords(step && step.row === node.id ? step.distill : '');
  if (distilled) {
    inner.appendChild(section('Shorter output', el('p', { class: 'spNote', text: 'Bello shortened the command\'s output before the agent read it: ' + distilled + '.' })));
  }
  // The story's other lists (a compression series, results that came together); a batch's list is the commands above.
  for (const view of panel.storyLists(node)) if (view.dataset.list !== 'batch') inner.appendChild(view);
  for (const b of d.blocks || []) {
    if (b.type === 'command' || b.type === 'links' || b.type === 'decision') continue;
    if (b.type === 'members' && (/ran|side by side/i.test(b.label || '') || (step && step.kind === 'batch'))) continue;
    if (b.type === 'bars' && /distiller/i.test(b.label || '')) {
      if (distilled) continue;
      inner.appendChild(section('Shorter output', el('p', { class: 'spNote', text: 'Bello shortened the command\'s output before the agent read it: '
        + num(b.a) + ' B to ' + num(b.b) + ' B.' })));
      continue;
    }
    if (b.type === 'bars' && /context/i.test(b.label || '')) {
      inner.appendChild(section('Memory made smaller', el('p', { class: 'spNote', text: 'Bello compressed the agent\'s memory (its context): '
        + num(b.a) + ' to ' + num(b.b) + ' tokens.' })));
      continue;
    }
    if (b.type === 'checklist' && /no need for context/i.test(b.label || '')) {
      inner.appendChild(section('Memory made smaller', el('ul', { class: 'spPlainList' }, ...(b.items || []).map((x) => el('li', {
        text: /skipped/.test(x.text) ? skippedText(x.text) : 'Bello compressed the reviewer\'s memory: ' + x.text })))));
      continue;
    }
    if (b.type === 'agent') {
      inner.appendChild(section('Agent', el('div', { class: 'grid2' },
        el('span', { class: 'gk', text: 'Model' }), el('span', { class: 'gv mono', text: b.model || 'not recorded' }),
        el('span', { class: 'gk', text: 'Effort' }), el('span', { class: 'gv', text: b.effort || 'not recorded' }),
        el('span', { class: 'gk', text: 'Memory in use' }), el('span', { class: 'gv mono', text: b.ctx != null ? num(b.ctx) + ' tokens' : 'not recorded' }))));
      continue;
    }
    if (b.type === 'kv' && b.items) {
      inner.appendChild(panel.block({ ...b, items: b.items.map(([k, v, mono]) => [k === 'Wake' ? 'Wake number' : k, v, mono]) }));
      continue;
    }
    const view = panel.block(b);
    if (view) inner.appendChild(view);
  }
  const decision = blockOf(d, 'decision');
  if (decision) inner.appendChild(panel.block(decision));
  if (d.text) {
    const block = panel.textBlock('Recorded text', node.ra ? model.named(d.text) : d.text);
    if (node.ra) block.dataset.role = 'named';
    inner.appendChild(block);
  }
  const narr = model.narrOf(node);
  const by = narr ? model.describedBy(narr) : '';
  const bello = (d && d.title) || node.t || '';
  const notes = [narr ? 'Described by ' + (by || 'a model') : 'Plain texts written by the page from the record', bello ? 'Bello\'s title: ' + bello : ''];
  inner.appendChild(el('div', { class: 'spSource' }, ...notes.filter(Boolean).map((t) => el('p', { text: t }))));
  return inner;
}

function section(label, body) {
  return el('div', { class: 'block' }, el('h3', { class: 'h3', text: label }), body);
}

// Previous and next step along the story (the map's own order), skipping memory compressions, review wake-ups
// and activity marks; each shows that step's plain title (the describer's, else the story's).
function neighbours(panel, step) {
  const story = panel.handlers.story ? panel.handlers.story() : null;
  const row = el('nav', { class: 'spNav', 'aria-label': 'Steps along the story' });
  if (!story || !step) return row;
  const list = story.steps.filter((s) => s.row && !['compress', 'wake', 'anchor', 'activity'].includes(s.kind));
  const at = list.findIndex((s) => s.id === step.id);
  if (at < 0) return row;
  const model = panel.model;
  const titleOf = (s) => { const n = model.node(s.row); const narr = n ? model.narrOf(n) : null; return (narr && narr.t) || s.title || (n ? model.title(n) : ''); };
  const button = (s, dir) => {
    const text = titleOf(s);
    return el('button', { type: 'button', class: 'spNavBtn btBtn ' + dir, title: text, 'data-dir': dir, onclick: () => panel.handlers.onJump(s.row) },
      el('span', { class: 'spNavDir', text: dir === 'prev' ? '← Previous' : 'Next →' }), el('span', { class: 'spNavTitle', text }));
  };
  row.append(at > 0 ? button(list[at - 1], 'prev') : el('span'), at < list.length - 1 ? button(list[at + 1], 'next') : el('span'));
  return row;
}
