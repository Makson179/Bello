#!/usr/bin/env python3
"""A card that draws its own moments with JavaScript (window.renderAt) as one animated SVG: smooth in every browser, sharp on every screen.

    python3 drawn_svg.py ../feed/feed-05-features.html ../img/feed-05-features.svg --still ../img/feed-05-features.webp
    python3 drawn_svg.py ../feed/feed-05-features-phone.html ../img/feed-05-features-phone.svg --scale 1.5

The page marks what moves (drawn_parts.js says how). What stands still is one picture. Every marked part is a picture too, or a rectangle or a
round light that stays a drawing, and it gets back, as SMIL animations, the way it went when the page drew it 60 times a second. A part that
changes its look has all its looks in one sheet, which jumps from one to the next behind a small window. sun_svg.py says why an SVG and not a
film. Pictures are taken at --scale (2) times the size of the page. --still writes the first moment as a WebP, for a browser without SVG.
"""
import argparse, base64, io, math, pathlib, re, subprocess, tempfile
from PIL import Image
from card_svg import num, take_apart, webp
from render import HERE

GAP = 8                                                          # empty pixels between two looks in a sheet, so that none shows beside another
CLOSE = {"translate": .06, "scale": .001, "opacity": .004}       # how far a line between two keyframes may miss what the page drew


def times(ks, n):
    return ";".join(f"{k / n:.5f}".rstrip("0").rstrip(".") or "0" for k in ks)


def smil(name, values, seen, loop, close=.06, kind=None):
    """[(numbers) at every sixtieth of a second] -> the value at the start and one animation, "" when nothing changes.
    What stands and jumps gets a jumping animation. Everything else runs straight between as few keyframes as the page's own way allows.
    While a part is not seen, it may be anywhere."""
    n, text = len(values) - 1, lambda v: " ".join(num(x) for x in v)
    held, last = [], next((v for v, s in zip(values, seen) if s), values[0])
    for v, s in zip(values, seen):
        last = v if s else last
        held.append(last)
    turns = [k for k in range(1, n + 1) if held[k] != held[k - 1]]
    if not turns:
        return text(held[0]), ""
    if all((k < 2 or held[k - 1] == held[k - 2]) and (k == n or held[k + 1] == held[k]) for k in turns) or kind == "sheet":
        keys, mode, line = [0] + [k for k in turns if k < n], ' calcMode="discrete"', held
    else:
        keys, mode, line = {0, n}, "", values
        def split(a, b):
            worst, at = 1, None
            for k in range(a + 1, b):
                if seen[k]:
                    p = (k - a) / (b - a)
                    miss = max(abs(v - (x + (y - x) * p)) for v, x, y in zip(values[k], values[a], values[b])) / close
                    if miss > worst:
                        worst, at = miss, k
            if at:
                keys.add(at); split(a, at); split(at, b)
        # a part that is not seen may jump; one that is seen starts and ends exactly where it does in the page
        edges = [0] + [k for k in range(1, n + 1) if seen[k] != seen[k - 1] for k in (k - 1, k)] + [n]
        keys |= set(edges)
        for a, b in zip(sorted(set(edges)), sorted(set(edges))[1:]):
            split(a, b)
        keys = sorted(keys)
        keys = [k for i, k in enumerate(keys) if not (0 < i < len(keys) - 1 and values[keys[i - 1]] == values[k] == values[keys[i + 1]])]
    head = f'<animateTransform attributeName="transform" type="{"translate" if kind == "sheet" else kind}"' if kind else f'<animate attributeName="{name}"'
    shown = [text(line[k]) if name != "display" else "inline" if line[k][0] else "none" for k in keys]
    return shown[0], (f'{head} values="{";".join(shown)}" keyTimes="{times(keys, n)}"{mode} dur="{num(loop)}s" repeatCount="indefinite"/>')


def colour(css):
    """rgba(…) -> (rgb(…), opacity)"""
    v = re.findall(r"[\d.]+", css)
    return f"rgb({','.join(v[:3])})", float(v[3]) if len(v) > 3 else 1.0


