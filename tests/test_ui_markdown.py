"""The details panel's Markdown renderer (``supervisor/ui/static/markdown.js``) in a real headless browser.

The tests serve a scripted run with the real engine and server, open the run-map page in Chrome or
Chromium over the DevTools protocol, import the module the way the page does and render Markdown into
detached elements. They read the result back (``innerHTML`` is only ever read here; the module itself
never writes HTML). Any JavaScript exception, console error or CSP violation fails the test. Without
an installed Chrome, Chromium or Edge, or when it cannot start, the tests are skipped
(``BELLO_TEST_CHROME`` points at a browser explicitly).
"""
from __future__ import annotations

import contextlib
import json
import re
import socket
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from supervisor.ui.engine import Engine
from supervisor.ui.safe_files import RunFiles
from supervisor.ui.server import MapServer
from supervisor.ui.sources import ReplayReader
from tests.support.browser import Browser, BrowserUnavailable, find_browser
from tests.support.scripted_runs import write

CHROME = find_browser()
pytestmark = pytest.mark.skipif(CHROME is None, reason="no Chrome, Chromium or Edge installed")

MODULE = Path(__file__).resolve().parents[1] / "supervisor" / "ui" / "static" / "markdown.js"
IMPORT = "import('/static/markdown.js')"
# The only elements the renderer may create.
ALLOWED_TAGS = {"h4", "h5", "h6", "p", "br", "ul", "ol", "li", "pre", "code", "span", "blockquote", "hr", "table",
                "thead", "tbody", "tr", "th", "td", "strong", "em", "del"}


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    assert CHROME is not None
    with contextlib.ExitStack() as stack:
        try:
            instance = stack.enter_context(Browser(CHROME))
        except BrowserUnavailable as exc:
            pytest.skip(f"the browser {CHROME} could not start: {exc}")
        yield instance


@contextlib.contextmanager
def serving(project: Path, sample: bool) -> Iterator[str]:
    files = RunFiles.for_project(project)
    engine = Engine(files, replay=ReplayReader(files, speed=0), poll_seconds=0.05, sample_layout=sample)
    engine.start()
    server = MapServer(engine, port=0)
    server.start()
    try:
        yield server.url
    finally:
        done = threading.Event()

        def nudge() -> None:  # wake each listener's 0.25 s poll at once
            while not done.wait(0.01):
                for address in server.addresses:
                    host, _, port = address.rpartition(":")
                    with contextlib.suppress(OSError):
                        socket.create_connection((host, int(port)), timeout=0.2).close()

        threading.Thread(target=nudge, daemon=True).start()
        try:
            server.stop()
        finally:
            done.set()
            engine.stop()


