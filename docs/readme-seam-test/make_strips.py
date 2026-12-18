"""Draw one tall 'fake site' picture that makes any seam obvious, then cut it into strips.

Diagonal lines and a colored band cross every cut, and a word sits right on each cut
line, so a gap breaks them. Three sets come out:
  strip-N.png        dark, word SEAM (the before/after seam test)
  strip-N-dark.png   dark, word DARK (the <picture> test, dark theme)
  strip-N-light.png  light, word LIGHT (the <picture> test, light theme)
"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

out_dir = Path(sys.argv[1])
out_dir.mkdir(parents=True, exist_ok=True)

W, H = 1600, 1400
CUTS = [0, 457, 980, H]  # uneven heights, so the scaled heights are fractional on GitHub

DARK = dict(bg=(12, 12, 18), lines=(60, 60, 80), word=(255, 196, 64), label=(200, 200, 220))
LIGHT = dict(bg=(245, 245, 250), lines=(190, 190, 210), word=(230, 120, 0), label=(60, 60, 80))


def font(name, size):
    try:
        return ImageFont.truetype(name, size)
    except OSError:
        return ImageFont.load_default()


def draw(colors, word, suffix):
    img = Image.new("RGB", (W, H), colors["bg"])
    d = ImageDraw.Draw(img)
    for x in range(-H, W, 80):  # diagonal lines, 45 degrees
        d.line([(x, 0), (x + H, H)], fill=colors["lines"], width=3)
    d.rectangle([700, 0, 900, H], fill=(124, 92, 255))  # vertical band through every cut
    for cut in CUTS[1:-1]:  # the word centred on each cut line
        d.text((W // 2, cut), word, font=font("DejaVuSans-Bold.ttf", 120), fill=colors["word"], anchor="mm")
    for i, (top, bottom) in enumerate(zip(CUTS, CUTS[1:]), start=1):
        d.text((40, top + 30), f"strip {i}: rows {top}-{bottom}", font=font("DejaVuSans.ttf", 40), fill=colors["label"])
    for i, (top, bottom) in enumerate(zip(CUTS, CUTS[1:]), start=1):
        path = out_dir / f"strip-{i}{suffix}.png"
        img.crop((0, top, W, bottom)).quantize(colors=32).save(path, optimize=True)
        print(path)


draw(DARK, "SEAM", "")
draw(DARK, "DARK", "-dark")
draw(LIGHT, "LIGHT", "-light")
