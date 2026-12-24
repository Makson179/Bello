#!/usr/bin/env python3
"""Build the README as a feed of cards: Bello's README drawn as a website, one picture per section, in order.

    python3 build_feed.py   -> the README of the repository, .github/README.md

The cards stand edge to edge, with no gap, and share one light (feed/flow.js): a glow that starts at the foot of one card goes
on in the next. Their heights are listed in flow.js; after a change there draw the neighbours again too.

    still:  python3 make_webp.py ../feed/feed-NN-name.html ../img/feed-NN-name.webp --quality 94
            (01-sponsors, 06-runmap, 08-sunrise, 09-table)
    moving: python3 make_webp.py ../feed/feed-NN-name.html ../img/feed-NN-name.webp --dur SECONDS [--start 5] --avif
            (03-stargazers 10, 05-roles 6, 05-features 12, 07-ask 12)
feed-02-agents-light is feed/agents/block-3-light.html (6). A moving card is offered as AVIF first and WebP second (see make_webp.py). The first picture and its links: build_hero.py.
The install window: feed/install-window (gen_live2.py ../feed, capture.mjs --fps 20 --dur 18 --start 16.6, mux.py).
feed-05-roles, feed-05-features, feed-08-sunrise and feed-09-table came from the design canvases through from_board.py; the Smart
Execution panel of feed-05-features is the canvas board Smart7, on its 12 s loop.
"""
import pathlib
from build_hero import markup as hero
from render import ROOT

REPO = ROOT.parent.parent.parent
IMG = "../bello/docs/readme/img"


def picture(name, img):
    """The WebP in `img`, and the AVIF of the same animation offered first when there is one: browsers without AVIF take the WebP."""
    avif = pathlib.Path(name).with_suffix(".avif")
    if not (ROOT / "img" / avif).exists():
        return img
    return f'<picture><source type="image/avif" srcset="{IMG}/{avif}">{img}</picture>'


def card(name, alt, anchor=None):
    # a <div> and not a <p>: GitHub puts 16 px under a paragraph, and align="top" drops the line's own gap under the picture
    at = f' id="{anchor}"' if anchor else ""
    return f'<div{at}>' + picture(name, f'<img align="top" src="{IMG}/{name}" width="100%" alt="{alt}">') + "</div>"


# The window is drawn around a real code block, so the two commands keep GitHub's copy button. The two side pictures float beside
# it and cover the 16 px GitHub leaves under it: the block and that gap are 88 px high at any width of the column, so a phone,
# where the sides are narrower, gets its own two pictures of the same height.
def side(name, align):
    phone = 'media="(max-width: 600px)"'
    return (f'<picture><source {phone} type="image/avif" srcset="{IMG}/install/{name}-phone.avif" width="34" height="88">'
            f'<source {phone} srcset="{IMG}/install/{name}-phone.webp" width="34" height="88">'
            f'<source type="image/avif" srcset="{IMG}/install/{name}.avif">'
            f'<img align="{align}" src="{IMG}/install/{name}.webp" width="9.55%" height="88" alt=""></picture>')


INSTALL = f"""<div id="install">{picture("install/i-top.webp", f'<img align="top" src="{IMG}/install/i-top.webp" width="100%" alt="Install: two commands.">')}\
{side("i-left", "left")}{side("i-right", "right")}</div>

```bash
pipx install bello
bello doctor
```

<div>{picture("install/i-bottom.webp", f'<img align="top" src="{IMG}/install/i-bottom.webp" width="100%" alt="The output of pipx install \
bello, then of bello doctor, in a clean container.">')}</div>"""

PARTS = [
    hero(IMG),
    card("feed-01-sponsors.webp", "Sponsors: CloudRift, a GPU grant for training the log distiller; and Neon."),
    card("feed-02-agents-light.webp", "Each model gets an efficient environment and only the tasks worthy of it. Works with Codex, Claude "
                                      "Code, Antigravity, OpenCode and Pi."),
    card("feed-03-stargazers.webp", "Starred by people from PayPal, Coinbase, Intuit, Revolut, Arcus Labs, D. E. Shaw, NAVER / LINE, "
                                   "Accenture, Sinovation Ventures, APC (now Schneider Electric) and Lowe's. Not an endorsement by the "
                                   "companies."),
    INSTALL,
    card("feed-05-roles.webp", "53.5% to 67.7%. Same model. Only by organizing an efficient team around it: the coder writes the code in a "
                              "copy of your project, the supervisor stops risky commands while it codes, the reviewer checks the result "
                              "against the task, the adversary tries to break whatever passed.", "how-it-works"),
    card("feed-05-features.webp", "Reads less. Waits less. Log distiller: 40 KB of log in, 4 KB out, nothing rewritten, 22% cheaper. Smart "
                                 "Execution: your tests and your build run at the same time, and your model never waits for anything: "
                                 "it works. 30% cheaper, up to 2× faster. In the example an ordinary agent runs tests, types and "
                                 "build one by one in 2:00 and calls the model 13 times, 9 of them only to ask whether a command is "
                                 "ready; Smart Execution runs them side by side in 1:00 and calls the model 4 times, only when there "
                                 "is news."),
    card("feed-06-runmap.webp", "The run map of a real run. Saved $0.172: 33% of what this run would have cost without Bello.", "watch-a-run"),
    card("feed-07-ask.webp", "Ask your agents what they did, what they are doing and what they will do next: click Bello on the map, ask a "
                            "question, and the answer points at the steps it used."),
    card("feed-08-sunrise.webp", "17 hours ahead of Codex Goal. Same NetHack task, same model, 24 hours each: Bello reaches Codex "
                                "Goal's best score at 5:05, Codex Goal reaches it at 22:19.", "results"),
    card("feed-09-table.webp", "3× more from the same subscription. Same score. Each test without Bello first, then with it. Efficient Budget: "
                              "15.63% of the weekly limit against 5.27%, score 48.10% against 48.80%. Goal mode on NetHack: $6.78 "
                              "against $6.13, score 2.96% against 4.21%. Review and attack: 2:49 h against 7:08 h, score 53.53% "
                              "against 67.67%. Smart Execution on Sonnet 5: $5.45 against $3.81, "
                              "score 43.98% against 42.37%; on Astra: $9.37 against $6.41, score 58.88% against 58.44%. Log distiller on "
                              "Astra: cost 100 against 78, score 62.22% against 60.57%. Supervisor alone on Pinch: 0:40 h against 0:44 h, "
                              "score 89.25% against 98.00%."),
]

if __name__ == "__main__":
    (REPO / ".github/README.md").write_text("<!-- Built by bello/docs/readme/tools/build_feed.py: one card per section, sources in "
                                    "bello/docs/readme/feed. -->\n\n" + "\n\n".join(PARTS) + "\n")
    print("README.md written,", len(PARTS), "parts")
