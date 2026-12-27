#!/usr/bin/env python3
"""Build the README as a feed of cards: Bello's README drawn as a website, one picture per section, in order.

    python3 build_feed.py   -> the README of the repository, .github/README.md

The cards stand edge to edge, with no gap, and share one light (feed/flow.js): a glow that starts at the foot of one card goes
on in the next. Their heights are listed in flow.js; after a change there draw the neighbours again too.

    still:  python3 make_webp.py ../feed/feed-NN-name.html ../img/feed-NN-name.webp --quality 94
            (01-sponsors, 08-sunrise, 09-table)
    moving: python3 make_webp.py ../feed/feed-NN-name.html ../img/feed-NN-name.webp --dur SECONDS [--start 5] --avif
            (03-stargazers 10; 05-roles 6 without --avif, because it has an SVG:)
            python3 card_svg.py ../feed/feed-05-roles.html ../img/feed-05-roles.svg
            python3 drawn_svg.py ../feed/feed-NN-name.html ../img/feed-NN-name.svg --still ../img/feed-NN-name.webp
            python3 drawn_svg.py ../feed/feed-NN-name-phone.html ../img/feed-NN-name-phone.svg --scale 1.5      (05-features, 05-saved)
feed-02-agents-light is feed/agents/block-3-light.html (6, --keys 60). The first picture and its links: build_hero.py.
The install window: feed/install-window (gen_live2.py ../feed, capture.mjs --fps 60 --dur 18 --start 16.6, mux.py).
Every moving card must run smoothly in every browser: an SVG where there is one, otherwise a film at 60 pictures a second and a small
one for Safari and phones; the WebP at 20 a second is the last resort. picture() below puts them in order, make_webp.py says why.
feed-05-roles, feed-08-sunrise and feed-09-table came from the design canvases through from_board.py.
feed-05-features is made of the canvas boards LogB2 and ExecG1, feed-05-saved of SavedB2. They draw their moments themselves, 16 (the
distiller twice 8) and 9 seconds long, and begin with the one that says it all. On a phone the README shows them laid out anew for a narrow
screen (-phone).
The two problems in feed-05-saved are those of bello-big-demo; $0.35 and $0.52 follow from its 33% and $0.172. The task, the time and
the $0.32 of a next run with shorter test logs (about 9% less) are examples, and so are the names in the log of feed-05-features.
feed-06-runmap and feed-07-ask are films of the run map drawn as a tree. The run in them was put together from the pictures of
bello-big-demo: its main steps, times and words are that run's own, the small steps between them are filled in. They are filmed at 60
pictures a second (make_webp.films, keys=24; crf 40 and 42 for 06, 34 and 46 for 07); their WebP files are stills of the first frame.
feed-06-runmap.html and feed-07-ask.html draw the former cards (06 is 668 px high in them).
"""
import pathlib
from build_hero import markup as hero
from render import ROOT

REPO = ROOT.parent.parent.parent
IMG = "../bello/docs/readme/img"


def picture(name, img):
    """The WebP in `img`, and before it the smoother forms of the same animation that there are. A browser takes the first it can show.
    A card that is laid out anew for phones has an SVG of its own for them. The small film is for phones and for Safari. Safari is told
    apart by type="video/mp4", which no other browser accepts in a <picture> (the file is an AVIF all the same: the type only decides who
    asks for it), and by a media query in the form that it knows since 16.4, the first version that plays an AVIF."""
    base = pathlib.Path(name).with_suffix("")
    there = lambda path: (ROOT / "img" / path).exists()
    if there(f"{base}.svg"):
        sources = f'<source type="image/svg+xml" srcset="{IMG}/{base}.svg">'
        if there(f"{base}-phone.svg"):
            sources = f'<source media="(max-width: 600px)" type="image/svg+xml" srcset="{IMG}/{base}-phone.svg">' + sources
    elif there(f"{base}.avif"):
        small = f'srcset="{IMG}/{base.parent / "small" / base.name}.avif">'
        sources = (f'<source media="(max-width: 600px)" type="image/avif" {small}<source media="(width > 0px)" type="video/mp4" {small}'
                   f'<source type="image/avif" srcset="{IMG}/{base}.avif">')
    else:
        return img
    return f"<picture>{sources}{img}</picture>"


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
bello, then of bello doctor, in a clean container. At the end doctor asks: Add the Bello plugin to Codex and Claude Code? After Enter \
it is installed in both.">')}</div>"""

PARTS = [
    hero(IMG),
    card("feed-01-sponsors.webp", "Sponsors: CloudRift, a GPU grant for training the log distiller; and Neon."),
    card("feed-02-agents-light.webp", "Each model gets an efficient environment and only the tasks worthy of it. Works with Codex, Claude "
                                      "Code, Antigravity, OpenCode and Pi."),
    card("feed-03-stargazers.webp", "Starred by people from PayPal, Coinbase, Intuit, Revolut, Arcus Labs, D. E. Shaw, NAVER / LINE, "
                                   "Accenture, Sinovation Ventures, APC (now Schneider Electric) and Lowe's."),
    INSTALL,
    card("feed-05-roles.webp", "53.5% to 67.7%. Same model. Only by organizing an efficient team around it: the coder writes the code in a "
                              "copy of your project, the supervisor stops risky commands while it codes, the reviewer checks the result "
                              "against the task, the adversary tries to break whatever passed.", "how-it-works"),
    card("feed-05-features.webp", "Reads less. Waits less. A window with a test log closes down to the two lines of the one test that failed, "
                                 "and the lines that passed rise out of it and fade: 40 KB of log in, 4 KB out. Nothing rewritten. 22% "
                                 "cheaper. Smart Execution: your tests and your build run at the same time. On the left, without Bello, a grey "
                                 "creature knocks on a computer and keeps asking whether the types, the tests and the build are done. The screen "
                                 "says: Not yet. Every knock costs money, and when it says: Done, the creature is worn out: 42:26 min, $5.45. On "
                                 "the right, with Bello, a turquoise creature says: Do all three. Wake me after. It sleeps next to its computer, "
                                 "and the screen says: All done. 21:13 min, $3.81. 30% cheaper, up to 2× faster."),
    card("feed-05-saved.webp", "See what you saved. And what you could. A chat with one task: Add rate limiting. Run it with Bello. Bello works "
                              "for 2m 14s while a small map grows, then it says: Done. 2 problems found and fixed. Its card compares three "
                              "prices: $0.52 without Bello, $0.35 for this run and $0.32 for the next run, when the switch for shorter "
                              "test logs is on."),
    card("feed-06-runmap.webp", "The run map of a real run. Saved $0.172: 33% of what this run would have cost without Bello.", "watch-a-run"),
    card("feed-07-ask.webp", "Ask your agents what they did, what they are doing and what they will do next: click Bello on the map, ask a "
                            "question, and the answer points at the steps it used."),
    card("feed-08-sunrise.webp", "17 hours ahead of Codex Goal. Bello reaches Codex "
                                "Goal's best score at 5:05, Codex Goal reaches it at 22:19.", "results"),
    card("feed-09-table.webp", "3× more from the same subscription. Same quality. Each test without Bello first, then with it. Efficient Budget: "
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
