// Markdown for the details panel: a small, safe subset rendered straight into DOM nodes.
//
// Run data is untrusted: an agent's message may hold HTML or script tags. Nothing here parses
// HTML. Every character that is not Markdown syntax ends up in a text node, the only attribute
// set is a fixed class name (and an <ol>'s start number), and a link shows its URL as text
// instead of becoming an <a>. Blocks, then inlines, are read in linear scans without
// backtracking regular expressions, so a 100 KB message renders at once.
//
// Blocks: # headings, paragraphs (a newline is a <br>), - * + and 1. 1) lists nested by
// indentation with [ ] / [x] tasks, ``` and ~~~ code fences, > quotes, --- *** ___ rules and
// GFM pipe tables. Inlines: `code`, **bold**, __bold__, *italic*, _italic_, ~~strike~~,
// [label](url), <https://autolinks> and backslash escapes. Anything unmatched stays literal.

const MAX_DEPTH = 16; // quotes and list items nested deeper than this read as plain text
const MAX_NEST = 24; // emphasis nested deeper than this keeps its text but not its tags

// ---- lines -------------------------------------------------------------------------------

function toLines(text) {
  return String(text == null ? '' : text).replace(/\r\n?/g, '\n').split('\n');
}

// Where a line's text starts after its spaces and tabs, and how many columns (tab stops of 4) that is.
function indentOf(line) {
  let col = 0, at = 0;
  for (; at < line.length; at++) {
    const c = line.charCodeAt(at);
    if (c === 32) col++;
    else if (c === 9) col += 4 - (col % 4);
    else break;
  }
  return { col, at, blank: at === line.length };
}

function isBlank(line) { return indentOf(line).blank; }

// The line without its first `cols` columns of indentation.
function stripCols(line, cols) {
  let col = 0, at = 0;
  while (at < line.length && col < cols) {
    const c = line.charCodeAt(at);
    if (c === 32) col++;
    else if (c === 9) {
      const next = col + 4 - (col % 4);
      if (next > cols) return ' '.repeat(next - cols) + line.slice(at + 1);
      col = next;
    } else break;
    at++;
  }
  return line.slice(at);
}

// ---- block starts --------------------------------------------------------------------------

// An opening code fence: three or more ` or ~, then an optional info string (its first word is the language).
function fenceOf(line) {
  const { col, at } = indentOf(line);
  const ch = line.charCodeAt(at);
  if (col > 3 || (ch !== 96 && ch !== 126)) return null;
  let end = at;
  while (line.charCodeAt(end) === ch) end++;
  if (end - at < 3) return null;
  const info = line.slice(end).trim();
  if (ch === 96 && info.includes('`')) return null;
  return { ch, len: end - at, indent: col, lang: info.split(/\s/, 1)[0] };
}

function closesFence(line, fence) {
  const { col, at } = indentOf(line);
  if (col > 3) return false;
  let end = at;
  while (line.charCodeAt(end) === fence.ch) end++;
  return end - at >= fence.len && line.slice(end).trim() === '';
}

// "# Title": one to six #, then a space or the end of the line. A closing run of # is dropped.
function headingOf(line) {
  const { col, at } = indentOf(line);
  if (col > 3) return null;
  let end = at;
  while (end - at < 7 && line.charCodeAt(end) === 35) end++;
  const level = end - at, next = line.charCodeAt(end);
  if (level < 1 || level > 6 || (end < line.length && next !== 32 && next !== 9)) return null;
  let text = line.slice(end).trim();
  let cut = text.length;
  while (cut > 0 && text.charCodeAt(cut - 1) === 35) cut--;
  if (cut === 0) text = '';
  else if (cut < text.length && (text[cut - 1] === ' ' || text[cut - 1] === '\t')) text = text.slice(0, cut).trimEnd();
  return { type: 'heading', level, text };
}

// Three or more of the same -, * or _ alone on a line (spaces between allowed). Under a
// paragraph line "---" is a rule too, never a heading underline.
function isRule(line) {
  const { col, at } = indentOf(line);
  const ch = line.charCodeAt(at);
  if (col > 3 || (ch !== 45 && ch !== 42 && ch !== 95)) return false;
  let count = 0;
  for (let i = at; i < line.length; i++) {
    const c = line.charCodeAt(i);
    if (c === ch) count++;
    else if (c !== 32 && c !== 9) return false;
  }
  return count >= 3;
}

