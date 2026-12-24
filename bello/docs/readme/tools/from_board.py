#!/usr/bin/env python3
"""Turn an artboard picked on a design canvas (NAME.dc.html) into a page that render.py and capture.mjs can draw.

    python3 from_board.py BOARD.dc.html PAGE.html

Keeps the board's head and markup as they are, adds the size the tools read, and window.renderAt(t), which sets every
CSS animation of the page to second t, so the loop can be captured frame by frame.
"""
import pathlib, re, sys

src, out = map(pathlib.Path, sys.argv[1:3])
s = src.read_text()
w, h = re.search(r'"width":(\d+),"height":(\d+)', s).groups()
title = re.search(r"<title>(.*?)</title>", s, re.S).group(1)
head = re.search(r"<helmet>(.*?)</helmet>", s, re.S).group(1).strip()
body = re.search(r"</helmet>(.*?)</x-dc>", s, re.S).group(1).strip()
out.write_text(f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="shot" content="{w}x{h}">
<title>{title}</title>
{head}
</head><body>
{body}
<script>
window.renderAt = t => {{
  for (const a of document.getAnimations()) {{ a.pause(); a.currentTime = t * 1000; }}
  return new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
}};
</script>
</body></html>
""")
print(f"{out}  {w}x{h}")
