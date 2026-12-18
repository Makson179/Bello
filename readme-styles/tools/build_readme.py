#!/usr/bin/env python3
"""Build the style gallery page from readme-styles/gallery.json.

    python3 build_readme.py   -> ../GALLERY.md  (the branch README is now the card feed, tools/build_feed.py)
"""
import json, pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
REPO = ROOT.parent
meta = json.loads((ROOT / "gallery.json").read_text())

out = []
if meta.get("hero"):
    h = meta["hero"]
    out.append(f'<img src="{h['src']}" width="100%" alt="{h['alt']}">\n')
    out.append(f'<p align="center"><sub>{h['note']}</sub></p>\n')
out.append('<h1 align="center">Bello · галерея стилей README</h1>\n')
out.append('<p align="center">' + meta["intro"] + "</p>\n")
out.append("## Содержание\n")
for g in meta["groups"]:
    out.append(f"**{g['title']}**\n")
    for s in g["sections"]:
        out.append(f"- [{s['nn']} · {s['site']}](#{s['nn']}--{s['anchor']}) — {s['element']}")
    out.append("")
for g in meta["groups"]:
    out.append(f"\n## {g['title']}\n")
    out.append(g["note"] + "\n")
    for s in g["sections"]:
        out.append(f"### {s['nn']} · {s['site']}\n")
        out.append(f"<sub>{s['element']} · край: <b>{s['edge']}</b> · "
                   f"<a href=\"https://github.com/VoltAgent/awesome-design-md/tree/main/design-md/{s['folder']}\">DESIGN.md</a> · "
                   f"<a href=\"./readme-styles/src/{s['file']}.html\">исходник</a></sub>\n")
        out.append(f'<img src="./readme-styles/img/{s["file"]}.png" width="100%" alt="{s["alt"]}">\n')
out.append("\n---\n")
out.append(meta["footer"] + "\n")
(ROOT / "GALLERY.md").write_text("\n".join(out).replace("./readme-styles/", "./"))
print("GALLERY.md written,", sum(len(g["sections"]) for g in meta["groups"]), "sections")