// The text after a quote's ">" and one space, or null.
function quoteOf(line) {
  const { col, at } = indentOf(line);
  if (col > 3 || line.charCodeAt(at) !== 62) return null;
  const next = line.charCodeAt(at + 1);
  return line.slice(next === 32 || next === 9 ? at + 2 : at + 1);
}

// A list item: "-", "*" or "+", or one to nine digits and "." or ")", then a space or the end of
// the line. Lines indented to `width` (the column of the item's text) belong to the item.
function markerOf(line) {
  const { col, at } = indentOf(line);
  if (col > 3) return null;
  const c = line.charCodeAt(at);
  let end = at + 1, ordered = false, start = 1, key = c;
  if (c !== 45 && c !== 42 && c !== 43) {
    end = at;
    while (end - at < 10 && line.charCodeAt(end) >= 48 && line.charCodeAt(end) <= 57) end++;
    key = line.charCodeAt(end);
    if (end === at || end - at > 9 || (key !== 46 && key !== 41)) return null;
    ordered = true;
    start = parseInt(line.slice(at, end), 10);
    end++;
  }
  const after = line.charCodeAt(end);
  if (end < line.length && after !== 32 && after !== 9) return null;
  const markerEnd = col + (end - at);
  let k = end, textCol = markerEnd;
  for (; k < line.length; k++) {
    const s = line.charCodeAt(k);
    if (s === 32) textCol++;
    else if (s === 9) textCol += 4 - (textCol % 4);
    else break;
  }
  const empty = k === line.length;
  // An empty item, or text after more than four spaces, starts one column after the marker.
  const width = empty || textCol - markerEnd > 4 ? markerEnd + 1 : textCol;
  return { ordered, key, start, width, empty, text: line.slice(k) };
}

// A table row's cells, split at "|" but not "\|", without the outer pipes; null without any "|".
function cellsOf(line) {
  const s = line.trim(), cells = [];
  let cell = '', from = 0, pipes = 0, i = 0;
  if (s.charCodeAt(0) === 124) { from = i = 1; pipes = 1; }
  for (; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if (c === 92) {
      if (s.charCodeAt(i + 1) === 124) { cell += s.slice(from, i) + '|'; from = i + 2; }
      i++;
    } else if (c === 124) {
      cells.push((cell + s.slice(from, i)).trim());
      cell = '';
      from = i + 1;
      pipes++;
    }
  }
  if (!pipes) return null;
  if (from < s.length || cell) cells.push((cell + s.slice(from)).trim());
  return cells;
}

function isDelimiterCell(cell) {
  let a = 0, b = cell.length;
  if (cell.charCodeAt(0) === 58) a++;
  if (b > a && cell.charCodeAt(b - 1) === 58) b--;
  if (b <= a) return false;
  for (let i = a; i < b; i++) if (cell.charCodeAt(i) !== 45) return false;
  return true;
}

// The header cells when line i starts a table: a row with a "|", then a delimiter row
// ("| --- | :-: |") with as many cells. Otherwise null.
function tableAt(lines, i) {
  const head = lines[i], rule = lines[i + 1];
  if (rule === undefined || !rule.includes('|') || !rule.includes('-') || !head.includes('|')) return null;
  for (let k = 0; k < rule.length; k++) {
    const c = rule.charCodeAt(k);
    if (c !== 124 && c !== 58 && c !== 45 && c !== 32 && c !== 9) return null;
  }
  if (indentOf(head).col > 3) return null;
  const marks = cellsOf(rule), cells = cellsOf(head);
  if (!marks || !cells || !marks.length || cells.length !== marks.length || !marks.every(isDelimiterCell)) return null;
  return cells;
}

// Whether line i ends a paragraph: any block start, except list items that read as prose
// ("2. ..." or an empty "-").
function interrupts(lines, i, deep) {
  const line = lines[i];
  if (fenceOf(line) || headingOf(line) || isRule(line)) return true;
  if (!deep) {
    if (quoteOf(line) !== null) return true;
    const m = markerOf(line);
    if (m && !m.empty && (!m.ordered || m.start === 1)) return true;
  }
  return tableAt(lines, i) !== null;
}

// A line without the container's prefix may still continue the paragraph above it ("lazy").
function lazyAt(lines, i) {
  return !isBlank(lines[i]) && !interrupts(lines, i, false) && !markerOf(lines[i]);
}

