#!/usr/bin/env python3
"""The README's first picture as one animated SVG, drawn from intro/intro-sun.html.

    python3 sun_svg.py   -> ../img/intro-sun.svg

What stands still (the glow behind, the texts, the two phrases) is taken from the page as pictures and put inside the file. What moves
(the sun with its rays, the rim, the warm light on the word, the streaks, the typing) is a drawing on SMIL clocks. So every browser
draws it at its own rate, about 60 times a second, and the file is smaller than a film of it. A film was slow in Safari, which decodes
an animated AVIF from its last key picture for every single frame.
An SVG shown by <img> may load nothing and run no script. There is no filter in it either: a blur on every frame costs too much.
"""
import base64, io, json, math, pathlib, re, tempfile
from PIL import Image
import numpy as np
from card_svg import take_apart, with_first_moment
from render import ROOT

PAGE = ROOT / "intro/intro-sun.html"
W, H = 838, 660                                        # the part of the page that moves; the names of the sections are under it
R, X, Y = 1500, 419, 2102                              # the planet: its radius and centre
LOOP, START = 14, 5                                    # seconds; the picture begins at START, with a full phrase in the field
GROUND = (13, 17, 23)
COLOURS = ["255,226,192", "255,194,133", "255,122,23", "214,84,120", "196,181,253"]
NAMES = [120, 314, 511, 705]                           # x of the section names: the sun goes from the first to the last
TYPE = .036                                            # seconds a character
CLOCK = f'dur="{LOOP}s" begin="-{START}s" repeatCount="indefinite"'


def num(v):
    return f"{v:.2f}".rstrip("0").rstrip(".")


def on_rim(degrees, r=R):
    return X + r * math.sin(math.radians(degrees)), Y - r * math.cos(math.radians(degrees))


# ---- the still parts, from the page

def picture(img, box, name):
    """An <image> with the picture inside, lossless. box: x, y, w, h in page pixels."""
    b = io.BytesIO()
    img.save(b, "WEBP", method=6, lossless=True)
    x, y, w, h = map(num, box)
    return f'<image id="{name}" x="{x}" y="{y}" width="{w}" height="{h}" href="data:image/webp;base64,{base64.b64encode(b.getvalue()).decode()}"/>'


def cropped(img):
    """The part of a 2x picture that is not empty, and its box in page pixels."""
    x0, y0, x1, y1 = img.getbbox()
    x0, y0, x1, y1 = x0 // 2 * 2, y0 // 2 * 2, -(-x1 // 2) * 2, -(-y1 // 2) * 2
    return img.crop((x0, y0, x1, y1)), (x0 / 2, y0 / 2, (x1 - x0) / 2, (y1 - y0) / 2)


def glow(img):
    """The still light behind everything, at 1x. The sun's light must fade out at the sides. A mask would cost a layer on every frame,
    so a strip of the page's colour lies over both sides instead, and this glow is made stronger there by as much as the strip takes."""
    g = np.asarray(img.resize((W, H), Image.BOX)).astype(float)
    a, ground, x = g[..., 3:] / 255, np.array(GROUND, float), np.arange(W) + .5
    seen = ground * (1 - a) + g[..., :3] * a
    strip = np.clip(np.minimum(x / 90, (W - x) / 90), .02, 1)[None, :, None]
    return Image.fromarray(np.clip(ground + (seen - ground) / strip + .5, 0, 255).astype(np.uint8))


# ---- the moving parts

def gradient(name, stops, kind="radialGradient", box=""):
    body = "".join(f'<stop offset="{num(o) if 0 < o < 1 else int(o)}" stop-color="{c}"' + (f' stop-opacity="{a}"' if a != 1 else "") + "/>"
                   for o, c, a in stops)
    return f'<{kind} id="{name}"{" " + box if box else ""}>{body}</{kind}>'


def across(x1=0, y1=0, x2=W, y2=0):
    return f'gradientUnits="userSpaceOnUse" x1="{num(x1)}" y1="{num(y1)}" x2="{num(x2)}" y2="{num(y2)}"'


