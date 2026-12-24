#!/usr/bin/env python3
"""A card whose motion is made of CSS animations as one animated SVG: smooth in every browser, and smaller than a film of it.

    python3 card_svg.py ../feed/feed-05-roles.html ../img/feed-05-roles.svg
    python3 card_svg.py ../feed/feed-05-features.html ../img/feed-05-features.svg

css_parts.js takes the page apart: the still picture, a picture of every moving element, and the moving lines, which stay a drawing.
Here they are put together again, with the page's own keyframes written as SMIL animations. sun_svg.py says why an SVG and not a film.
"""
import base64, io, json, pathlib, re, subprocess, sys, tempfile
from PIL import Image
from render import HERE


def num(v):
    return f"{v:.3f}".rstrip("0").rstrip(".")


def take_apart(page, tmp, *script):
    """Every part of the page as TMP/<name>.png (2x, on a clear ground), and what the page says about them (capture.mjs --parts)."""
    subprocess.run(["node", str(HERE / "capture.mjs"), str(page), str(tmp), "--parts", *map(str, script)], check=True, stdout=subprocess.DEVNULL)
    return json.loads(pathlib.Path(tmp, "parts.json").read_text())


def webp(img, **how):
    b = io.BytesIO()
    img.save(b, "WEBP", method=6, **how)
    return "data:image/webp;base64," + base64.b64encode(b.getvalue()).decode()


def picture(path, base=None, quality=94):
    """The part of a 2x capture that is not empty, at its place: the base (its size given) as a photograph, everything over it without loss."""
    img = Image.open(path).convert("RGBA")
    if base:
        img = img.crop((0, 0, base[0] * 2, base[1] * 2))
        return f'<image width="{num(img.width / 2)}" height="{num(img.height / 2)}" href="{webp(img.convert("RGB"), quality=quality)}"/>'
    if not img.getbbox():
        return ""
    x0, y0, x1, y1 = img.getbbox()
    x0, y0, x1, y1 = x0 // 2 * 2, y0 // 2 * 2, -(-x1 // 2) * 2, -(-y1 // 2) * 2
    img = img.crop((x0, y0, x1, y1))
    return (f'<image x="{num(x0 / 2)}" y="{num(y0 / 2)}" width="{num(img.width / 2)}" height="{num(img.height / 2)}" '
            f'href="{webp(img, lossless=True)}"/>')


def with_first_moment(svg):
    """Gives everything that moves the place and the look that it has when the picture begins, as plain attributes beside its animations.
    A browser draws the plain state until the clock runs, and nothing but it where animated pictures are switched off."""
    def eased(p, spline):                                      # the cubic Bezier curve of a keySplines entry, solved for p
        x1, y1, x2, y2 = map(float, spline.split())
        curve = lambda s, a, b: 3 * a * s * (1 - s) ** 2 + 3 * b * s * s * (1 - s) + s ** 3
        low, high = 0, 1
        for _ in range(40):
            mid = (low + high) / 2
            low, high = (mid, high) if curve(mid, x1, x2) < p else (low, mid)
        return curve(low, y1, y2)

    def first(tag):
        a = dict(re.findall(r'([\w-]+)="([^"]*)"', tag))
        values = a["values"].split(";") if "values" in a else [a["from"], a["to"]]
        mode, seconds = a.get("calcMode", "linear"), float(a["dur"][:-1])
        even = [i / (len(values) - (mode != "discrete")) for i in range(len(values))]
        times = [float(t) for t in a["keyTimes"].split(";")] if "keyTimes" in a else even
        now = -float(a["begin"][:-1]) % seconds / seconds
        k = max(i for i, t in enumerate(times) if t <= now)
        value = values[k]
        if mode != "discrete" and k + 1 < len(values):
            p = (now - times[k]) / (times[k + 1] - times[k])
            p = eased(p, a["keySplines"].split(";")[k]) if mode == "spline" else p
            value = " ".join(num(float(u) + (float(v) - float(u)) * p) for u, v in zip(values[k].split(), values[k + 1].split()))
        return ("transform", f'{a["type"]}({value})') if tag.startswith("<animateTransform") else (a["attributeName"], value)

    def filled(m):
        name, own = m[1], m[2]
        for tag in re.findall(r"<animate[^>]*/>", m[3]):
            attribute, value = first(tag)
            assert attribute != "transform" or " transform=" not in own, m[0][:200]
            own = re.sub(rf' {attribute}="[^"]*"', "", own) + f' {attribute}="{value}"'
        return f"<{name}{own}>{m[3]}"

    return re.sub(r"<(\w+)((?: [^<>]*)?)>((?:<animate[^>]*/>)+)", filled, svg)


