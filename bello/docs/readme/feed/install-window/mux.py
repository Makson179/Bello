# mux.py [NAMES]: build the looping WebP pieces frame by frame. The terminal pane is stored lossless (exact colours, crisp text),
# the light around it lossy, and every frame carries only the pixels that moved, so nothing smears and the files stay small.
import io, struct, subprocess, sys, os
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
POOL = None
import numpy as np
from PIL import Image
STEP, THR = 50, 3                                                   # milliseconds a picture; frames/ holds 60 a second, so every third
# name: (crop box, frames, window box that never moves apart from the pane, pane box), all in captured pixels
WIN = (160, 384, 1516, 1256); PANE = (200, 640, 1476, 1216)
PIECES = {"i-top": ((0, 0, 1676, 464), 180, None), "i-left": ((0, 464, 160, 640), 180, None), "i-right": ((1516, 464, 1676, 640), 180, None),
          "i-bottom": ((0, 640, 1676, 1380), 360, PANE), "install-v2": ((0, 0, 1676, 1380), 360, PANE)}
def chunks(data):
    p, out = 12, []
    while p < len(data):
        n = struct.unpack("<I", data[p + 4:p + 8])[0]; out.append((data[p:p + 4], data[p + 8:p + 8 + n])); p += 8 + n + (n & 1)
    return out
pack = lambda tag, body: tag + struct.pack("<I", len(body)) + body + (b"\0" if len(body) & 1 else b"")
u24 = lambda v: struct.pack("<I", v)[:3]
def still(img, **kw):
    b = io.BytesIO(); img.save(b, "WEBP", method=4, **kw)
    return b"".join(pack(t, d) for t, d in chunks(b.getvalue()) if t in (b"ALPH", b"VP8 ", b"VP8L"))
def anmf(img, x, y, ms, blend, **kw):
    global POOL
    POOL = POOL or ThreadPoolExecutor(6)
    return [x, y, img.width, img.height, ms, blend, POOL.submit(still, img, **kw)]
def bbox(m, even=True):
    ys, xs = np.where(m.any(1))[0], np.where(m.any(0))[0]
    return (int(xs[0]) & ~1, int(ys[0]) & ~1, int(xs[-1]) + 1, int(ys[-1]) + 1)