def as_css(stops, n=24):
    """CSS mixes colours with their strength, SVG without it: the same light needs the points in between written out."""
    out = []
    for i in range(n + 1):
        p = i / n
        k = max(j for j, stop in enumerate(stops[:-1]) if stop[0] <= p + 1e-9)
        (p0, c0, a0), (p1, c1, a1) = stops[k], stops[k + 1]
        q = (p - p0) / (p1 - p0)
        a = a0 + (a1 - a0) * q
        rgb = [round((u * a0 * (1 - q) + v * a1 * q) / a) if a > 1e-6 else v for u, v in zip(c0, c1)]
        out.append((p, "rgb({},{},{})".format(*rgb), round(a, 4)))
    return out


def steps(points):
    """[(moment of the loop, value)] -> the attributes of an animation that jumps from value to value"""
    points = sorted(points, key=lambda p: p[0])
    values, times = [points[-1][1]], [0.0]
    for t, v in points:
        if t <= 0:
            values[0] = v
        elif v != values[-1]:
            values.append(v); times.append(t / LOOP)
    times = [f"{t:.5f}".rstrip("0").rstrip(".") or "0" for t in times]
    return f'values="{";".join(map(str, values))}" keyTimes="{";".join(times)}" calcMode="discrete" {CLOCK}'


def soft_rim():
    """The glow of the rim, a 10 px line blurred by 6 px, as rings that add up to the same profile."""
    blurred = lambda d: .4 * (math.erf((d + 5) / 8.485) - math.erf((d - 5) / 8.485))
    out, so_far = "", 0
    for half in (19, 15, 12, 9.5, 7, 4.5, 2):
        wanted = blurred(half - 1.2)
        out += f'<circle cx="{X}" cy="{Y}" r="{R}" stroke="url(#lit)" stroke-width="{num(half * 2)}" stroke-opacity="{1 - (1 - wanted) / (1 - so_far):.3f}"/>'
        so_far = wanted
    return out


