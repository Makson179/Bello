"""Draw one tall 'fake site' picture that makes any seam obvious, then cut it into strips.

Dark background (a white gap in GitHub's light theme stands out), diagonal lines and a
colored band that cross every cut, and text that sits right on a cut line.
"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

out_dir = Path(sys.argv[1])
out_dir.mkdir(parents=True, exist_ok=True)

W, H = 1600, 1400
CUTS = [0, 457, 980, H]  # uneven heights, so the scaled heights are fractional on GitHub

img = Image.new("RGB", (W, H), (12, 12, 18))
d = ImageDraw.Draw(img)

for x in range(-H, W, 80):  # diagonal lines, 45 degrees
    d.line([(x, 0), (x + H, H)], fill=(60, 60, 80), width=3)

d.rectangle([700, 0, 900, H], fill=(124, 92, 255))  # vertical band through every cut

try:
    font = ImageFont.truetype("DejaVuSans-Bold.ttf", 120)
    small = ImageFont.truetype("DejaVuSans.ttf", 40)
except OSError:
    font = small = ImageFont.load_default()

for cut in CUTS[1:-1]:  # text centred on each cut line
    d.text((W // 2, cut), "SEAM", font=font, fill=(255, 196, 64), anchor="mm")

for i, (top, bottom) in enumerate(zip(CUTS, CUTS[1:]), start=1):
    d.text((40, top + 30), f"strip {i}: rows {top}-{bottom}", font=small, fill=(200, 200, 220))

for i, (top, bottom) in enumerate(zip(CUTS, CUTS[1:]), start=1):
    strip = img.crop((0, top, W, bottom)).quantize(colors=32)
    strip.save(out_dir / f"strip-{i}.png", optimize=True)
    print(out_dir / f"strip-{i}.png", strip.size)
