#!/usr/bin/env python3
"""Build the README's first picture: the moving intro, and under it one picture per section name, so that each name is a link.

    python3 build_hero.py [FRAMES]  -> ../img/intro-orbit.avif and .webp, ../img/orbit/*.webp (2x); FRAMES: frames captured earlier
    python3 build_hero.py --nav     -> only the pictures of the names

A picture in a README holds one link at most. intro/intro-orbit.html is drawn 632 px high. The top 580 px, with the planet's rim
and the four sunrises that light up together with the word Bello, become one animated WebP; the names under them are cut into
four pictures. The cut runs over flat ground, so it stays unseen at any zoom. With align="top", widths in percent and no space
between the tags they close up into one picture that scales with the column.
On a phone the names would come out 9 px high, so there they turn into a grid of two by two.
"""
import pathlib, subprocess, sys, tempfile
from PIL import Image
from make_webp import animate, avif, still
from render import shoot, SNAP_TMP, ROOT, HERE

W, TOP, BOTTOM = 838, 580, 632                     # TOP: everything that moves is above it
FPS, DUR, START = 20, 12, 5.5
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
    return (f'<picture><source media="{PHONE}" srcset="{img}/orbit/phone-{name}.webp" width="49.99%">'
            f'<img src="{img}/orbit/{name}.webp" align="top" width="{pct(px)}" alt="{alt}"></picture>')


def markup(img):
    rows = [f'<picture><source type="image/avif" srcset="{img}/intro-orbit.avif"><img src="{img}/intro-orbit.webp" align="top" '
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


def build(frames=None, nav_only=False):
    page, out = ROOT / "intro/intro-orbit.html", ROOT / "img/orbit"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        if not frames:
            frames = tmp / "frames"
            subprocess.run(["node", str(HERE / "capture.mjs"), str(page), str(frames), "--fps", str(FPS), "--dur", str(DUR),
                            "--start", str(START)] + (["--at", str(START)] if nav_only else []), check=True)
        first = frames / (f"t_{START}.png" if nav_only and not (frames / "f0000.png").exists() else "f0000.png")
        if not nav_only:
            animate(frames, ROOT / "img/intro-orbit.webp", FPS, 90, TOP)
            avif(frames, ROOT / "img/intro-orbit.avif", FPS, crop=f"{W * 2}:{TOP * 2}:0:0")

        def cut(img, box, name):
            img.crop(box).save(tmp / "piece.png"); still(tmp / "piece.png", out / f"{name}.webp", 92)
        shot, x = Image.open(first).convert("RGB"), 0
        for name, _, w, _ in NAMES:
            cut(shot, (x * 2, TOP * 2, (x + w) * 2, BOTTOM * 2), name)
            x += w
        assert x == W
        work = SNAP_TMP / "work"
        work.mkdir(parents=True, exist_ok=True)
        (work / "orbit-phone.html").write_text(phone_page(page))
        # flow.js lies outside the snap's own folder, in the home: readable
        shoot((work / "orbit-phone.html").as_uri(), tmp / "phone.png", W, BOTTOM, 2, transparent=False)
        grid = Image.open(tmp / "phone.png").convert("RGB")
        for i, (name, *_) in enumerate(NAMES):
            l, t = 838 * (i % 2), (BOTTOM - PHONE_H) * 2 + 206 * (i // 2)
            cut(grid, (l, t, l + 838, t + 206), f"phone-{name}")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--nav"]
    build(pathlib.Path(args[0]) if args else None, "--nav" in sys.argv)
    print(markup("./docs/readme/img"))
