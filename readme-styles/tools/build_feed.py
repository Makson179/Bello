#!/usr/bin/env python3
"""Build the branch README as a feed of cards: Bello's README drawn as a website, one picture per section, in order.

    python3 build_feed.py   -> ../../README.md

The cards are drawn from readme-styles/feed/*.html:
    PNG:  python3 readme-styles/tools/render.py readme-styles/feed/feed-NN-name.html [--frame]
    GIF:  readme-styles/tools/make_gif.sh readme-styles/feed/feed-NN-name.html readme-styles/img/feed-NN-name.gif FPS DUR START
(feed-02-agents: 20 12 0, feed-04-install: 20 13 12; the intro: intro/intro-xai.html, 20 12 3.8).
"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
REPO = ROOT.parent

CARDS = [
    ("intro-xai.gif", "Bello. Build a cheaper, more reliable, better coding team from the models you already have."),
    ("feed-01-sponsors.png", "Sponsors: CloudRift, GPU compute for training Bello's log distiller; and Neon."),
    ("feed-02-agents.gif", "Supported coding agents: Codex and Claude Code subscriptions; Claude Agent, OpenCode and Antigravity "
                           "over ACP; Pi for API providers such as OpenAI, Anthropic and OpenRouter."),
    ("feed-03-stargazers.png", "Starred by people from Sinovation Ventures, NAVER / LINE, D. E. Shaw, PayPal, Coinbase, Accenture, "
                               "Intuit, Infosys, Lowe's and APC (now Schneider Electric). Not an endorsement by the companies."),
    ("feed-04-install.gif", "Install: pipx install bello, then bello doctor. Then add a model source: codex login, "
                            "bello runtime login claude-code, or bello runtime login <provider>."),
    ("feed-05-how.png", "How Bello runs a task: a coder in a disposable workspace, with a runtime supervisor, a completion "
                        "reviewer, an adversary and a log distiller around it."),
    ("feed-06-runmap.png", "The run map of a real run: one row per agent, its steps left to right."),
    ("feed-07-ask.png", "Click a step to see what happened in it, and ask Bello about the run."),
    ("feed-08-nethack.png", "NetHack: Bello in Goal mode with Claude Opus 5.5 set the state of the art, 56.628%. Against Codex Goal: "
                            "+42.18% best progression, 4.39 times sooner, 9.59% lower cost."),
    ("feed-09-models.png", "Four models, raw and with Bello: Luna 32.75% to 46.32%, Terra 31.75% to 41.24%, Sol 48.98% to 55.44%, "
                           "Astra 59.70% to 65.68%."),
    ("feed-10-tradeoffs.png", "Efficient Budget used 66.3% less of the weekly Codex limit; Sol Ultra C+A raised the mean score 26.41%; "
                              "Smart Execution cut cost 30.19% on Sonnet 5; the log distiller cut cost 22.0% on Astra XHigh."),
]

out = ["<!-- Preview: Bello's README as a website, one card per section (sources in readme-styles/feed). -->", ""]
for name, alt in CARDS:
    out.append(f'<p align="center"><img src="./readme-styles/img/{name}" width="100%" alt="{alt}"></p>')
    out.append("")
out.append('<p align="center"><sub>Превью README в виде карточек. Исходники карточек — '
           '<a href="./readme-styles/feed">readme-styles/feed</a>, сборка — <code>readme-styles/tools/build_feed.py</code>. '
           'Прежняя галерея стилей — <a href="./readme-styles/GALLERY.md">readme-styles/GALLERY.md</a>.</sub></p>')
(REPO / "README.md").write_text("\n".join(out) + "\n")
print("README.md written,", len(CARDS), "cards")