def build(out=ROOT / "img/intro-sun.svg"):
    src = PAGE.read_text()
    with tempfile.TemporaryDirectory() as tmp:
        m = take_apart(PAGE, tmp)                                               # also: the end of each character, the caret, the mark
        part = {name: Image.open(f"{tmp}/{name}.png").convert("RGBA").crop((0, 0, W * 2, H * 2)) for name in m["parts"]}
    listed = lambda name: json.loads(re.search(rf"const {name} = (\[.*?\]);", src, re.S)[1])
    say = [(float(a), float(b), agent, text) for a, b, agent, text in re.findall(r'\[([\d.]+), (\d+), "(\w+)", "([^"]+)"\]', src)]
    word = base64.b64encode((ROOT / "intro/word-streaks.webp").read_bytes()).decode()

    # the sun is over the first name at 5% of the loop and over the last at 95%; it comes up and goes down in the rest
    a, b = (math.degrees(math.asin((n - X) / R)) for n in (NAMES[0], NAMES[-1]))
    turn = (f'<animateTransform attributeName="transform" type="rotate" values="{a:.4f} {X} {Y};{a:.4f} {X} {Y};{b:.4f} {X} {Y};{b:.4f} {X} {Y}" '
            f'keyTimes="0;.05;.95;1" {CLOCK}/>')
    sun = lambda r, fill: f'<circle cx="{X}" cy="{Y - R}" r="{r}" fill="{fill}"/>'  # on top of the planet, from where it is turned to its place
    there = f'<animate attributeName="opacity" values="0;1;1;0" keyTimes="0;.05;.95;1" {CLOCK}/>'
    breath = lambda values: (f'<animate attributeName="opacity" values="{values}" keyTimes="0;.5;1" calcMode="spline" '
                             f'keySplines=".37 0 .63 1;.37 0 .63 1" dur="{LOOP / 3:.5f}s" begin="-{START}s" repeatCount="indefinite"/>')

    defs = [
        gradient("light", as_css([(0, (255, 214, 170), .46), (.26, (255, 122, 23), .27), (.54, (214, 84, 120), .14),
                                  (.78, (124, 58, 237), .05), (1, (124, 58, 237), 0)])),
        gradient("disc", [(0, "#fff", 1), (.25, "#ffe2c0", .8), (1, "#ff9a4a", 0)]),
        gradient("warm", [(.60, "#ff9a4a", 1), (.68, "#ffb268", .95), (.78, "#ffce96", .62), (.89, "#ffe2be", .22), (1, "#fff0de", 0)]),
        gradient("lit", [(0, "#c4b5fd", 0), (.30, "#c4b5fd", .45), (.43, "#ffc285", 1), (.5, "#fff", 1), (.57, "#ffc285", 1),
                         (.70, "#c4b5fd", .45), (1, "#c4b5fd", 0)], "linearGradient", across()),
        gradient("left", [(0, "#0d1117", 1), (1, "#0d1117", 0)], "linearGradient"),
        gradient("right", [(0, "#0d1117", 0), (1, "#0d1117", 1)], "linearGradient"),
        gradient("ends", [(0, "#fff", 0), (60 / W, "#fff", .35), (150 / W, "#fff", 1), (688 / W, "#fff", 1), (778 / W, "#fff", .35),
                          (1, "#fff", 0)], "linearGradient", across()),
        gradient("pass", [(0, "#fff", 0), (110 / W, "#fff", 1), (728 / W, "#fff", 1), (1, "#fff", 0)], "linearGradient", across())]
    rays = ["", ""]                                                              # two halves that breathe in turn
    for i, (angle, start, end, colour, alpha, width) in enumerate(listed("RAYS")):
        sin, cos, rgb = math.sin(math.radians(angle)), math.cos(math.radians(angle)), f"rgb({COLOURS[colour]})"
        x1, y1, x2, y2 = X + start * sin, Y - R - start * cos, X + end * sin, Y - R - end * cos
        defs.append(gradient(f"r{i}", [(0, rgb, 0), (.12, rgb, alpha), (1, rgb, 0)], "linearGradient", across(x1, y1, x2, y2)))
        rays[i % 2] += (f'<path d="M{num(x1)} {num(y1)}Q{num((x1 + x2) / 2)} {num((y1 + y2) / 2 - abs(end * .1 * sin))} {num(x2)} {num(y2)}" '
                        f'stroke="url(#r{i})" stroke-width="{width}"/>')
    streaks = ""
    for i, (y, width, rgb, times, phase) in enumerate(listed("STREAKS")):
        defs.append(gradient(f"s{i}", [(0, f"rgb({rgb})", 0), (.88, f"rgb({rgb})", .85), (1, "#fff", 1)], "linearGradient"))
        streaks += (f'<rect y="{num(y)}" width="{width}" height="1.8" rx=".9" fill="url(#s{i})"><animateTransform attributeName="transform" '
                    f'type="translate" from="-260 0" to="900 0" dur="{LOOP / times:.5f}s" begin="-{START + phase * LOOP / times:.4f}s" '
                    f'repeatCount="indefinite"/></rect>')
    ticks = ""
    for n in NAMES:
        at = math.degrees(math.asin((n - X) / R))
        ticks += "M{} {}L{} {}".format(*map(num, on_rim(at, R - 3) + on_rim(at, R - 10)))

    # the typing: a phrase is a picture, and a clip grows over it character by character; the caret stands at the clip's end
    phrases, caret, marks = "", [(0, num(m["ends"][0][0]))], ""
    for i, (begin, end, agent, text) in enumerate(say):
        img, box = cropped(part[f"say{i}"])
        ends = m["ends"][i]
        typed = [(begin + .35 + (k - .5) * TYPE, ends[k]) for k in range(1, len(text) + 1)]
        widths = [(0, "0")] + [(t, num(x - box[0] + .6)) for t, x in typed] + [(end - .35, "0")]
        defs.append(f'<clipPath id="c{i}"><rect x="{num(box[0])}" y="{num(box[1])}" width="0" height="{num(box[3])}">'
                    f'<animate attributeName="width" {steps(widths)}/></rect></clipPath>')
        phrases += f'<g clip-path="url(#c{i})">{picture(img, box, f"say{i}")}</g>'
        caret += [(t, num(x)) for t, x in typed] + [(end - .35, num(ends[0]))]
        mark = re.search(rf"{agent}:\s*'<span style=\"color:(#\w+)\"><svg[^>]*>(.*?)</svg></span>'", src, re.S)
        x, y, size, _ = m["who"]
        marks += (f'<g opacity="{1 - i}"><animate attributeName="opacity" {steps([(0, 1 - i), (7, i)])}/>'
                  f'<g transform="translate({num(x)} {num(y)}) scale({size / 24:.5f})" fill="{mark[1]}">{mark[2]}</g></g>')
    busy = [(begin + .3, begin + .35 + len(text) * TYPE) for begin, _, _, text in say]          # no blinking while it types
    shown = lambda t: any(p < t < q for p, q in busy) or t % 1 < .55
    turns = sorted({k + d for k in range(LOOP) for d in (0, .55)} | {t for pair in busy for t in pair})
    blink = steps([(t, int(shown(t + 1e-4))) for t in turns])
    cx, cy, cw, ch = m["caret"]

    texts, box = cropped(part["text"])
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" fill="none">
<title>Bello</title>
<defs>{"".join(defs)}
<image id="word" width="{W}" height="240" href="data:image/webp;base64,{word}"/>
<mask id="letters" maskUnits="userSpaceOnUse" x="0" y="0" width="{W}" height="240" style="mask-type:alpha"><use href="#word"/></mask>
<mask id="flight" maskUnits="userSpaceOnUse" x="0" y="60" width="{W}" height="120" style="mask-type:alpha"><rect y="60" width="{W}" height="120" fill="url(#pass)"/></mask>
<mask id="sides" maskUnits="userSpaceOnUse" x="0" y="560" width="{W}" height="105" style="mask-type:alpha"><rect y="560" width="{W}" height="105" fill="url(#ends)"/></mask></defs>
{picture(glow(part["glow"]), (0, 0, W, H), "glow")}
<g>{there}<g stroke-linecap="round">{turn}{sun(300, "url(#light)")}<g>{breath("1;.35;1")}{rays[0]}</g><g>{breath(".45;1;.45")}{rays[1]}</g></g></g>
<path d="M0 0H90V{H}H0Z" fill="url(#left)"/><path d="M{W - 90} 0H{W}V{H}H{W - 90}Z" fill="url(#right)"/>
<g mask="url(#sides)"><g>{there}<g>{turn}{soft_rim()}</g></g></g>
<circle cx="{X}" cy="{Y}" r="{R - 1.1}" fill="#0d1117"/>
<g mask="url(#sides)"><circle cx="{X}" cy="{Y}" r="{R}" stroke="#c4b5fd" stroke-opacity=".3" stroke-width="1.4"/><g>{there}<g>{turn}<circle cx="{X}" cy="{Y}" r="{R}" stroke="url(#lit)" stroke-width="2.6"/>{sun(36, "url(#disc)")}{sun(7, "#fff")}</g></g></g>
<path d="{ticks}" stroke="#fff" stroke-opacity=".55" stroke-width="1.2"/>
<use href="#word"/>
<g mask="url(#letters)"><g>{there}<g>{turn}{sun(680, "url(#warm)")}</g></g></g>
<g mask="url(#flight)">{streaks}</g>
{picture(texts, box, "texts")}
{phrases}{marks}
<rect x="{num(cx - m["ends"][1][-1])}" y="{num(cy)}" width="{num(cw)}" height="{num(ch)}" fill="#ffc285"><animate attributeName="opacity" {blink}/><animateTransform attributeName="transform" type="translate" {steps(caret)}/></rect>
</svg>
"""
    svg = with_first_moment(svg)
    out.write_text(svg)
    print(f"{out}  {len(svg) / 1e6:.2f} MB")


if __name__ == "__main__":
    build()
