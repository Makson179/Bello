#!/usr/bin/env python3
"""Draw a card of the README as a WebP file (2x): animated when --dur is given, still without it.

    python3 make_webp.py PAGE.html OUT.webp [--dur 10 [--start 5] [--avif [--crf 32] [--keys 40]]] [--quality 90] [--frames DIR] [--height 580]

WebP and not GIF, because the cards stand edge to edge and share soft light: in the 256 colours of a GIF it came out speckled.
All cards are WebP, the still ones too, so that the same colour comes out the same on both sides of a seam.
--frames DIR takes frames captured earlier (or keeps the new ones there); --height keeps only the top of the page.
--avif also writes two films of the same frames, which the README offers before the WebP (build_feed.py):
  OUT.avif        60 pictures a second at 2x, with one key picture: AV1 codes only what changes, so it is far smaller than the WebP.
                  20 a second, as the WebP has, looks jerky on a screen that draws 60 or 120.
  small/OUT.avif  for Safari and for phones: 30 a second, 3/4 of the size, a key picture every --keys pictures. For every picture that it
                  shows Safari decodes the film again from the last key picture on, so with a single one it fell to 7 a second and showed
                  the film in slow motion. --keys 60 is enough for a low card (350 px high in the film), 24 for a high one (1100 px).
A card that is a drawing and not a film is better as an SVG: sun_svg.py, card_svg.py.
"""
import argparse, os, pathlib, shutil, subprocess, tempfile
from render import HERE, shoot
import re


FPS = 60                                                             # of the frames and of the films; the animated WebP takes every third


def animate(frames, out, quality, height=None):
    vf = "fps=20" + (f",crop=iw:{height * 2}:0:0" if height else "")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-framerate", str(FPS), "-i", str(frames / "f%04d.png"), "-vf", vf,
                    "-c:v", "libwebp_anim", "-quality", str(quality), "-compression_level", "5", "-loop", "0", str(out)], check=True)


def avif(frames, out, crf=32, keys=9999, crop=None, count=None, scale=None, small=False):
    """frames/f%04d.png -> a looping AVIF, or its small version. Full-range BT.601: browsers decode it to the frames' own colours, so it
    meets the WebP cards beside it without a seam. crop: w:h:x:y in frame pixels; count: only the first frames; scale: w:h after the crop."""
    vf = [crop and f"crop={crop}", small and "fps=30,scale=iw*3/4:ih*3/4:flags=lanczos", scale and f"scale={scale}:flags=lanczos",
          "scale=out_range=full:out_color_matrix=bt601,setparams=color_primaries=bt709:color_trc=iec61966-2-1", "format=yuv420p"]
    if small:                                                        # libaom keeps to the key pictures asked for and codes them well
        codec = ["-c:v", "libaom-av1", "-cpu-used", "5", "-row-mt", "1", "-tiles", "2x1", "-threads", "6", "-keyint_min", str(keys)]
    else:
        codec = ["-c:v", "libsvtav1", "-preset", "5", "-svtav1-params", "tune=0:film-grain=0"]
    pathlib.Path(out).parent.mkdir(exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-framerate", str(FPS), "-i", str(frames / "f%04d.png"), "-vf", ",".join(filter(None, vf)),
                    *(["-frames:v", str(count // 2 if small else count)] if count else []), *codec, "-crf", str(crf), "-g", str(keys),
                    "-colorspace", "smpte170m", "-color_primaries", "bt709", "-color_trc", "iec61966-2-1", "-color_range", "pc",
                    "-loop", "0", str(out)], check=True, env={**os.environ, "SVT_LOG": "1"})          # errors only


def films(frames, out, crf=32, keys=40, small_crf=36, **cut):
    """Both films of a card: OUT and small/OUT beside it."""
    out = pathlib.Path(out)
    avif(frames, out, crf, **cut)
    avif(frames, out.parent / "small" / out.name, small_crf, keys, small=True, **cut)
    for f in (out, out.parent / "small" / out.name):
        print(f"{f}  {f.stat().st_size / 1e6:.2f} MB")


def still(png, out, quality):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(png), "-c:v", "libwebp", "-quality", str(quality),
                    "-compression_level", "6", str(out)], check=True)


def capture(page, frames, dur, start):
    subprocess.run(["node", str(HERE / "capture.mjs"), str(page), str(frames), "--fps", str(FPS), "--dur", str(dur),
                    "--start", str(start), "--scale", "2"], check=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("page", type=pathlib.Path); ap.add_argument("out", type=pathlib.Path)
    ap.add_argument("--dur", type=float); ap.add_argument("--start", type=float, default=0)
    ap.add_argument("--quality", type=int, default=90); ap.add_argument("--frames", type=pathlib.Path); ap.add_argument("--height", type=int)
    ap.add_argument("--avif", action="store_true"); ap.add_argument("--crf", type=int, default=32); ap.add_argument("--keys", type=int, default=40)
    a = ap.parse_args()
    work = pathlib.Path(tempfile.mkdtemp())
    try:
        if a.dur:
            frames = a.frames or work / "frames"
            if not (frames / "f0000.png").exists():
                capture(a.page.resolve(), frames, a.dur, a.start)
            animate(frames, a.out, a.quality, a.height)
            if a.avif:
                films(frames, a.out.with_suffix(".avif"), a.crf, a.keys, crop=a.height and f"iw:{a.height * 2}:0:0")
        else:
            w, h = map(int, re.search(r'name="shot"\s+content="(\d+)x(\d+)"', a.page.read_text()).groups())
            shoot(a.page.resolve().as_uri(), work / "card.png", w, h, 2, transparent=False)
            still(work / "card.png", a.out, a.quality)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"{a.out}  {a.out.stat().st_size / 1e6:.2f} MB")


if __name__ == "__main__":
    main()
