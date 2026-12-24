"""Show the log distiller's selection as whole lines, with a marker per cut block.

Dependency-free and host-side: the worker reports the character spans its model
kept; this module decides which lines the coder sees. A line stays whole when a
kept span covers any of its non-whitespace characters. Bello's own notices (lines
starting ``[bello:`` and the output budget's ``[… N bytes omitted …]``) always
stay. A blank line goes with its neighbours: it is cut when the nearest non-blank
line above or below it is cut. Each run of cut lines becomes one marker line that
ends like the run's last line (LF, CRLF, or nothing at the end of the text).
"""

from __future__ import annotations

import bisect
import re


_VISIBLE = re.compile(r"\S")
_BUDGET_MARKER = re.compile(r"\[… \d+ bytes omitted …\]\r?\n?")


def merge_spans(spans, length):
    result = []
    for a, b in sorted(spans):
        if type(a) is not int or type(b) is not int or not 0 <= a < b <= length:
            raise ValueError("invalid_unicode_span")
        if result and a <= result[-1][1]:
            result[-1][1] = max(b, result[-1][1])
        else:
            result.append([a, b])
    return result


def cut_marker(count: int, *, file_read: bool = False) -> str:
    """The line that stands for ``count`` cut lines; a file can be read again in full."""
    marker = f"[bello: log distiller cut {count} line{'' if count == 1 else 's'} here"
    return marker + ("; read the file again for the full text]" if file_read else "]")


def render_lines(text: str, spans, *, file_read: bool = False) -> str:
    """Whole lines of ``text`` that the kept ``spans`` touch; one marker per cut run."""
    lines = re.findall(r"[^\n]*\n|[^\n]+", text)
    starts, position = [], 0
    for line in lines:
        starts.append(position)
        position += len(line)
    kept = [line.startswith("[bello:") or _BUDGET_MARKER.fullmatch(line) is not None for line in lines]
    for a, b in merge_spans(spans, len(text)):
        index = bisect.bisect_right(starts, a) - 1
        while index < len(lines) and starts[index] < b:
            if _VISIBLE.search(text, max(a, starts[index]), min(b, starts[index] + len(lines[index]))):
                kept[index] = True
            index += 1
    visible = [index for index, line in enumerate(lines) if not line.isspace()]
    for above, below in zip([None, *visible], [*visible, None]):
        keep = (above is None or kept[above]) and (below is None or kept[below])
        for index in range(0 if above is None else above + 1, len(lines) if below is None else below):
            kept[index] = keep
    pieces, cut = [], 0
    for index, line in enumerate(lines):
        if kept[index]:
            pieces.append(line)
            continue
        cut += 1
        if index + 1 == len(lines) or kept[index + 1]:
            ending = "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else ""
            pieces.append(cut_marker(cut, file_read=file_read) + ending)
            cut = 0
    return "".join(pieces)