def animate(a, name, values, kind=None):
    """One property of one CSS animation. A step-end animation jumps, the others run straight from keyframe to keyframe."""
    frames = [(f["at"], v) for f, v in zip(a["frames"], values) if v is not None]
    if len({v for _, v in frames}) < 2:
        return ""
    jumps = a["frames"][0]["easing"].startswith("step")
    if jumps:
        frames = [f for f in frames if f[0] < 1]
    head = f'<animateTransform attributeName="transform" type="{kind}"' if kind else f'<animate attributeName="{name}"'
    values, times = ";".join(v for _, v in frames), ";".join(f"{t:.5f}".rstrip("0").rstrip(".") for t, _ in frames)
    mode = ' calcMode="discrete"' if jumps else ""
    return (f'{head} values="{values}" keyTimes="{times}"{mode} dur="{num(a["duration"] / 1000)}s" begin="{num(a["delay"] / 1000)}s" '
            f'repeatCount="indefinite"/>')


def moved(m, img, defs, i):
    """A picture with the opacity and the transform of its element. The only transforms in the cards are scaleX and translateY."""
    for a in m["animations"]:
        transforms = [f.get("transform") for f in a["frames"]]
        kinds = {re.match(r"\w+", t)[0] for t in transforms if t}
        assert kinds <= {"scaleX"} or kinds <= {"translateY"}, kinds
        values = [t and re.search(r"\((-?[\d.]+)", t)[1] for t in transforms]
        if kinds == {"scaleX"}:
            x, y = map(num, m["origin"])
            img = (f'<g transform="translate({x} {y})"><g>{animate(a, None, [v and v + " 1" for v in values], "scale")}'
                   f'<g transform="translate(-{x} -{y})">{img}</g></g></g>')
        elif kinds:
            img = f'<g>{animate(a, None, [v and "0 " + v for v in values], "translate")}{img}</g>'
        fade = animate(a, "opacity", [f.get("opacity") for f in a["frames"]])
        if fade:
            img = f"<g>{fade}{img}</g>"
    if m["clip"]:
        x, y, w, h = map(num, m["clip"])
        defs[f"window{i}"] = f'<clipPath id="window{i}"><rect x="{x}" y="{y}" width="{w}" height="{h}"/></clipPath>'
        img = f'<g clip-path="url(#window{i})">{img}</g>'
    return img


def fades(d, defs):
    """The masks that the page puts on a drawing, one for every linear-gradient of a mask-image (they multiply: mask-composite: intersect)."""
    ids = []
    for mask in d["masks"]:
        x, y, w, h = mask["box"]
        for gradient in re.findall(r"linear-gradient\((?:[^()]|\([^()]*\))*\)", mask["image"]):
            across = "(90deg" in gradient
            assert across or "deg" not in gradient, gradient
            alpha = lambda colour: num(float((colour.split(",") + ["1"])[3]))
            stops = "".join(f'<stop offset="{num(float(at) / (w if across else h))}" stop-color="#fff" stop-opacity="{alpha(c)}"/>'
                            for c, at in re.findall(r"rgba?\(([\d., ]+)\) ([\d.]+)px", gradient))
            k, area = f"fade{len(ids)}", f'x="{num(x)}" y="{num(y)}" width="{num(w)}" height="{num(h)}"'
            line = f'x1="{num(x)}" x2="{num(x + w)}" y1="0" y2="0"' if across else f'x1="0" x2="0" y1="{num(y)}" y2="{num(y + h)}"'
            defs[k] = (f'<linearGradient id="{k}-c" gradientUnits="userSpaceOnUse" {line}>{stops}</linearGradient>'
                       f'<mask id="{k}" maskUnits="userSpaceOnUse" {area} style="mask-type:alpha"><rect {area} fill="url(#{k}-c)"/></mask>')
            ids.append(k)
    return ids


def faded(text, ids):
    for k in ids:
        text = f'<g mask="url(#{k})">{text}</g>'
    return text


def build(page, out):
    page = pathlib.Path(page).resolve()
    w, h = map(int, re.search(r'name="shot"\s+content="(\d+)x(\d+)"', page.read_text()).groups())
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        data = take_apart(page, tmp, HERE / "css_parts.js")
        defs, body, lines, masks = {}, picture(tmp / "base.png", (w, h)), "", []
        for i, m in enumerate(data["moving"]):
            if "drawing" in m:                            # the moving lines of one drawing stay together, under its masks
                d = m["drawing"]
                for name, text in d["defs"]:
                    defs[name] = text
                lines, masks = lines + f'<g transform="matrix({" ".join(map(num, d["matrix"]))})">{d["text"]}</g>', fades(d, defs)
            else:
                body, lines = body + faded(lines, masks) + moved(m, picture(tmp / f"move-{i}.png"), defs, i), ""
            if f"over-{i}" in data["parts"]:
                body, lines = body + faded(lines, masks) + picture(tmp / f"over-{i}.png"), ""
        body += faded(lines, masks)
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" fill="none">\n'
           f'<defs>{"".join(defs.values())}</defs>\n{body}\n</svg>\n')
    svg = with_first_moment(svg)
    pathlib.Path(out).write_text(svg)
    print(f"{out}  {len(svg) / 1e6:.2f} MB")


if __name__ == "__main__":
    build(*sys.argv[1:3])