class Card:
    def __init__(self, page, scale):
        self.scale, self.defs, self.sheets = scale, {}, {}
        with tempfile.TemporaryDirectory() as tmp:
            said = take_apart(pathlib.Path(page).resolve(), tmp, HERE / "drawn_parts.js", "--scale", str(scale))
            self.pictures = {name: Image.open(pathlib.Path(tmp, name + ".png")).convert("RGBA") for name in said["parts"]}
        for i, p in enumerate(said["nodes"]):
            for j, look in enumerate(p["looks"] if p["canvas"] else []):
                img = Image.open(io.BytesIO(base64.b64decode(look["data"].split(",")[1]))).convert("RGBA")
                self.pictures[f"{i}-{j}"] = img.resize([round(v * scale) for v in look["home"][2:]], Image.NEAREST)
        self.loop, (self.w, self.h), self.nodes = said["loop"], said["size"], said["nodes"]
        n = round(self.loop * 60) + 1
        for i, p in enumerate(self.nodes):
            for key in ("x", "y", "w", "h", "scale", "opacity", "look"):
                p[key] = p[key] * n if len(p[key]) == 1 else p[key]
            above = self.nodes[p["up"]] if p["up"] >= 0 else {"seen": [True] * n, "moved": [(0, 0)] * n}
            p["id"], p["over"], p["seen"], p["kids"] = i, above["seen"], [a and o > 0 for a, o in zip(above["seen"], p["opacity"])], [q for q in self.nodes if q["up"] == i]
            if not p["looks"]:
                continue
            homes = [p["looks"][k]["home"] for k in p["look"]]
            p["moved"] = above["moved"] if p["kind"] == "clip" else [(x - h[0], y - h[1]) for x, y, h in zip(p["x"], p["y"], homes)]
            p["own"] = [(a - c, b - d) for (a, b), (c, d) in zip(p["moved"], above["moved"])]
            p["above"] = above["moved"]
            if p["kind"] == "pic":
                self.cut(p)

    def cut(self, p):
        """The pictures of a part, cut to what is not empty, all to the same size, with their place on the page."""
        z, cuts = self.scale, []
        for j, look in enumerate(p["looks"]):
            img, (left, top) = self.pictures.pop(f'{p["id"]}-{j}'), look["home" if p["canvas"] else "piece"][:2]
            box = (0, 0, *img.size) if p["canvas"] else img.getbbox()
            cuts.append((img, box, left, top))
        full = [((c[1][0] / z + c[2]), (c[1][1] / z + c[3]), (c[1][2] / z + c[2]), (c[1][3] / z + c[3])) for c in cuts if c[1]]
        if not full:
            p["place"] = None
            return
        # the same whole pixels for every look
        x0, y0 = min(f[0] for f in full), min(f[1] for f in full)
        x1, y1 = max(f[2] for f in full), max(f[3] for f in full)
        w, h = math.ceil((x1 - x0) * z - 1e-6), math.ceil((y1 - y0) * z - 1e-6)
        p["place"], p["cells"] = (x0, y0, w / z, h / z), []
        for img, box, left, top in cuts:
            cell = Image.new("RGBA", (w, h))
            if box:
                cell.paste(img.crop(box), (round((box[0] / z + left - x0) * z), round((box[1] / z + top - y0) * z)))
            p["cells"].append(cell)

    def sheet(self, p):
        """One picture with all looks of a part, shared by all parts whose looks have the same size. -> its name, and where every look is in it"""
        size = p["cells"][0].size
        name, known = self.sheets.setdefault(size if len(p["cells"]) > 4 else p["id"], (f"s{len(self.sheets)}", {}))
        return name, [known.setdefault(c.tobytes(), len(known)) for c in p["cells"]], size

    def image(self, p):
        if not p["place"]:
            return ""
        x, y, w, h = p["place"]
        box = f'x="{num(x)}" y="{num(y)}" width="{num(w)}" height="{num(h)}"'
        if len(p["cells"]) == 1:
            cell, how = p["cells"][0], dict(lossless=True)
            if p["soft"]:
                small = [max(1, round(v * min(1, 1.2 / p["soft"] / self.scale))) for v in cell.size]
                cell = cell.convert("RGBa").resize(small, Image.BOX).convert("RGBA")
                how = how if small[0] * small[1] < 4000 else dict(quality=80, alpha_quality=80)
                box += ' preserveAspectRatio="none"'
            return f'<image {box} href="{webp(cell, **how)}"/>'
        name, cells, size = self.sheet(p)
        p["sheet"] = name
        self.defs[f'w{p["id"]}'] = f'<clipPath id="w{p["id"]}"><rect {box}/></clipPath>'
        # the sheet is laid out at the end, when all its looks are known: until then a look is a number
        return f'<g clip-path="url(#w{p["id"]})"><g transform="translate({num(x)} {num(y)})">\0{p["id"]};{name};{",".join(map(str, cells))}\0</g></g>'

    def laid(self, svg):
        """Lays out the sheets and writes the jumps between the looks."""
        grid = {}
        for size, (name, known) in self.sheets.items():
            cells = {n: c for c, n in known.items()}
            w, h = next((q["cells"][0].size for q in self.nodes if q.get("sheet") == name))
            across = max(1, min(len(cells), round(math.sqrt(len(cells) * (h + GAP) / (w + GAP)))))
            sheet = Image.new("RGBA", (across * (w + GAP) - GAP, -(-len(cells) // across) * (h + GAP) - GAP))
            for n, c in cells.items():
                sheet.paste(Image.frombytes("RGBA", (w, h), c), (n % across * (w + GAP), n // across * (h + GAP)))
            grid[name] = lambda n, across=across, w=w, h=h: (-(n % across) * (w + GAP) / self.scale, -(n // across) * (h + GAP) / self.scale)
            self.defs[name] = f'<image id="{name}" width="{num(sheet.width / self.scale)}" height="{num(sheet.height / self.scale)}" href="{webp(sheet, lossless=True)}"/>'

        def jumps(m):
            p, name, cells = self.nodes[int(m[1])], m[2], list(map(int, m[3].split(",")))
            at, how = smil("transform", [grid[name](cells[k]) for k in p["look"]], p["seen"], self.loop, kind="sheet")
            return f'<g transform="translate({at})">{how}<use href="#{name}"/></g>'
        return re.sub("\0(\\d+);(\\w+);([\\d,]+)\0", jumps, svg)

    def drawing(self, p):
        """A rectangle or a round light."""
        x, y, w, h = p["looks"][0]["home"]
        if p["kind"] == "glow":
            assert len(set(p["w"])) == len(set(p["h"])) == 1, (p["id"], "a light changes its size")
            name, stops = f'g{p["id"]}', re.findall(r"rgba?\(([\d., ]+)\)(?: ([\d.]+)%)?", p["css"]["image"])
            body = "".join('<stop offset="{}" stop-color="{}" stop-opacity="{}"/>'.format(num(float(at) / 100 if at else i / (len(stops) - 1)), *colour(c)) for i, (c, at) in enumerate(stops))
            self.defs[name] = f'<radialGradient id="{name}">{body}</radialGradient>'
            return f'<ellipse cx="{num(x + w / 2)}" cy="{num(y + h / 2)}" rx="{num(w / 2)}" ry="{num(h / 2)}" fill="url(#{name})"/>'
        b, r = p["css"]["border"], p["radius"]
        (fill, f), (stroke, s) = colour(p["css"]["fill"]), colour(p["css"]["stroke"])
        look = (f' fill="{fill}"' if f else "") + (f' fill-opacity="{num(f)}"' if 0 < f < 1 else "")
        look += (f' stroke="{stroke}" stroke-width="{num(b)}"' + (f' stroke-opacity="{num(s)}"' if s < 1 else "") if b and s else "") + (f' rx="{num(r - b / 2)}"' if r else ' shape-rendering="crispEdges"')
        (w, wider), (h, taller) = (smil(key, [(v - b,) for v in p[key[0]]], p["seen"], self.loop) for key in ("width", "height"))
        rect = f'<rect x="{num(x + b / 2)}" y="{num(y + b / 2)}" width="{w}" height="{h}"{look}'
        return f"{rect}>{wider}{taller}</rect>" if wider or taller else rect + "/>"

    def node(self, p):
        if not p["looks"]:                                                       # never seen
            return ""
        if p["kind"] == "clip":
            inside, name, motion, still = "".join(map(self.node, p["kids"])), f'c{p["id"]}', "", ""
            for key, values in (("x", [x - m[0] for x, m in zip(p["x"], p["above"])]), ("y", [y - m[1] for y, m in zip(p["y"], p["above"])]), ("width", p["w"]), ("height", p["h"])):
                at, how = smil(key, [(v,) for v in values], p["seen"], self.loop)
                still, motion = still + f' {key}="{at}"', motion + how
            self.defs[name] = f'<clipPath id="{name}"><rect{still}' + (f' rx="{num(p["radius"])}"' if p["radius"] else "") + f'>{motion}</rect></clipPath>'
            body = f'<g clip-path="url(#{name})">{inside}</g>'
        else:
            body = (self.image(p) if p["kind"] == "pic" else self.drawing(p) if p["kind"] != "group" else "") + "".join(map(self.node, p["kids"]))
        attributes, motion = "", ""
        if len(set(p["scale"])) > 1:
            x, y = (a + b for a, b in zip(p["looks"][0]["home"], p["origin"]))
            at, how = smil("transform", [(v,) for v in p["scale"]], p["seen"], self.loop, CLOSE["scale"], "scale")
            body = f'<g transform="translate({num(x)} {num(y)})"><g transform="scale({at})">{how}<g transform="translate({num(-x)} {num(-y)})">{body}</g></g></g>'
        there, asked = [(o > 0,) for o in p["opacity"]], p["over"]
        if sum(a and not v[0] for a, v in zip(p["over"], there)) > .08 * len(there):           # away for a while: then the browser has nothing to draw
            at, how = smil("display", there, p["over"], self.loop)
            attributes, motion, asked = attributes + f' display="{at}"', motion + how, p["seen"]
        at, how = smil("opacity", [(o,) for o in p["opacity"]], asked, self.loop, CLOSE["opacity"])
        attributes, motion = attributes + (f' opacity="{at}"' if how or at != "1" else ""), motion + how
        if p["kind"] != "clip":
            at, how = smil("transform", p["own"], p["seen"], self.loop, CLOSE["translate"], "translate")
            attributes, motion = attributes + (f' transform="translate({at})"' if how or at != "0 0" else ""), motion + how
        return f"<g{attributes}>{motion}{body}</g>" if attributes else body

    def svg(self):
        base = self.pictures["base"].convert("RGB")
        body = "".join(self.node(p) for p in self.nodes if p["up"] < 0)
        body = self.laid(body)
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" width="{self.w}" height="{self.h}" fill="none">\n'
                f'<defs>{"".join(self.defs.values())}</defs>\n'
                f'<image width="{self.w}" height="{self.h}" href="{webp(base, quality=94)}"/>{body}\n</svg>\n')


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("page"); ap.add_argument("out", type=pathlib.Path); ap.add_argument("--scale", type=float, default=2); ap.add_argument("--still", type=pathlib.Path)
    a = ap.parse_args()
    svg = Card(a.page, a.scale).svg()
    a.out.write_text(svg)
    print(f"{a.out}  {len(svg) / 1e6:.2f} MB, {svg.count('<animate')} animations, {svg.count('<image')} pictures")
    if a.still:
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["node", str(HERE / "capture.mjs"), a.page, tmp, "--at", "0"], check=True, stdout=subprocess.DEVNULL)
            Image.open(pathlib.Path(tmp, "t_0.png")).convert("RGB").save(a.still, quality=94, method=6)
        print(f"{a.still}  {a.still.stat().st_size / 1e6:.2f} MB")