def blocks(m, n=8):                                                 # whole 8x8 blocks: lossy coding smears colour across a ragged mask
    H, W = m.shape; g = np.zeros((-(-H // n) * n, -(-W // n) * n), bool); g[:H, :W] = m
    g = g.reshape(g.shape[0] // n, n, g.shape[1] // n, n).any((1, 3)); return np.kron(g, np.ones((n, n), bool))[:H, :W]
def build(name, q=86):
    (x0, y0, x1, y1), n, pane = PIECES[name]; W, H = x1 - x0, y1 - y0
    load = lambda i: np.asarray(Image.open(f"frames/f{i * 3:04d}.png").convert("RGB").crop((x0, y0, x1, y1))).astype(np.int16)
    first = load(0); inpane = np.zeros((H, W), bool)
    if pane: px0, py0, px1, py1 = pane[0] - x0, pane[1] - y0, pane[2] - x0, pane[3] - y0; inpane[py0:py1, px0:px1] = True
    out = [anmf(Image.fromarray(first.astype(np.uint8)), 0, 0, STEP, False, quality=90)]
    if pane:   # the window's flat dark body and the pane, exact, right after the first full picture
        wx0, wy0, wx1, wy1 = WIN[0] - x0, max(0, WIN[1] - y0), WIN[2] - x0, WIN[3] - y0
        m = np.ones((wy1 - wy0, wx1 - wx0), np.uint8) * 255; r = 26; m[:r if WIN[1] >= y0 else 0, :r] = 0; m[:r if WIN[1] >= y0 else 0, -r:] = 0; m[-r:, :r] = 0; m[-r:, -r:] = 0
        out[0][4] = STEP // 2
        out.append(anmf(Image.fromarray(np.dstack([first[wy0:wy1, wx0:wx1].astype(np.uint8), m]), "RGBA"), wx0, wy0, STEP // 2, True, lossless=True, quality=90))
    shown = first.copy()                                            # what each pixel was last asked to be
    for i in range(1, n):
        cur = load(i); d = np.abs(cur - shown).max(2); parts = []
        calm = np.abs(cur - load_base(name, first, load, n)).max(2) <= 1
        side = ((d > THR) | (calm & (d > 0))) & ~inpane
        if side.any():
            side = blocks(side) & ~inpane; a, b, c, e = bbox(side); a &= ~15; b &= ~15; m = side[b:e, a:c]
            # real colours stay under a ring of hidden 16x16 blocks, or the codec bleeds the hidden filler into the visible edge
            pad = np.pad(m, 10); ring = np.zeros_like(pad)
            for dy in (-10, 0, 10):
                for dx in (-10, 0, 10): ring |= np.roll(pad, (dy, dx), (0, 1))
            ring = blocks(ring[10:-10, 10:-10], 16); rgb = np.where(ring[..., None], cur[b:e, a:c], np.array([44, 34, 52])).astype(np.uint8)
            parts.append((Image.fromarray(np.dstack([rgb, np.where(m, 255, 0).astype(np.uint8)]), "RGBA"), a, b, dict(quality=q, alpha_quality=100, exact=True))); shown[side] = cur[side]
        ch = (d > 0) & inpane
        if ch.any():
            a, b, c, e = bbox(ch); parts.append((Image.fromarray(cur[b:e, a:c].astype(np.uint8)), a, b, dict(lossless=True, quality=90))); shown[b:e, a:c] = cur[b:e, a:c]
        if not parts: out[-1][4] += STEP; continue
        for img, a, b, kw in parts: out.append(anmf(img, a, b, STEP // len(parts), img.mode == "RGBA", **kw))
    body = pack(b"VP8X", bytes([0b00010010, 0, 0, 0]) + u24(W - 1) + u24(H - 1)) + pack(b"ANIM", b"\xff\x17\x11\x0d" + struct.pack("<H", 0)[:2])
    for x, y, w, h, ms, blend, data in out: body += pack(b"ANMF", u24(x // 2) + u24(y // 2) + u24(w - 1) + u24(h - 1) + u24(ms) + bytes([0 if blend else 2]) + data.result())
    open(f"{name}.webp", "wb").write(b"RIFF" + struct.pack("<I", len(body) + 4) + b"WEBP" + body)
    return name, len(out), sum(o[4] for o in out), round(os.path.getsize(f"{name}.webp") / 1e6, 2)
_b = {}
def load_base(name, first, load, n):                                # the still background: the darkest value each pixel ever has
    if name not in _b:
        m = first.copy()
        for i in range(0, n, 3): m = np.minimum(m, load(i))
        _b[name] = m
    return _b[name]
def phone(name):
    """The side of the code block on a phone: the same strip squeezed to 34x88, since the column is narrower and the block is not."""
    x0, y0, x1, y1 = PIECES[name][0]
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-framerate", "60", "-i", "frames/f%04d.png", "-frames:v", "180", "-vf",
                    f"fps=20,crop={x1 - x0}:{y1 - y0}:{x0}:{y0},scale=68:176:flags=lanczos", "-c:v", "libwebp_anim", "-quality", "90",
                    "-loop", "0", f"{name}-phone.webp"], check=True)
def avif_pieces():
    """The same pieces as AVIF at 60 pictures a second, which the README offers first (tools/make_webp.py says why). The two sides are so
    small that one file does for every browser."""
    import pathlib
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "tools"))
    from make_webp import avif, films
    frames = pathlib.Path("frames")
    for name, keys in (("i-top", 60), ("i-left", 120), ("i-right", 120), ("i-bottom", 40)):
        (x0, y0, x1, y1), n, _ = PIECES[name]
        cut = dict(crop=f"{x1 - x0}:{y1 - y0}:{x0}:{y0}", count=n * 3)
        if name in ("i-left", "i-right"):
            avif(frames, f"{name}.avif", 24, keys, **cut)
            avif(frames, f"{name}-phone.avif", 24, keys, scale="68:176", **cut)
        else:
            films(frames, f"{name}.avif", 32, keys, **cut)
if __name__ == "__main__":
    with ProcessPoolExecutor(5) as ex:
        for r in ex.map(build, sys.argv[1:] or [n for n in PIECES if n != "install-v2"]): print(*r, flush=True)
    if not sys.argv[1:]: phone("i-left"), phone("i-right"), avif_pieces()
