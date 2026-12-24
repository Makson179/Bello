#!/usr/bin/env python3
"""Draw a card of the README as a WebP file (2x): animated when --dur is given, still without it.

    python3 make_webp.py PAGE.html OUT.webp [--dur 10 [--fps 20] [--start 5] [--avif]] [--quality 90] [--frames DIR] [--height 580]

WebP and not GIF, because the cards stand edge to edge and share soft light: in the 256 colours of a GIF it came out speckled.
All cards are WebP, the still ones too, so that the same colour comes out the same on both sides of a seam.
--frames DIR takes frames captured earlier (or keeps the new ones there); --height keeps only the top of the page.
--avif also writes OUT.avif from the same frames. The README offers it first and the WebP to browsers without AVIF: AV1 codes only
what changes from frame to frame, so the same animation, as close to the frames and at the same 20 fps, is 3 to 9 times smaller.
"""
import argparse, pathlib, shutil, subprocess, tempfile
from render import HERE, shoot
import re


def animate(frames, out, fps, quality, height=None):
    crop = ["-vf", f"crop=iw:{height * 2}:0:0"] if height else []
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-framerate", str(fps), "-i", str(frames / "f%04d.png"), *crop,
                    "-c:v", "libwebp_anim", "-quality", str(quality), "-compression_level", "5", "-loop", "0", str(out)], check=True)


def avif(frames, out, fps=20, crf=20, crop=None, count=None, scale=None):
    """frames/f%04d.png -> a looping AVIF. Full-range BT.601: Chromium decodes it to the frames' own colours, so it meets the
    WebP cards beside it without a seam. crop: w:h:x:y in frame pixels; count: only the first frames; scale: w:h after the crop."""
    vf = ",".join(filter(None, [crop and f"crop={crop}", scale and f"scale={scale}:flags=lanczos",
                                "scale=out_range=full:out_color_matrix=bt601", "format=yuv420p"]))
    cmd = ["ffmpeg", "-v", "error", "-y", "-framerate", str(fps), "-i", str(frames / "f%04d.png"),
           *(["-frames:v", str(count)] if count else []), "-vf", vf, "-c:v", "libaom-av1", "-crf", str(crf), "-cpu-used", "4",
           "-row-mt", "1", "-tiles", "2x2", "-threads", "6", "-g", "9999", "-colorspace", "smpte170m", "-color_primaries", "bt709",
           "-color_trc", "iec61966-2-1", "-color_range", "pc", "-loop", "0", str(out)]
    # libaom 3.8 trips an assertion on some narrow pieces (the phone side of the install window) unless it encodes without lookahead
    if subprocess.run(cmd).returncode:
        subprocess.run(cmd[:-5] + ["-lag-in-frames", "0"] + cmd[-5:], check=True)


def still(png, out, quality):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(png), "-c:v", "libwebp", "-quality", str(quality),
                    "-compression_level", "6", str(out)], check=True)


def capture(page, frames, fps, dur, start):
    subprocess.run(["node", str(HERE / "capture.mjs"), str(page), str(frames), "--fps", str(fps), "--dur", str(dur),
                    "--start", str(start), "--scale", "2"], check=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("page", type=pathlib.Path); ap.add_argument("out", type=pathlib.Path)
    ap.add_argument("--dur", type=float); ap.add_argument("--fps", type=int, default=20); ap.add_argument("--start", type=float, default=0)
    ap.add_argument("--quality", type=int, default=90); ap.add_argument("--frames", type=pathlib.Path); ap.add_argument("--height", type=int)
    ap.add_argument("--avif", action="store_true")
    a = ap.parse_args()
    work = pathlib.Path(tempfile.mkdtemp())
    try:
        if a.dur:
            frames = a.frames or work / "frames"
            if not (frames / "f0000.png").exists():
                capture(a.page.resolve(), frames, a.fps, a.dur, a.start)
            animate(frames, a.out, a.fps, a.quality, a.height)
            if a.avif:
                avif(frames, a.out.with_suffix(".avif"), a.fps, crop=a.height and f"iw:{a.height * 2}:0:0")
                print(f"{a.out.with_suffix('.avif')}  {a.out.with_suffix('.avif').stat().st_size / 1e6:.2f} MB")
        else:
            w, h = map(int, re.search(r'name="shot"\s+content="(\d+)x(\d+)"', a.page.read_text()).groups())
            shoot(a.page.resolve().as_uri(), work / "card.png", w, h, 2, transparent=False)
            still(work / "card.png", a.out, a.quality)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"{a.out}  {a.out.stat().st_size / 1e6:.2f} MB")


if __name__ == "__main__":
    main()