@pytest.fixture(scope="module")
def served(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    project, sample = write("activity-story", tmp_path_factory.mktemp("markdown"))
    with serving(project, sample) as url:
        yield url


@pytest.fixture
def page(browser: Browser, served: str) -> Iterator[Browser]:
    """The run-map page, loaded afresh, with the module importable; no page errors by the end of the test."""

    # From a blank page the launch link is a real navigation, not a jump within the page it opened before.
    browser.goto("about:blank")
    browser.wait_for("location.href === 'about:blank'", message="a blank page")
    browser.pump()
    browser.errors.clear()
    browser.goto(served)
    browser.wait_for("location.protocol === 'http:' && document.readyState === 'complete'", timeout=15,
                     message="the run-map page")
    browser.wait_for(f"{IMPORT}.then((m) => typeof m.renderMarkdown === 'function' && typeof m.hasMarkup === 'function')",
                     message="the Markdown module")
    yield browser
    browser.pump()
    assert browser.errors == [], "the page reported errors"


RENDER = """(async (texts) => {
    const m = await %s;
    return texts.map((text) => {
        const box = document.createElement('div');
        const out = m.renderMarkdown(text);
        const fragment = out instanceof DocumentFragment;
        box.appendChild(out);
        return {html: box.innerHTML, text: box.textContent, markup: m.hasMarkup(text), fragment,
                starts: [...box.querySelectorAll('ol')].map((ol) => ol.start)};
    });
})(%s)"""


def render(page: Browser, *texts: str) -> list[dict[str, Any]]:
    results = page.eval(RENDER % (IMPORT, json.dumps(list(texts))))
    assert all(result["fragment"] for result in results), "renderMarkdown returns a DocumentFragment"
    return results


def html(page: Browser, text: str) -> str:
    return render(page, text)[0]["html"]


def p(inner: str) -> str:
    return f'<p class="mdP">{inner}</p>'


def ul(*items: str) -> str:
    return '<ul class="mdUl">' + "".join(f'<li class="mdLi">{item}</li>' for item in items) + "</ul>"


# --------------------------------------------------------------------------------------------- blocks

def test_headings_and_paragraphs_with_line_breaks(page: Browser) -> None:
    assert html(page, "# One\n## Two\n### Three\n#### Four\n###### Six\n## Closed ##") == (
        '<h4 class="mdH1">One</h4><h5 class="mdH2">Two</h5><h6 class="mdH3">Three</h6>'
        '<h6 class="mdH3">Four</h6><h6 class="mdH3">Six</h6><h5 class="mdH2">Closed</h5>')
    # Seven #, or no space after the #, is no heading; a heading needs no blank line around it.
    assert html(page, "####### Seven\n#hashtag and #42") == p("####### Seven<br>#hashtag and #42")
    assert html(page, "Intro line\n## Title with *style*\nbody") == (
        p("Intro line") + '<h5 class="mdH2">Title with <em>style</em></h5>' + p("body"))
    # A single newline inside a paragraph is a line break; blank lines separate paragraphs.
    assert html(page, "First line\nsecond line   \n\n\n  New  paragraph  ") == (
        p("First line<br>second line") + p("New  paragraph"))
    empty = render(page, "", "\n\n  \n")
    assert [result["html"] for result in empty] == ["", ""]
    assert page.eval(f"{IMPORT}.then((m) => m.renderMarkdown(null).childNodes.length + ':' + m.hasMarkup(undefined))") == "0:false"


def test_lists_nest_by_indentation_and_ordered_lists_keep_their_start(page: Browser) -> None:
    assert html(page, "- one\n- two\n  - two a\n  - two b\n    - deep\n      continued\n- three") == ul(
        "one", "two" + ul("two a", "two b" + ul("deep<br>continued")), "three")
    # Four-space indentation nests too, and an ordered list holds a bullet list.
    assert html(page, "1. Step\n    - detail\n    - more\n2. Next") == (
        '<ol class="mdOl"><li class="mdLi">Step' + ul("detail", "more") + '</li><li class="mdLi">Next</li></ol>')
    numbered = render(page, "3. three\n4. four", "1) a\n2) b", "0. zero")
    assert numbered[0]["html"] == '<ol class="mdOl" start="3"><li class="mdLi">three</li><li class="mdLi">four</li></ol>'
    assert numbered[1]["html"] == '<ol class="mdOl"><li class="mdLi">a</li><li class="mdLi">b</li></ol>'
    assert [result["starts"] for result in numbered] == [[3], [1], [0]]
    # *, + and - all make bullets; a different bullet starts a new list.
    assert html(page, "* a\n* b\n+ c") == ul("a", "b") + ul("c")
    # A list can follow a paragraph line directly; "2." inside a paragraph stays prose.
    assert html(page, "Changes:\n- added\n- fixed\n\nThe year was\n2026. Then more") == (
        p("Changes:") + ul("added", "fixed") + p("The year was<br>2026. Then more"))
    # A wrapped line without indentation still belongs to its item.
    assert html(page, "- wraps\nhere\n- next") == ul("wraps<br>here", "next")
    # A list item holds other blocks indented under it.
    assert html(page, "- item\n  > quoted\n\n  ```\n  code\n  ```") == (
        '<ul class="mdUl"><li class="mdLi"><p class="mdP">item</p><blockquote class="mdQuote">' + p("quoted") +
        '</blockquote><pre class="mdPre"><code>code</code></pre></li></ul>')


def test_task_lists_and_loose_lists(page: Browser) -> None:
    assert html(page, "- [ ] todo\n- [x] done\n- [X] also done\n- [y] not a task\n- [ ]") == ul(
        '<span class="mdTask">☐ </span>todo', '<span class="mdTask">☑ </span>done',
        '<span class="mdTask">☑ </span>also done', "[y] not a task", '<span class="mdTask">☐ </span>')
    # Blank lines between items or inside one make the list loose: its text sits in paragraphs.
    assert html(page, "- a\n\n- b\n\n  more b") == ul(p("a"), p("b") + p("more b"))
    assert html(page, "1. [x] shipped\n\n2. [ ] next") == (
        '<ol class="mdOl"><li class="mdLi"><p class="mdP"><span class="mdTask">☑ </span>shipped</p></li>'
        '<li class="mdLi"><p class="mdP"><span class="mdTask">☐ </span>next</p></li></ol>')


def test_fenced_code_with_and_without_a_language_and_unterminated(page: Browser) -> None:
    assert html(page, 'Run:\n```python\nprint("<b>")\n  x = 1  # **not bold**\n```\nafter') == (
        p("Run:") + '<pre class="mdPre"><span class="mdLang">python</span><code>print("&lt;b&gt;")\n'
        "  x = 1  # **not bold**</code></pre>" + p("after"))
    assert html(page, "~~~\nplain *text* and `ticks`\n\n- no list\n~~~") == (
        '<pre class="mdPre"><code>plain *text* and `ticks`\n\n- no list</code></pre>')
    # A longer fence holds shorter ones; the fence's indentation is taken off its lines.
    assert html(page, "````md\n```\ninner\n```\n````") == (
        '<pre class="mdPre"><span class="mdLang">md</span><code>```\ninner\n```</code></pre>')
    assert html(page, "  ```\n  indented\n    more\n  ```") == '<pre class="mdPre"><code>indented\n  more</code></pre>'
    # An unterminated fence runs to the end.
    assert html(page, "text\n```js\nopen\n\n# not a heading") == (
        p("text") + '<pre class="mdPre"><span class="mdLang">js</span><code>open\n\n# not a heading</code></pre>')


def test_quotes_and_rules(page: Browser) -> None:
    assert html(page, "> quoted *text*\n> > nested\n\nafter") == (
        '<blockquote class="mdQuote">' + p("quoted <em>text</em>") + '<blockquote class="mdQuote">' + p("nested") +
        "</blockquote></blockquote>" + p("after"))
    assert html(page, "> - a\n> - b\n>\n> lazy\ncontinued") == (
        '<blockquote class="mdQuote">' + ul("a", "b") + p("lazy<br>continued") + "</blockquote>")
    # "---" under a paragraph line is a rule after it, not a heading.
    assert html(page, "Para\n---\nafter\n\n***\n___\n- - -\n===") == (
        p("Para") + '<hr class="mdHr">' + p("after") + '<hr class="mdHr"><hr class="mdHr"><hr class="mdHr">' + p("==="))


def test_tables(page: Browser) -> None:
    assert html(page, "| Name | Value |\n| :--- | ---: |\n| `a\\|b` | **bold** |\n| x \\| y |\n| 1 | 2 | 3 |\n\nafter") == (
        '<table class="mdTable"><thead><tr><th>Name</th><th>Value</th></tr></thead><tbody>'
        '<tr><td><code class="mdCode">a|b</code></td><td><strong>bold</strong></td></tr>'
        "<tr><td>x | y</td><td></td></tr><tr><td>1</td><td>2</td></tr></tbody></table>" + p("after"))
    # Outer pipes are optional; a table may follow a paragraph line and ends at a line without a pipe.
    assert html(page, "Results:\na | b\n--|:-:\n1 | [x](u)\nplain after") == (
        p("Results:") + '<table class="mdTable"><thead><tr><th>a</th><th>b</th></tr></thead><tbody><tr><td>1</td>'
        '<td><span class="mdLink">x</span><span class="mdUrl"> (u)</span></td></tr></tbody></table>' + p("plain after"))
    # A header without body rows; a delimiter row that does not match the header is no table.
    assert html(page, "| only |\n|---|") == '<table class="mdTable"><thead><tr><th>only</th></tr></thead></table>'
    assert html(page, "| a | b |\n|---|") == p("| a | b |<br>|---|")


# --------------------------------------------------------------------------------------------- inlines

def test_inline_code_bold_italic_and_strikethrough(page: Browser) -> None:
    assert html(page, "Use `code` and **bold**, __also__, *it*, _it_ and ~~gone~~.") == p(
        'Use <code class="mdCode">code</code> and <strong>bold</strong>, <strong>also</strong>, <em>it</em>, '
        '<em>it</em> and <del class="mdDel">gone</del>.')
    assert html(page, "***both*** and **bold *nested* text** and *a **b** c*") == p(
        "<em><strong>both</strong></em> and <strong>bold <em>nested</em> text</strong> and <em>a <strong>b</strong> c</em>")
    # Backtick runs of any length; the matching length closes and the content is literal.
    assert html(page, "``a ` b`` and ` `` ` and `**not bold** <i>` and `not closed") == p(
        '<code class="mdCode">a ` b</code> and <code class="mdCode">``</code> and '
        '<code class="mdCode">**not bold** &lt;i&gt;</code> and `not closed')
    # Unmatched markers stay literal; a single ~ is no strikethrough.
    assert html(page, "**unclosed and *open, ~approx~ ~100 KB, ~~~three~~~") == p(
        "**unclosed and *open, ~approx~ ~100 KB, ~~~three~~~")


def test_links_show_the_label_and_the_url_as_text(page: Browser) -> None:
    result = render(page, "[the docs](https://example.com/a_b) and [https://x.y](https://x.y), "
                          "[**bold** label](u), [](https://only.url) and [x](<with space>)")[0]
    assert result["html"] == p(
        '<span class="mdLink">the docs</span><span class="mdUrl"> (https://example.com/a_b)</span> and '
        '<span class="mdLink">https://x.y</span>, <span class="mdLink"><strong>bold</strong> label</span>'
        '<span class="mdUrl"> (u)</span>, <span class="mdLink">https://only.url</span> and '
        '<span class="mdLink">x</span><span class="mdUrl"> (with space)</span>')
    assert "<a" not in result["html"]
    assert html(page, "[x](https://en.wikipedia.org/wiki/Foo_(bar)) [a [b] c](d) [no link] [t](u \"title\")") == p(
        '<span class="mdLink">x</span><span class="mdUrl"> (https://en.wikipedia.org/wiki/Foo_(bar))</span> '
        '<span class="mdLink">a [b] c</span><span class="mdUrl"> (d)</span> [no link] [t](u "title")')
    # Autolinks show their URL; other angle brackets stay text.
    assert html(page, "See <https://example.com/path?q=1&r=2>, <mailto:me@example.com>, <not a link> and <xs:schema>") == p(
        'See <span class="mdLink">https://example.com/path?q=1&amp;r=2</span>, <span class="mdLink">mailto:me@example.com</span>, '
        "&lt;not a link&gt; and &lt;xs:schema&gt;")


def test_escapes_intraword_underscores_and_spaced_stars_stay_literal(page: Browser) -> None:
    results = render(page, "\\*not em\\* \\_x\\_ \\`y\\` \\# \\[z\\](w) \\\\ C:\\Users\\name",
                     "snake_case_name, file_name.py, a_b_c_d, CONSTANT_VALUE_X and foo_bar_",
                     "a * b * c, 2 * 3 = 6, *args and **kwargs")
    assert results[0]["html"] == p("*not em* _x_ `y` # [z](w) \\ C:\\Users\\name")
    assert results[1]["html"] == p("snake_case_name, file_name.py, a_b_c_d, CONSTANT_VALUE_X and foo_bar_")
    assert results[2]["html"] == p("a * b * c, 2 * 3 = 6, *args and **kwargs")
    assert [result["markup"] for result in results] == [True, False, False]
    # Emphasis with underscores still works around whole words.
    assert html(page, "_whole words_ and __strong_name__") == p("<em>whole words</em> and <strong>strong_name</strong>")


def test_has_markup_only_for_markdown_syntax(page: Browser) -> None:
    plain = [
        "Updated supervisor/ui/server.py and tests/test_ui_markdown.py.\nThe snake_case_name helper, file_name.py "
        "and a * b * c stay plain.\n\nSecond paragraph: 3 < 4 > 2, C:\\Users\\name, ~100 KB, #42, 1.5 s, "
        "(parens) [brackets] and https://example.com/a_b_c.",
        "Done. All 12 tests pass; see run_map_ui for details - nothing else changed.",
        "",
    ]
    marked = {
        "heading": "# Title", "bullet": "text\n- item", "ordered": "1. item", "task": "- [ ] todo", "quote": "> quote",
        "rule": "a\n---", "fence": "```\ncode\n```", "table": "| a | b |\n|---|---|", "code span": "use `x`",
        "bold": "**b**", "bold underscores": "__b__", "italic": "an *i*", "italic underscores": "an _i_",
        "strikethrough": "~~s~~", "link": "[l](u)", "autolink": "<https://x.y>", "escape": "1 \\* 2",
    }
    results = render(page, *plain, *marked.values())
    assert [result["markup"] for result in results[:len(plain)]] == [False] * len(plain)
    assert {name: result["markup"] for name, result in zip(marked, results[len(plain):])} == {name: True for name in marked}


# --------------------------------------------------------------------------------------------- safety

PAYLOADS = [
    "<script>window.__mdXss=1</script>",
    '<img src=x onerror="window.__mdXss=2">',
    '<iframe src="javascript:window.__mdXss=6"></iframe>',
    '<a href="javascript:window.__mdXss=4">click</a>',
    "<svg onload=window.__mdXss=5></svg><style>body{display:none}</style>",
    "&lt;b&gt;entities stay&lt;/b&gt; &amp; &#60;i&#62;",
]
JS_LINK = "[x](javascript:window.__mdXss=3)"


def _contexts(text: str) -> list[str]:
    return [
        text,
        f"text `{text}` text",
        f"```html\n{text}\n```",
        f"| a | b |\n|---|---|\n| {text} | ok |",
        f"- item\n- {text}\n  - {text}",
        f"# {text}",
        f"> {text}",
        f"**{text}** and *{text}*",
        f"[{text}](https://example.com)",
    ]


SAFETY = """(async (texts) => {
    const m = await %s;
    const host = document.body.appendChild(document.createElement('div'));
    const boxes = texts.map(() => host.appendChild(document.createElement('div')));
    // Record every way of writing HTML or attributes, and every element created, while rendering.
    const calls = [], tags = new Set(), undo = [];
    const swap = (owner, name, make) => {
        const before = Object.getOwnPropertyDescriptor(owner, name);
        if (!before) return;
        Object.defineProperty(owner, name, make(before));
        undo.push(() => Object.defineProperty(owner, name, before));
    };
    const logSetter = (owner, name) => swap(owner, name, (d) => ({...d, set(v) { calls.push(name); return d.set.call(this, v); }}));
    const logCall = (owner, name) => swap(owner, name, (d) => ({...d, value: function (...args) {
        calls.push(name); return d.value.apply(this, args); }}));
    for (const owner of [Element.prototype, HTMLElement.prototype, ShadowRoot.prototype]) {
        logSetter(owner, 'innerHTML');
        logSetter(owner, 'outerHTML');
    }
    for (const name of ['insertAdjacentHTML', 'setAttribute', 'setAttributeNS', 'setAttributeNode', 'setHTMLUnsafe']) {
        logCall(Element.prototype, name);
    }
    logCall(Document.prototype, 'write');
    logCall(Document.prototype, 'writeln');
    logCall(Range.prototype, 'createContextualFragment');
    logCall(DOMParser.prototype, 'parseFromString');
    swap(Document.prototype, 'createElement', (d) => ({...d, value: function (tag, ...rest) {
        tags.add(String(tag).toLowerCase()); return d.value.call(this, tag, ...rest); }}));
    try {
        texts.forEach((text, index) => boxes[index].appendChild(m.renderMarkdown(text)));
    } finally {
        undo.reverse().forEach((restore) => restore());
    }
    // The boxes are in the document: time for an image error, a frame load or anything else a live element would run.
    await new Promise((done) => setTimeout(done, 300));
    const out = boxes.map((box) => ({
        text: box.textContent,
        banned: [...box.querySelectorAll('script, img, iframe, a, style, svg, object, embed, link, meta, base, form, '
            + 'input, button, video, audio, source, frame, frameset, template')].map((e) => e.localName),
        attributes: [...box.querySelectorAll('*')].flatMap((e) => e.getAttributeNames()
            .filter((name) => name !== 'class' && !(name === 'start' && e.localName === 'ol'))
            .map((name) => e.localName + '[' + name + ']')),
        html: box.innerHTML,
    }));
    host.remove();
    return {xss: typeof window.__mdXss, calls, tags: [...tags].sort(), out};
})(%s)"""


def test_untrusted_html_renders_as_text_in_every_context(page: Browser) -> None:
    texts = [context for text in [*PAYLOADS, JS_LINK] for context in _contexts(text)]
    result = page.eval(SAFETY % (IMPORT, json.dumps(texts)))
    assert result["xss"] == "undefined"
    assert result["calls"] == [], "the module wrote HTML or set an attribute"
    assert set(result["tags"]) <= ALLOWED_TAGS, result["tags"]
    for text, out in zip(texts, result["out"]):
        assert out["banned"] == [], (text, out["html"])
        assert out["attributes"] == [], (text, out["html"])
    per = len(_contexts(""))
    for index, payload in enumerate(PAYLOADS):
        for context, out in zip(_contexts(payload), result["out"][index * per:(index + 1) * per]):
            assert payload in out["text"], (context, out["text"])
    # The javascript: link is no link: its URL shows as text after the label.
    links = result["out"][len(PAYLOADS) * per:]
    for context, out in zip(_contexts(JS_LINK), links):
        assert "javascript:window.__mdXss=3" in out["text"], (context, out["text"])
    assert links[0]["html"] == p('<span class="mdLink">x</span><span class="mdUrl"> (javascript:window.__mdXss=3)</span>')
    page.pump()
    assert page.errors == [], "a CSP violation or an error while rendering"


def test_the_module_builds_nodes_and_never_parses_html() -> None:
    source = MODULE.read_text(encoding="utf-8")
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "DOMParser", "document.write", "createContextualFragment",
                   "setAttribute", "setHTML", ".style", "href", "eval(", "Function(", "import("):
        assert banned not in source, banned
    assert set(re.findall(r"make\('(\w+)'", source)) <= ALLOWED_TAGS
    assert re.findall(r"^export function (\w+)", source, re.M) == ["renderMarkdown", "hasMarkup"]


