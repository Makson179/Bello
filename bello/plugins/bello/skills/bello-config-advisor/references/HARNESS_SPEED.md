# Harness speed (measured December 16, 2026)

This is maintained harness information about Bello's own engines, measured by Bello's maintainers on made-up projects and updated with the skill. It is not evidence from the user's project: the rule against using the user's project tests, CI, Bello benchmark outcomes, previous runs, telemetry and saved configuration still applies there. Use it to weigh how much time a harness adds around its model, next to the model information in [MODEL_ECONOMICS.md](MODEL_ECONOMICS.md). Every number is a measured value under the conditions below, not a forecast for the user's task. Refresh this file when a harness version, Bello's start-up checks or a switch's implementation changes.

## Conditions

- Records: Bello's two live test series of December 16, 2026: `e2e-1216` (17 runs with a coder session) and `matrix-1216` (57 runs, a pairwise matrix over the engines of every role, child pools and switches). Times come from each run's activity log; launch times from the start command, to the second.
- Machine: one Apple M3 Pro Mac (11 cores, 18 GB memory, macOS 27.2), up to three Bello runs at once with their sub-agents; matrix runs at `nice 10`.
- Versions: Bello 0.9.0 release candidate; native Codex 0.177.4 candidate build (Bello installs its pinned 0.161.0 helper by default); Claude Code CLI 2.1.347 (Bello-managed); OpenCode 1.19.6; Claude Agent ACP adapter 0.117.1; Antigravity CLI (version not recorded); Bello's pinned Pi runtime with `gpt-6-luna` through an OpenAI-compatible API gateway (an API route, not a subscription).
- Models, unless a row says otherwise: native Codex `openai-codex/gpt-6-luna`; Claude Code `claude-code/claude-haiku-5-5`; ACP Claude Agent `acp-claude/haiku` (the harness's alias, which its catalog labels Haiku 5.5; the exact model id was not recorded); ACP OpenCode `acp-opencode/openai/gpt-6-luna`; ACP Antigravity `acp-antigravity/gemini-4-hydrogen`; Pi `gpt-6-luna` through the gateway.
- Effort: coder `medium`; in the matrix runtime, reviewers and children `low`.
- Tasks: the same five short Python and Node tasks for every harness (add a CLI option with tests, fix an off-by-one or a sign bug and add a regression test), each sized at "a few minutes".
- Design: Smart Execution, log distiller, NNC, Goal, the other roles' engines and child pools varied pairwise. Coders with a child pool were told to spawn one child per pool model, matrix runs with runtime on received one user message during the coder's work (three of them twice; three stalled runs also got an idle reminder), and some runs required the first review to return the work once. In `e2e-1216` two runs received a user message. These factors are spread over the coder harnesses, not removed; the fitted effects below quantify them.

Cells show the median, the interquartile range in brackets and the number of measurements in parentheses; with fewer than five measurements they list the values.

## Start-up

| Harness, model | Coder session start → first coder event (s) | `bello` launch → first coder event, runtime off (s) | Same, runtime on (s) |
| --- | --- | --- | --- |
| native Codex, gpt-6-luna | 2.2 [2.0–2.7] (14) | 17, 20 (2) | 19 [14–25] (12) |
| Claude Code, claude-haiku-5-5 | 1.7 [1.6–1.8] (18) | 8.2 [6.5–16] (7) | 22 [15–25] (11) |
| Claude Code, claude-sonnet-5-5 | 1.8, 2.1, 2.1, 2.2 (4) | - | 12, 13, 16 (3) |
| ACP Claude Agent, haiku | 2.2 [2.1–2.2] (15) | 15 [14–17] (6) | 19 [17–22] (9) |
| ACP OpenCode, openai/gpt-6-luna | 4.6 [3.2–5.3] (13) | 18, 19, 22, 24 (4) | 23 [17–27] (9) |
| ACP Antigravity, gemini-4-hydrogen | 3.7, 6.0 (2) | 13 (1) | 18 (1) |
| Pi through the API gateway, gpt-6-luna | 0.6, 0.7, 1.0 (3) | - | 5.3, 7.3, 7.5 (3) |

- The first coder event is the first item the harness reports: native Codex and Pi report a message when it starts streaming; Claude Code and ACP harnesses report a tool call when it starts and a message when it is complete.
- Before the coder starts, Bello checks every engine that any role or child pool uses and, with runtime on, runs the runtime self-test on the runtime's model. With runtime off, configurations without native Codex and ACP Claude Agent reached the coder session 3.2–4.9 s after Bello started (5 runs); configurations with either of them in any role or pool took 9.4–16.5 s (15 runs). The map's describer, which Bello does not check before the run, is not counted.
- Runs that used one engine for every role, with runtime on, reached the coder session after: Pi 3.8–5.3 s (2), Claude Code 5.6–9.1 s (5), ACP OpenCode 9.1–10.2 s (3), native Codex 10.6–14.2 s (6), ACP Claude Agent 12.8–15.3 s (2), ACP Antigravity 13.0 s (1).
- From the launch of `bello` to Bello's own start took 1.2 s [0.9–1.4] (73), included in the launch columns.

## Coder work on the five short tasks

| Harness, model | First coder turn (s) | Coder session start → first readiness claim (s) | Later coder turns (s) |
| --- | --- | --- | --- |
| native Codex, gpt-6-luna | 73 [47–93] (11) | 73 [47–93] (11) | 4.6, 5.0 (2) |
| Claude Code, claude-haiku-5-5 | 39 [31–48] (16) | 39 [31–48] (16) | 3.0, 7.3, 9.8 (3) |
| Claude Code, claude-sonnet-5-5 | 30 (1) | 30 (1) | 3.2 (1) |
| ACP Claude Agent, haiku | 32 [28–40] (13) | 32 [27–63] (12) | 4.9 [3.2–6.5] (7) |
| ACP OpenCode, openai/gpt-6-luna | 63 [48–107] (12) | 83 [48–109] (12) | 15 [11–18] (12) |
| ACP OpenCode, openai/gpt-6.2-sol | 35, 37 (2, one task) | 35, 37 (2) | - |
| ACP Antigravity, gemini-4-hydrogen | 22, 29 (2) | 22, 29 (2) | - |
| Pi through the API gateway, gpt-6-luna | 12, 44 (2) | 12, 44 (2) | - |

- 53 of the 58 coders that claimed readiness on these tasks did so at the end of their first turn. Every later turn started with a delivered message or a returned review; how a harness turns a delivered message into turns differs, so compare first-turn and readiness times rather than turn counts.
- Medium tasks ran on no two harnesses with the same model, so they compare no harnesses (coder session start → first readiness claim). On a multi-step Python package task (a fix, two features, an 80-second slow suite, an 80-second build and a local publish): native Codex gpt-6.3-astra 221 and 244 s, gpt-6.2-sol 367 s; on the same task with three more steps, gpt-6-luna 385 s, and with six more steps 1,393 s; on its Node counterpart, Claude Code claude-sonnet-5-5 171 s.

## Review stages and child jobs (matrix runs on the five short tasks, effort low)

| Harness, model | Completion review (s) | Adversary pass (s) | Adversary report normalization (s) | Runtime review (s) | Child job, spawn → result (s) |
| --- | --- | --- | --- | --- | --- |
| native Codex, gpt-6-luna | 29 [26–32] (18) | 22 [20–25] (6) | 11 [9–13] (10) | 5.6 [5.4–6.6] (13) | 7.8 [6.6–15] (23) |
| Claude Code, claude-haiku-5-5 | 18 [16–22] (9) | 20 [16–22] (8) | 7.5 [7.0–8.5] (5) | 5.8 [5.6–6.5] (14) | 6.4 [5.5–9.8] (15) |
| ACP Claude Agent, haiku | 20 [16–21] (18) | 18 [17–19] (7) | 6.9 [6.0–7.7] (7) | 4.0 [2.8–5.6] (21) | 5.9 [4.5–37] (17) |
| ACP OpenCode, openai/gpt-6-luna | 26 [24–27] (14) | 14 [8–14] (7) | 16 [12–17] (7) | 5.3 [5.0–5.6] (13) | 6.5 [5.7–8.3] (29) |
| ACP Antigravity, gemini-4-hydrogen | 16 [12–20] (8) | 27, 84, 90 (3) | 8.0, 9.0, 11 (3) | 5.8 [5.6–8.4] (7) | 7.7 [5.7–13] (14) |
| Pi through the API gateway, gpt-6-luna | 12, 14 (2) | 8.6, 8.7 (2) | 6.9 (1) | 2.5, 3.3, 3.7 (3) | 3.8 [2.6–4.5] (5) |

Each stage includes starting its own session; reviews that ended in an error are left out. A child job was a bounded read-only question about one file. Cheap triage on its default route (native Codex `gpt-6-luna`, which Bello runs at `medium`) took 2.9 s [2.8–3.1] (5) per check; other triage routes need an environment override and are not listed.

## Other effects measured on the same runs

- Whole run on a short task, all harnesses together, from launch to the last event, completed runs: no final review 41 s [34–46] (8); adversary only 73, 99, 100, 137 s (4); completion review only 117 s [73–184] (8); completion review and adversary 190 s [161–255] (28). Reviews run one after another with the coder; each return adds a coder repair and another review.
- A log-linear fit over the 58 short-task runs with a readiness claim (controlling for harness, task and the other factors in the list) gives these factors on the time to the first readiness claim: log distiller on ×1.9 (95% interval ×1.5–2.5; ×1.7 without the one 540-second run), each child spawned before the claim ×1.34 (×1.17–1.53), each message delivered to the coder before the claim ×1.27 (×1.10–1.47), Smart Execution on ×1.12 (×0.88–1.42, not distinguishable from no effect). The runs shared the machine, and the distiller selects on the local CPU, so a run alone may lose less time.
- OpenCode and Antigravity report no token usage to Bello, so their runs have no recorded usage or cost.

## What the records support

- Same model on two harnesses, `gpt-6-luna`: native Codex and ACP OpenCode took 73 and 83 s to the first readiness claim with overlapping ranges, so no task-time difference is measured. Native Codex reported its first event sooner (2.2 against 4.6 s); review stages were mixed (completion 29 against 26 s, adversary 22 against 14 s, normalization 11 against 16 s).
- Claude Code (`claude-haiku-5-5`) and ACP Claude Agent (`haiku`, labeled Haiku 5.5): 39 and 32 s to the first readiness claim with overlapping ranges and review stages within a few seconds of each other. Claude Code starts sooner (first event 1.7 against 2.2 s; with runtime off 6–8 s from launch when the configuration had no native Codex or ACP Claude Agent, against 13–20 s for ACP Claude Agent coders). That both ran the same model version is not established.
- Across models, the two Claude haiku harnesses reached the first readiness claim in about half the time of the two `gpt-6-luna` harnesses on the same tasks and effort. With the same-model pairs showing no task-time difference, this points to the model rather than the harness; the records cannot test it directly.

## What the records cannot compare fairly

Each item names the smallest measurement that would make the comparison fair. Unless an item says otherwise it means the five short tasks above, coder effort medium, runtime, reviews and child pools off, Smart Execution on, distiller and NNC off, one run at a time on one machine, and the same settings on both sides; no such runs were made for this reference.

- **Pi**: three coder runs on three different tasks, all through one API gateway, which then refused further requests, so the matrix has no Pi coder. Its fast figures cannot be separated from that gateway. Measurement: the five tasks on Pi and on native Codex or Claude Code with the same model family and effort, 10 runs.
- **ACP Antigravity**: one model that no other harness offers, two coder runs, three adversary passes with a wide spread; its subscription quota ran out during the matrix. Harness and model cannot be separated. Measurement: the five tasks on Antigravity with the default settings above, 5 runs, for a model-plus-harness figure; a harness comparison needs a model that another harness also serves.
- **ACP Claude Agent against Claude Code**: the records name the alias `haiku`, not the exact model id. Measurement: the five tasks on both harnesses with one exact model id that both list, 10 runs.
- **Native Codex as installed by default**: the runs used a 0.177.4 candidate build, while Bello installs its pinned 0.161.0 helper. Measurement: the five tasks on the pinned helper and on the candidate, same model and settings, 10 runs.
- **Higher efforts and longer tasks**: every coder in the table ran at medium effort on short tasks, and the medium tasks never ran one model on two harnesses. Measurement: one medium task on each harness pair with the same model at high effort, three runs per side, 6 runs per pair.
- **Fast tier**: no run used `speed: fast`. Measurement: the five tasks on native Codex with `fast` and with `usual`, same model and effort, 10 runs.
- **Distiller without concurrency**: the distiller factor above comes from runs that shared the CPU with other runs. Measurement: the five tasks on one harness with the distiller on and off, one run at a time, 10 runs.
- **NNC compaction time**: none of the five short tasks reached a compaction threshold. Outside them, a native Codex completion review (gpt-6.2-sol, medium, threshold 50,000) compacted three times in 39–53 s each, and test runs with deliberately tiny thresholds compacted on Claude Code (16 times at 6,000 tokens) and Pi (once at 9,000), below today's minimums. Measurement: one long task per harness with a threshold at its minimum that it crosses once, 1 run per harness.