// Follows the lines a quote or list item collects: does the last one leave a paragraph open?
function follow(state, line) {
  if (state.fence) {
    if (closesFence(line, state.fence)) state.fence = null;
    state.open = false;
    return;
  }
  state.fence = fenceOf(line);
  state.open = !state.fence && !isBlank(line) && !headingOf(line) && !isRule(line);
}

// ---- blocks --------------------------------------------------------------------------------

// Each parser below takes the lines and the index of its first line and returns [block, next index].
function codeAt(lines, i, fence) {
  const body = [];
  let j = i + 1;
  while (j < lines.length && !closesFence(lines[j], fence)) body.push(stripCols(lines[j++], fence.indent));
  // An unclosed fence runs to the end of its container.
  return [{ type: 'code', lang: fence.lang, text: body.join('\n') }, j < lines.length ? j + 1 : j];
}

function paragraphAt(lines, i, deep) {
  const parts = [lines[i].trim()];
  let j = i + 1;
  while (j < lines.length && !isBlank(lines[j]) && !interrupts(lines, j, deep)) parts.push(lines[j++].trim());
  return [{ type: 'para', text: parts.join('\n') }, j];
}

function quoteAt(lines, i, depth) {
  const inner = [], state = { fence: null, open: false };
  let j = i;
  while (j < lines.length) {
    const text = quoteOf(lines[j]);
    if (text !== null) {
      inner.push(text);
      follow(state, text);
    } else if (state.open && lazyAt(lines, j)) {
      inner.push(lines[j]); // a lazy line keeps the paragraph open
    } else break;
    j++;
  }
  return [{ type: 'quote', blocks: parseBlocks(inner, depth + 1) }, j];
}

function sameList(m, first) { return !!m && m.ordered === first.ordered && m.key === first.key; }

function listAt(lines, i, depth) {
  const first = markerOf(lines[i]);
  const list = { type: 'list', ordered: first.ordered, start: first.start, loose: false, items: [] };
  let j = i;
  for (;;) {
    const m = markerOf(lines[j]);
    let text = m.text, task = '';
    if (/^\[[ xX]\](?:[ \t]|$)/.test(text)) {
      task = text[1] === ' ' ? '☐ ' : '☑ ';
      text = text.slice(3);
    }
    const inner = [text], state = { fence: null, open: false };
    follow(state, text);
    let last = j;
    for (j++; j < lines.length; j++) {
      const line = lines[j];
      if (isBlank(line)) {
        inner.push('');
        follow(state, '');
      } else if (indentOf(line).col >= m.width) {
        const own = stripCols(line, m.width);
        inner.push(own);
        follow(state, own);
        last = j;
      } else if (state.open && lazyAt(lines, j)) {
        inner.push(line); // a lazy line keeps the paragraph open
        last = j;
      } else break;
    }
    // Blank lines after the item's last text belong to whatever comes next.
    inner.length -= j - 1 - last;
    j = last + 1;
    const blocks = parseBlocks(inner, depth + 1);
    if (blocks.some((block) => block.gap)) list.loose = true;
    list.items.push({ task, blocks });
    let k = j;
    while (k < lines.length && isBlank(lines[k])) k++;
    if (k >= lines.length || isRule(lines[k]) || !sameList(markerOf(lines[k]), first)) return [list, j];
    if (k > j) list.loose = true;
    j = k;
  }
}

function tableRows(lines, i, head, deep) {
  const rows = [];
  let j = i + 2;
  for (; j < lines.length && !isBlank(lines[j]) && !interrupts(lines, j, deep); j++) {
    const cells = cellsOf(lines[j]);
    if (!cells) break; // a line without a pipe ends the table
    while (cells.length < head.length) cells.push('');
    cells.length = head.length;
    rows.push(cells);
  }
  return [{ type: 'table', head, rows }, j];
}

// The blocks of some lines. `gap` marks a block that follows a blank line (a loose list).
function parseBlocks(lines, depth) {
  const blocks = [], deep = depth >= MAX_DEPTH;
  let i = 0, gap = false;
  while (i < lines.length) {
    const line = lines[i];
    if (isBlank(line)) { gap = true; i++; continue; }
    let block, next = i + 1, fence, heading, cells;
    if ((fence = fenceOf(line))) [block, next] = codeAt(lines, i, fence);
    else if ((heading = headingOf(line))) block = heading;
    else if (isRule(line)) block = { type: 'hr' };
    else if (!deep && quoteOf(line) !== null) [block, next] = quoteAt(lines, i, depth);
    else if (!deep && markerOf(line)) [block, next] = listAt(lines, i, depth);
    else if ((cells = tableAt(lines, i))) [block, next] = tableRows(lines, i, cells, deep);
    else [block, next] = paragraphAt(lines, i, deep);
    block.gap = gap && blocks.length > 0;
    blocks.push(block);
    gap = false;
    i = next;
  }
  return blocks;
}

