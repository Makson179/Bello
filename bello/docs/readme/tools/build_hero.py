#!/usr/bin/env python3
"""Build the README's first picture: the moving intro, and under it one picture per section name, so that each name is a link.

    python3 build_hero.py  -> ../img/intro-sun.svg and .webp, ../img/sun/* (2x)

A picture in a README holds one link at most. intro/intro-sun.html is drawn 740 px high. The top 660 px, with the word Bello and the
sun that goes along the planet's rim over the four section names, become one animated SVG (sun_svg.py); the names under them are cut
into four still pictures, one per link. The cut runs over flat ground, so it stays unseen at any zoom. With align="top", widths in
percent and no space between the tags they close up into one picture that scales with the column.
Where an SVG cannot be shown, a still WebP of its first moment stands in.
On a phone the names would come out 9 px high, so there they turn into a grid of two by two.
"""
import pathlib, tempfile
from PIL import Image
import sun_svg
from make_webp import still
from render import shoot, SNAP_TMP, ROOT

W, TOP, BOTTOM = 838, 660, 740                     # TOP: all of the sun is above it
NAMES = [  # file, label, width of its piece, the section it leads to
    ("install", "Install", 226, "#install"),
    ("how", "How it works", 193, "#how-it-works"),
    ("watch", "Watch a run", 193, "#watch-a-run"),
    ("results", "Results", 226, "#results"),
]
PHONE = "(max-width: 600px)"
PHONE_H = 206                                      # the 2x2 grid, drawn 838 px wide: 88 px high on a phone 390 px wide
ALT = ("Bello. We claim you have no idea what your model can do. It suffers from an inefficient setup: it reads junk logs, waits on "
       "commands, does jobs a cheaper model should do and works without a team. Bello runs your coding task on a team of models, "
       "each in its native harness, each doing only the work worthy of it. Say it in Codex or Claude Code: Pick the best models for "
       "this task and run it with Bello.")


def pct(px):
    return f"{int(px / W * 1e5) / 1e3}%"           # rounded down: the row must never be wider than the column


def piece(img, name, px, alt):
    return (f'<picture><source media="{PHONE}" srcset="{img}/sun/phone-{name}.webp" width="49.99%">'
            f'<img src="{img}/sun/{name}.webp" align="top" width="{pct(px)}" alt="{alt}"></picture>')


def markup(img):
    rows = [f'<picture><source type="image/svg+xml" srcset="{img}/intro-sun.svg"><img src="{img}/intro-sun.webp" align="top" '
            f'width="100%" alt="{ALT}"></picture>']
    rows += [f'<a href="{href}">' + piece(img, name, px, label) + "</a>" for name, label, px, href in NAMES]
    # a line may only break inside a tag: a space between two pieces would show as a gap
    return '<div align="center">' + "\n>".join(r[:-1] for r in rows) + "></div>"


def phone_page(page):
    """The same ground and shared light, with the names in a grid: the last PHONE_H px above the next card."""
    cells = "".join(f'<i style="left:{419 * (i % 2)}px;top:{103 * (i // 2)}px">{n[1]}</i>' for i, n in enumerate(NAMES))
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="shot" content="{W}x{BOTTOM}">
<link href="https://fonts.googleapis.com/css2?family=Geist:wght@400&display=block" rel="stylesheet">
<style>html,body{{margin:0;background:#0d1117}} .s{{position:relative;width:{W}px;height:{BOTTOM}px;overflow:hidden}}
.g{{position:absolute;left:0;top:{BOTTOM - PHONE_H}px;width:{W}px;height:{PHONE_H}px}}
i{{position:absolute;display:grid;place-items:center;width:419px;height:103px;font:400 42px/56px Geist,sans-serif;letter-spacing:-.7px;color:#fff}}
</style></head><body><div class="s"><div class="g">{cells}</div></div>
<script src="{(ROOT / 'feed/flow.js').as_uri()}" data-card="hero"></script></body></html>"""


def build():
    page, out = ROOT / "intro/intro-sun.html", ROOT / "img/sun"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        shoot(f"{page.as_uri()}?t={sun_svg.START}", tmp / "first.png", W, BOTTOM, 2, transparent=False)
        first = Image.open(tmp / "first.png").convert("RGB")

        def cut(img, box, path):
            img.crop(box).save(tmp / "piece.png"); still(tmp / "piece.png", path, 92)

        sun_svg.build()
        cut(first, (0, 0, W * 2, TOP * 2), ROOT / "img/intro-sun.webp")
        x = 0
        for name, _, w, _ in NAMES:
            cut(first, (x * 2, TOP * 2, (x + w) * 2, BOTTOM * 2), out / f"{name}.webp")
            x += w
        assert x == W
        work = SNAP_TMP / "work"
        work.mkdir(parents=True, exist_ok=True)
        (work / "sun-phone.html").write_text(phone_page(page))
        # flow.js lies outside the snap's own folder, in the home: readable
        shoot((work / "sun-phone.html").as_uri(), tmp / "phone.png", W, BOTTOM, 2, transparent=False)
        grid = Image.open(tmp / "phone.png").convert("RGB")
        for i, (name, *_) in enumerate(NAMES):
            l, t = 838 * (i % 2), (BOTTOM - PHONE_H) * 2 + 206 * (i // 2)
            cut(grid, (l, t, l + 838, t + 206), out / f"phone-{name}.webp")


if __name__ == "__main__":
    build()
    print(markup("./docs/readme/img"))