# --------------------------------------------------------------------------------------------- speed

SPEED = """(async () => {
    const m = await %s;
    const K = 100000;
    const fill = (unit) => unit.repeat(Math.ceil(K / unit.length));
    let mixed = '';
    for (let i = 0; mixed.length < K; i++) {
        mixed += '- item ' + i + ' with `code ' + i + '` and *stray _ [ ` ] ( * _x_ **b** <a> \\\\ ~ ~~ | snake_case_name\\n';
        if (i %% 7 === 0) mixed += '  - nested ' + i + ' [link](https://example.com/' + i + ') ``a ` b`` <https://e.com/' + i + '>\\n';
    }
    let ticks = '';
    for (let i = 1; ticks.length < K; i++) ticks += '`'.repeat(i %% 50 + 1) + 'x';
    let deep = '';
    for (let i = 0; deep.length < K; i++) deep += ' '.repeat((i %% 200) * 2) + '- x\\n';
    const inputs = {
        mixed, ticks, deep, stars: fill('*a '), pairs: fill('a*'), underscores: fill('_a '), brackets: fill('['),
        links: fill('[a]('), opened: '['.repeat(K / 2) + fill('](x').slice(0, K / 2), autolinks: fill('<http:'),
        nested: '*'.repeat(K / 2) + 'a' + '*'.repeat(K / 2), quotes: '>'.repeat(K), tables: fill('| a | b |\\n|---|---|\\n'),
        fences: fill('```\\n'), escapes: fill('\\\\*'), lazy: fill('- a\\nb\\n'), line: fill('x'),
    };
    const out = {};
    for (const [name, text] of Object.entries(inputs)) {
        const box = document.createElement('div');
        let start = performance.now();
        box.appendChild(m.renderMarkdown(text));
        const render = performance.now() - start;
        start = performance.now();
        const marked = m.hasMarkup(text);
        out[name] = {size: text.length, render, check: performance.now() - start, marked,
                     items: box.querySelectorAll('li').length, code: box.querySelectorAll('code').length,
                     links: box.querySelectorAll('.mdLink').length, text: box.textContent.length};
    }
    return out;
})()"""


def test_a_100_kb_message_renders_well_under_a_second(page: Browser) -> None:
    results = page.eval(SPEED % IMPORT)
    for name, result in results.items():
        assert result["size"] >= 100_000, name
        assert result["render"] < 1000 and result["check"] < 1000, (name, result)
    mixed = results["mixed"]
    assert mixed["marked"] is True
    assert mixed["items"] > 1000 and mixed["code"] > 1000 and mixed["links"] > 100, mixed
    # Nesting far too deep for tags keeps its text: the matched stars around "a" are syntax,
    # and the > beyond the deepest quote stay as text.
    assert results["nested"]["text"] == 1
    assert results["quotes"]["text"] > 99_000
