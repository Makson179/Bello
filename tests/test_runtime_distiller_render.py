"""Whole-line rendering of the log distiller's kept spans; no model or process."""

from __future__ import annotations

import pytest

from supervisor.runtime.distiller_render import cut_marker, render_lines


def spans(text, *parts):
    """Kept spans covering the first occurrence of each part."""
    result = []
    for part in parts:
        start = text.index(part)
        result.append([start, start + len(part)])
    return result


def test_each_cut_block_becomes_one_marker_with_its_line_count():
    text = "alpha\nbravo\ncharlie\ndelta\necho\nfoxtrot\ngolf\n"
    assert render_lines(text, spans(text, "alpha", "delta", "golf")) == (
        "alpha\n"
        "[bello: log distiller cut 2 lines here]\n"
        "delta\n"
        "[bello: log distiller cut 2 lines here]\n"
        "golf\n"
    )
    assert render_lines(text, spans(text, "alpha", "charlie", "echo", "golf")) == (
        "alpha\n[bello: log distiller cut 1 line here]\ncharlie\n[bello: log distiller cut 1 line here]\n"
        "echo\n[bello: log distiller cut 1 line here]\ngolf\n"
    )
    assert render_lines(text, []) == "[bello: log distiller cut 7 lines here]\n"


def test_a_partly_kept_line_is_shown_whole_and_whitespace_alone_keeps_nothing():
    text = "    raise ValueError(code)\n    return result\nnext line\n"
    assert render_lines(text, spans(text, "Value")) == (
        "    raise ValueError(code)\n[bello: log distiller cut 2 lines here]\n")
    # Only the indentation and the newline of the second line: not a kept character.
    whitespace = [[text.index(")\n") + 1, text.index("return")]]
    assert render_lines(text, spans(text, "raise") + whitespace) == (
        "    raise ValueError(code)\n[bello: log distiller cut 2 lines here]\n")
    # One span across two lines keeps both whole.
    assert render_lines(text, spans(text, "code)\n    ret")) == (
        "    raise ValueError(code)\n    return result\n[bello: log distiller cut 1 line here]\n")


def test_blank_lines_follow_their_neighbours():
    text = "\nfirst\n\n\nsecond\n\ncut\n\nthird\n\n"
    rendered = render_lines(text, spans(text, "first", "second", "third"))
    # Kept between kept lines and at the edges; cut (and counted) next to a cut line.
    assert rendered == "\nfirst\n\n\nsecond\n[bello: log distiller cut 3 lines here]\nthird\n\n"
    assert render_lines(text, spans(text, "cut")) == (
        "[bello: log distiller cut 6 lines here]\ncut\n[bello: log distiller cut 3 lines here]\n")
    assert render_lines("\n \n\t\n", []) == "\n \n\t\n"


def test_crlf_and_the_final_line_keep_their_own_endings():
    text = "keep\r\ndrop one\r\ndrop two\r\nkeep too\r\nlast"
    assert render_lines(text, spans(text, "keep", "keep too")) == (
        "keep\r\n[bello: log distiller cut 2 lines here]\r\nkeep too\r\n[bello: log distiller cut 1 line here]")
    assert render_lines(text, spans(text, "last")) == "[bello: log distiller cut 4 lines here]\r\nlast"
    assert render_lines("a\nb\r\nc\n", spans("a\nb\r\nc\n", "a")) == "a\n[bello: log distiller cut 2 lines here]\n"


def test_file_reads_say_that_reading_again_returns_the_full_text():
    text = "1: import os\n2: \n3: def main():\n4:     pass\n"
    assert render_lines(text, spans(text, "main"), file_read=True) == (
        "[bello: log distiller cut 2 lines here; read the file again for the full text]\n"
        "3: def main():\n"
        "[bello: log distiller cut 1 line here; read the file again for the full text]\n")
    assert cut_marker(1, file_read=True) == (
        "[bello: log distiller cut 1 line here; read the file again for the full text]")
    assert cut_marker(12) == "[bello: log distiller cut 12 lines here]"


def test_bello_notices_and_budget_markers_always_stay():
    text = ("head noise\n\n[… 4096 bytes omitted …]\ntail noise\n"
            "[bello: file has 900 lines; continue with offset=201.]\n"
            "  [bello: indented text is ordinary output]\n")
    assert render_lines(text, []) == (
        "[bello: log distiller cut 2 lines here]\n[… 4096 bytes omitted …]\n"
        "[bello: log distiller cut 1 line here]\n[bello: file has 900 lines; continue with offset=201.]\n"
        "[bello: log distiller cut 1 line here]\n")


def test_everything_kept_is_the_unchanged_input():
    text = "one\r\n\r\ntwo\n"
    assert render_lines(text, [[0, len(text)]]) == text
    assert render_lines("", []) == ""


@pytest.mark.parametrize("bad", [[[-1, 2]], [[0, 99]], [[2, 2]], [[True, 2]], [[0.0, 2]], [[0]]])
def test_invalid_worker_spans_are_rejected(bad):
    with pytest.raises(ValueError):
        render_lines("abc\ndef\n", bad)
