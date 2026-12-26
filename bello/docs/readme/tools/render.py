#!/usr/bin/env python3
"""Render a style-gallery section to PNG with the snap Chromium.

    python3 render.py ../src/07-vite.html            -> ../img/07-vite.png (2x, transparent page)
    python3 render.py PAGE.html --out /some/where.png [--query t=3.2] -> render elsewhere (scratch), a moment of a GIF page
    python3 render.py ../src/07-vite.html --frame    -> also ../img/_frame/07-vite.png, the PNG
                                                       inside a mock of GitHub's dark repo page

The section declares its CSS size with <meta name="shot" content="838x900">.
Width 838 is the README column on github.com in the dark theme (1280 px wide and up).
"""
import os, re, shutil, subprocess, sys, uuid, pathlib, time

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
CHROME = os.environ.get("CHROME", "/snap/bin/chromium")
SNAP_TMP = pathlib.Path(os.environ.get("PROFILES", pathlib.Path.home() / "snap/chromium/common/readme-styles-render"))


def shoot(url, out, w, h, scale, transparent=True):
    SNAP_TMP.mkdir(parents=True, exist_ok=True)
    tmp_out = SNAP_TMP / (uuid.uuid4().hex + ".png")
    base = [CHROME, "--headless", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
            "--no-default-browser-check", "--disable-extensions", "--mute-audio", "--use-mock-keychain", "--password-store=basic",
            f"--force-device-scale-factor={scale}",
            f"--window-size={w},{h}", "--virtual-time-budget=20000",
            "--run-all-compositor-stages-before-draw",
            f"--screenshot={tmp_out}", url]
    if transparent:
        base.insert(1, "--default-background-color=00000000")
    # Several renders at once sometimes stall the snap Chromium; the snap also refuses
    # signals from some sandboxes, so a stalled run is abandoned and retried, not killed.
    profiles = []
    for attempt in range(3):
        prof = SNAP_TMP / uuid.uuid4().hex
        profiles.append(prof)
        proc = subprocess.Popen(base + [f"--user-data-dir={prof}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            proc.wait(timeout=90)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except PermissionError:
                pass
        if tmp_out.exists():
            break
        print(f"  render attempt {attempt + 1} produced nothing, retrying", file=sys.stderr)
        time.sleep(2)
    for prof in profiles:
        shutil.rmtree(prof, ignore_errors=True)
    if not tmp_out.exists():
        sys.exit(f"render failed: {url}")
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(tmp_out), out)


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    src = pathlib.Path(sys.argv[1]).resolve()
    html = src.read_text()
    m = re.search(r'<meta\s+name="shot"\s+content="(\d+)x(\d+)"', html)
    w, h = (int(m.group(1)), int(m.group(2))) if m else (838, 900)
    out = ROOT / "img" / (src.stem + ".png")
    if "--out" in sys.argv:
        out = pathlib.Path(sys.argv[sys.argv.index("--out") + 1]).resolve()
    url = src.as_uri() + ("?" + sys.argv[sys.argv.index("--query") + 1] if "--query" in sys.argv else "")
    shoot(url, out, w, h, 2)
    print(f"{out}  ({w}x{h} css, 2x)")
    if "--frame" in sys.argv:
        fout = ROOT / "img" / "_frame" / (src.stem + ".png")
        url = (HERE / "frame.html").as_uri() + f"?src={out.as_uri()}&w={w}&h={h}"
        shoot(url, fout, 1440, h + 330, 1, transparent=False)
        print(f"{fout}  (GitHub dark mock, 1440 wide)")


if __name__ == "__main__":
    main()