// ---- inlines -------------------------------------------------------------------------------

// Inline nodes: {k: kind, s: text, n: how many characters of a delimiter run are left (-1 for
// other text), url, first/last: children, prev/next: siblings}. Siblings are doubly linked, so
// emphasis wraps the run between two delimiters in constant time.
function inode(k, s) { return { k, s, n: -1, url: '', first: null, last: null, prev: null, next: null }; }

const isAsciiPunct = (c) => (c >= 33 && c <= 47) || (c >= 58 && c <= 64) || (c >= 91 && c <= 96) || (c >= 123 && c <= 126);
const SPACE = /^\s$/u;
const PUNCT = /^[\p{P}\p{S}]$/u;
const ESCAPED = /\\([!-/:-@[-`{-~])/g;
const SCHEMES = new Set(['http', 'https', 'ftp', 'ftps', 'sftp', 'file', 'mailto']);
const WRAPS = { em: ['em', ''], strong: ['strong', ''], del: ['del', 'mdDel'] };

// The characters around a delimiter run decide what it can do; the text's edges count as space.
function charBefore(src, i) {
  if (i <= 0) return '';
  const low = src.charCodeAt(i - 1), high = src.charCodeAt(i - 2);
  return low >= 0xDC00 && low <= 0xDFFF && high >= 0xD800 && high <= 0xDBFF ? src.slice(i - 2, i) : src[i - 1];
}
function charAfter(src, i) { return i < src.length ? String.fromCodePoint(src.codePointAt(i)) : ''; }
const isSpace = (ch) => !ch || SPACE.test(ch);
const isPunct = (ch) => !!ch && PUNCT.test(ch);

// Where the next run of exactly `len` backticks starts at or after `from`, or -1. The runs are
// listed once per text and each length keeps a cursor that only moves forward.
function closingRun(runs, src, len, from) {
  if (!runs.at) {
    runs.at = new Map();
    runs.next = new Map();
    for (let i = src.indexOf('`'); i !== -1; i = src.indexOf('`', i)) {
      const start = i;
      while (src.charCodeAt(i) === 96) i++;
      const list = runs.at.get(i - start);
      if (list) list.push(start); else runs.at.set(i - start, [start]);
    }
  }
  const list = runs.at.get(len);
  if (!list) return -1;
  let k = runs.next.get(len) || 0;
  while (k < list.length && list[k] < from) k++;
  runs.next.set(len, k);
  return k < list.length ? list[k] : -1;
}

// Code span text: line breaks read as spaces; one space on each side is padding when both are there.
function codeText(s) {
  s = s.replace(/\n/g, ' ');
  return s.length > 2 && s[0] === ' ' && s[s.length - 1] === ' ' && /[^ ]/.test(s) ? s.slice(1, -1) : s;
}

// The ">" that closes an autolink such as <https://example.com>, or -1.
function autolinkEnd(src, i) {
  let k = i + 1;
  while (k - i <= 6 && (src.charCodeAt(k) | 32) >= 97 && (src.charCodeAt(k) | 32) <= 122) k++;
  if (src.charCodeAt(k) !== 58 || !SCHEMES.has(src.slice(i + 1, k).toLowerCase())) return -1;
  const start = ++k;
  for (; k < src.length; k++) {
    const c = src.charCodeAt(k);
    if (c === 62) return k > start ? k : -1;
    if (c <= 32 || c === 60 || c === 127) return -1;
  }
  return -1;
}

// "(url)" right after a link label: a URL without spaces, or <one in angle brackets>, then ")".
// Neither form may hold an unescaped "[" or "]": a failed attempt then stops at the next bracket,
// so many of them cannot add up to quadratic time. Titles are not supported.
function destination(src, p) {
  let k = p + 1, url;
  while (src.charCodeAt(k) === 32 || src.charCodeAt(k) === 9) k++;
  if (src.charCodeAt(k) === 60) {
    const start = k + 1;
    for (k = start; k < src.length; k++) {
      const c = src.charCodeAt(k);
      if (c === 92 && isAsciiPunct(src.charCodeAt(k + 1))) k++;
      else if (c === 62) break;
      else if (c === 10 || c === 60 || c === 91 || c === 93) return null;
    }
    if (k >= src.length) return null;
    url = src.slice(start, k++);
  } else {
    const start = k;
    let depth = 0;
    for (; k < src.length; k++) {
      const c = src.charCodeAt(k);
      if (c === 92 && isAsciiPunct(src.charCodeAt(k + 1))) k++;
      else if (c <= 32 || c === 127) break;
      else if (c === 91 || c === 93) return null;
      else if (c === 40) depth++;
      else if (c === 41) { if (!depth) break; depth--; }
    }
    if (depth) return null;
    url = src.slice(start, k);
  }
  while (src.charCodeAt(k) === 32 || src.charCodeAt(k) === 9) k++;
  return src.charCodeAt(k) === 41 ? { url: url.replace(ESCAPED, '$1'), end: k + 1 } : null;
}

function unlink(root, node) {
  if (node.prev) node.prev.next = node.next; else root.first = node.next;
  if (node.next) node.next.prev = node.prev; else root.last = node.prev;
}

// Moves the nodes between a and b into a new node of kind k, which takes their place.
function wrap(a, b, k) {
  const box = inode(k, '');
  if (a.next !== b) {
    box.first = a.next;
    box.last = b.prev;
    box.first.prev = null;
    box.last.next = null;
  }
  a.next = box;
  box.prev = a;
  box.next = b;
  b.prev = box;
}

function dropDelim(st, d) {
  if (d.prev) d.prev.next = d.next;
  if (d.next) d.next.prev = d.prev; else st.delims = d.prev;
}

function matches(opener, closer) {
  if (opener.ch !== closer.ch || !opener.canOpen) return false;
  // CommonMark's rule of 3: in *foo**bar* the ** neither closes the * nor opens anything.
  return closer.ch === 126 || !(opener.canClose || closer.canOpen) || (opener.orig + closer.orig) % 3 !== 0 ||
    (opener.orig % 3 === 0 && closer.orig % 3 === 0);
}

// CommonMark's "process emphasis" for the delimiters above `bottom`: each closer pairs with the
// nearest matching opener and what lies between becomes em, strong or del; the rest stays text.
// `floors` remembers per kind of closer where the search for an opener can stop, so it is linear.
function emphasis(st, bottom) {
  let closer = st.delims;
  if (closer === bottom) return;
  while (closer.prev && closer.prev !== bottom) closer = closer.prev;
  const base = bottom ? bottom.id : 0, floors = new Map();
  while (closer) {
    if (!closer.canClose) { closer = closer.next; continue; }
    const kind = closer.ch * 8 + (closer.canOpen ? 4 : 0) + (closer.orig % 3);
    const floor = floors.has(kind) ? floors.get(kind) : base;
    let opener = closer.prev;
    while (opener && opener.id > floor && !matches(opener, closer)) opener = opener.prev;
    if (!opener || opener.id <= floor) {
      floors.set(kind, closer.prev ? closer.prev.id : base);
      const next = closer.next;
      if (!closer.canOpen) dropDelim(st, closer);
      closer = next;
      continue;
    }
    const a = opener.node, b = closer.node;
    const use = closer.ch === 126 || (a.n >= 2 && b.n >= 2) ? 2 : 1;
    a.n -= use;
    b.n -= use;
    wrap(a, b, closer.ch === 126 ? 'del' : use === 2 ? 'strong' : 'em');
    st.marked = true;
    opener.next = closer; // the delimiters in between are used up
    closer.prev = opener;
    if (!a.n) { unlink(st.root, a); dropDelim(st, opener); }
    if (!b.n) {
      const next = closer.next;
      unlink(st.root, b);
      dropDelim(st, closer);
      closer = next;
    }
  }
  while (st.delims !== bottom) dropDelim(st, st.delims);
}

// One paragraph, heading or table cell as inline nodes, read left to right: escapes, code spans
// and autolinks at once, emphasis and links with CommonMark's delimiter and bracket stacks.
// `marked` says whether any syntax was found.
function parseInline(src) {
  const st = { root: inode('root', ''), delims: null, marked: false };
  const runs = { at: null, next: null };
  let brackets = null, seq = 0, linkFloor = 0, ids = 0, i = 0, from = 0;
  const add = (k, s) => {
    const node = inode(k, s), root = st.root;
    node.prev = root.last;
    if (root.last) root.last.next = node; else root.first = node;
    root.last = node;
    return node;
  };
  const flush = (to) => { if (to > from) add('text', src.slice(from, to)); };
  while (i < src.length) {
    const c = src.charCodeAt(i);
    if (c === 92) { // a backslash before punctuation makes it plain text
      if (isAsciiPunct(src.charCodeAt(i + 1))) {
        flush(i);
        add('text', src[i + 1]);
        st.marked = true;
        i += 2;
        from = i;
      } else i++;
    } else if (c === 96) { // `code`, closed by a run of as many backticks
      let end = i + 1;
      while (src.charCodeAt(end) === 96) end++;
      const len = end - i, close = closingRun(runs, src, len, end);
      if (close < 0) { i = end; continue; }
      flush(i);
      add('code', codeText(src.slice(end, close)));
      st.marked = true;
      i = from = close + len;
    } else if (c === 42 || c === 95 || c === 126) { // * _ ~
      let end = i + 1;
      while (src.charCodeAt(end) === c) end++;
      if (c === 126 && end - i !== 2) { i = end; continue; } // only ~~ strikes through
      const before = charBefore(src, i), after = charAfter(src, end);
      const spaceBefore = isSpace(before), spaceAfter = isSpace(after);
      const punctBefore = isPunct(before), punctAfter = isPunct(after);
      const left = !spaceAfter && (!punctAfter || spaceBefore || punctBefore);
      const right = !spaceBefore && (!punctBefore || spaceAfter || punctAfter);
      // An "_" inside a word neither opens nor closes, so snake_case_names stay as they are.
      const canOpen = c === 95 ? left && (!right || punctBefore) : left;
      const canClose = c === 95 ? right && (!left || punctAfter) : right;
      if (!canOpen && !canClose) { i = end; continue; }
      flush(i);
      const d = { ch: c, orig: end - i, canOpen, canClose, node: add('text', src.slice(i, end)), prev: st.delims,
        next: null, id: ++ids };
      d.node.n = end - i;
      if (st.delims) st.delims.next = d;
      st.delims = d;
      i = from = end;
    } else if (c === 91) { // [ may open a link label
      flush(i);
      brackets = { node: add('text', '['), prev: brackets, seq: ++seq, bottom: st.delims };
      i = from = i + 1;
    } else if (c === 93) { // ] may close one: [label](url)
      const open = brackets;
      if (open) brackets = open.prev;
      // After a link, the brackets opened before it are inactive: links do not nest.
      const dest = open && open.seq >= linkFloor && src.charCodeAt(i + 1) === 40 ? destination(src, i + 1) : null;
      if (!dest) { i++; continue; }
      flush(i);
      emphasis(st, open.bottom);
      const link = inode('link', ''), root = st.root;
      link.url = dest.url;
      link.first = open.node.next;
      if (link.first) { link.first.prev = null; link.last = root.last; }
      link.prev = open.node.prev;
      if (link.prev) link.prev.next = link; else root.first = link;
      root.last = link;
      st.marked = true;
      linkFloor = open.seq;
      i = from = dest.end;
    } else if (c === 60) { // <https://…>
      const end = autolinkEnd(src, i);
      if (end < 0) { i++; continue; }
      flush(i);
      add('auto', src.slice(i + 1, end));
      st.marked = true;
      i = from = end + 1;
    } else i++;
  }
  flush(src.length);
  emphasis(st, null);
  return st;
}

// ---- rendering -------------------------------------------------------------------------------

function make(tag, cls) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  return node;
}

// Text with its line breaks as <br>.
function appendText(parent, text) {
  let at = 0;
  for (let nl = text.indexOf('\n'); nl !== -1; nl = text.indexOf('\n', at)) {
    if (nl > at) parent.appendChild(document.createTextNode(text.slice(at, nl)));
    parent.appendChild(document.createElement('br'));
    at = nl + 1;
  }
  if (at < text.length) parent.appendChild(document.createTextNode(text.slice(at)));
}

// A link shows its label, then its URL in parentheses when that says more than the label.
function finishLink(label, url, parent) {
  const shown = label.textContent;
  if (!shown) label.textContent = url;
  else if (url && url !== shown) parent.appendChild(make('span', 'mdUrl')).textContent = ' (' + url + ')';
}

// Appends the inline Markdown `src` to `into`. Iterative, so deep nesting cannot overflow the stack.
function renderInline(src, into) {
  const stack = [];
  let node = parseInline(src).root.first, parent = into, depth = 0, text = '';
  for (;;) {
    if (node && node.k === 'text') {
      text += node.n < 0 ? node.s : node.s.slice(0, node.n);
      node = node.next;
      continue;
    }
    if (text) { appendText(parent, text); text = ''; }
    if (!node) {
      const frame = stack.pop();
      if (!frame) return;
      if (frame.url !== null) finishLink(parent, frame.url, frame.parent);
      ({ node, parent, depth } = frame);
      continue;
    }
    if (node.k === 'code' || node.k === 'auto') {
      parent.appendChild(node.k === 'code' ? make('code', 'mdCode') : make('span', 'mdLink')).textContent = node.s;
      node = node.next;
      continue;
    }
    let box = parent;
    if (node.k === 'link') box = parent.appendChild(make('span', 'mdLink'));
    else if (depth < MAX_NEST) box = parent.appendChild(make(WRAPS[node.k][0], WRAPS[node.k][1]));
    stack.push({ node: node.next, parent, depth, url: node.k === 'link' ? node.url : null });
    parent = box;
    depth++;
    node = node.first;
  }
}

const HEADINGS = [['h4', 'mdH1'], ['h5', 'mdH2'], ['h6', 'mdH3']];

function renderList(list, into) {
  const box = into.appendChild(make(list.ordered ? 'ol' : 'ul', list.ordered ? 'mdOl' : 'mdUl'));
  if (list.ordered && list.start !== 1) box.start = list.start;
  for (const item of list.items) {
    const li = box.appendChild(make('li', 'mdLi'));
    let blocks = item.blocks, at = li;
    if (item.task) {
      // The checkbox sits at the start of the item's first paragraph.
      if (list.loose && blocks.length && blocks[0].type === 'para') at = li.appendChild(make('p', 'mdP'));
      at.appendChild(make('span', 'mdTask')).textContent = item.task;
      if (at !== li) {
        renderInline(blocks[0].text, at);
        blocks = blocks.slice(1);
      }
    }
    renderBlocks(blocks, li, !list.loose);
  }
}

function renderTable(table, into) {
  const box = into.appendChild(make('table', 'mdTable'));
  const row = (cells, tag, parent) => {
    const tr = parent.appendChild(make('tr', ''));
    for (const cell of cells) renderInline(cell, tr.appendChild(make(tag, '')));
  };
  row(table.head, 'th', box.appendChild(make('thead', '')));
  if (table.rows.length) {
    const body = box.appendChild(make('tbody', ''));
    for (const cells of table.rows) row(cells, 'td', body);
  }
}

// A tight list item holds its paragraphs' text without <p>.
function renderBlocks(blocks, into, tight) {
  for (const block of blocks) {
    if (block.type === 'para') {
      renderInline(block.text, tight ? into : into.appendChild(make('p', 'mdP')));
    } else if (block.type === 'heading') {
      const [tag, cls] = HEADINGS[Math.min(block.level, 3) - 1];
      renderInline(block.text, into.appendChild(make(tag, cls)));
    } else if (block.type === 'code') {
      const pre = into.appendChild(make('pre', 'mdPre'));
      if (block.lang) pre.appendChild(make('span', 'mdLang')).textContent = block.lang;
      pre.appendChild(make('code', '')).textContent = block.text;
    } else if (block.type === 'quote') {
      renderBlocks(block.blocks, into.appendChild(make('blockquote', 'mdQuote')), false);
    } else if (block.type === 'hr') {
      into.appendChild(make('hr', 'mdHr'));
    } else if (block.type === 'list') {
      renderList(block, into);
    } else if (block.type === 'table') {
      renderTable(block, into);
    }
  }
}

// ---- API -------------------------------------------------------------------------------------

// `text` rendered as Markdown, in a DocumentFragment.
export function renderMarkdown(text) {
  const out = document.createDocumentFragment();
  renderBlocks(parseBlocks(toLines(text), 0), out, false);
  return out;
}

// Whether the rendering differs from the text shown as plain paragraphs: any block or inline
// syntax at all (the panel then offers its "Raw text" toggle).
export function hasMarkup(text) {
  return parseBlocks(toLines(text), 0).some((block) => block.type !== 'para' || parseInline(block.text).marked);
}
