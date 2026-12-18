#!/usr/bin/env python3
"""Build the branch README as a feed of cards: Bello's README drawn as a website, one picture per section, in order.

    python3 build_feed.py   -> ../../README.md

The cards are drawn from readme-styles/feed/*.html:
    PNG:  python3 readme-styles/tools/render.py readme-styles/feed/feed-NN-name.html [--frame]
    GIF:  readme-styles/tools/make_gif.sh readme-styles/feed/feed-NN-name.html readme-styles/img/feed-NN-name.gif FPS DUR START
(feed-02-agents 20 12 0, feed-03-stargazers 20 10 0, feed-04-install 20 13 12, feed-05-how 20 10 0, feed-07-ask 20 12 0;
 the intro: intro/intro-xai.html 20 12 3.8). Between two cards the README may carry markdown (the install commands).
"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
REPO = ROOT.parent

CARDS = [
    ("intro-xai.gif", "Bello. Build a cheaper, more reliable, better coding team from the models you already have."),
    ("feed-01-sponsors.png", "Sponsors: CloudRift, a GPU grant for training the log distiller; and Neon."),
    ("feed-02-agents.gif", "Any model, in its own harness: GPT runs in Codex and Claude in Claude Code. Supported: Codex and Claude Code "
                           "subscriptions; Claude Agent, OpenCode and Antigravity over ACP; Pi for API models from OpenAI, Anthropic, "
                           "OpenRouter and more."),
    ("feed-03-stargazers.gif", "Starred by people from PayPal, Coinbase, Intuit, Accenture, D. E. Shaw, NAVER / LINE, Infosys, "
                               "Sinovation Ventures, APC (now Schneider Electric) and Lowe's. Not an endorsement by the companies."),
    ("feed-04-install-head.png", "Install: two commands."),
    ("```bash\npipx install bello\nbello doctor\n```", None),
    ("feed-04-install.gif", "pipx install bello, then bello doctor, in a clean container: the real output."),
    ("feed-05-how.gif", "How it works: a coder writes the code in a disposable copy, the runtime supervisor watches the run, the log "
                        "distiller shortens tool output, the completion reviewer checks the result, the adversary tries to break it, "
                        "confirmed problems go back, and the patch goes to your project."),
    ("feed-06-runmap.png", "The run map of a real run. Saved $0.172: 33% of what this run would have cost without Bello."),
    ("feed-07-ask.gif", "Ask the run anything: click Bello on the map, ask a question, and the answer points at the steps it used."),
    ("feed-08-results.png", "3x more usage, same quality: Efficient Budget used 5.27% of the weekly Codex limit against 15.63% for Raw "
                            "GPT-5.6 Sol XHigh, with a mean score of 48.80% against 48.10%."),
    ("feed-09-results-more.png", "Every other test: higher with every model on ProgramBench (+13.6, +9.5, +6.5, +6.0 points); NetHack "
                                 "state of the art 56.628%, and against Codex Goal +42% best progression, 4.4x sooner, 9.6% lower "
                                 "cost; Sol Ultra with review and attack +26.41%; Smart Execution -30% cost and -50% time on Sonnet 5; "
                                 "the log distiller -22% cost on Astra XHigh; the supervisor alone +15.19%, +5.69%, +9.80%."),
]

out = ["<!-- Preview: Bello's README as a website, one card per section (sources in readme-styles/feed). -->", ""]
for name, alt in CARDS:
    if alt is None:          # a block of markdown between the cards: the install commands, so they can be copied
        out.append(name)
    else:
        out.append(f'<p align="center"><img src="./readme-styles/img/{name}" width="100%" alt="{alt}"></p>')
    out.append("")
out.append('<p align="center"><sub>Превью README в виде карточек. Исходники карточек — '
           '<a href="./readme-styles/feed">readme-styles/feed</a>, сборка — <code>readme-styles/tools/build_feed.py</code>. '
           'Прежняя галерея стилей — <a href="./readme-styles/GALLERY.md">readme-styles/GALLERY.md</a>.</sub></p>')
(REPO / "README.md").write_text("\n".join(out) + "\n")
print("README.md written,", sum(1 for _, a in CARDS if a), "cards")
