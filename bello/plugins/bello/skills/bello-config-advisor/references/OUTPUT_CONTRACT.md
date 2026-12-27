# Advice output contract

Return exactly one selected Bello setup as a concise, human-readable recommendation. The user should be able to understand the run without reading a `ProjectConfig` schema.

Use this structure:

```text
I recommend this Bello setup for `TASK.md`:

- Connection: the OpenAI subscription for all models below.
- Planning: no separate plan.
- Coding: GPT-6.2 Sol at high effort.
- Execution mode: normal speed.
- Smart Execution: on.
- Goal: off.
- NNC: on; it summarizes at 155,000 tokens and keeps a recent tail of about 24,800 tokens.
- Runtime supervision: GPT-6.2 Sol at medium effort, with cheap runtime triage enabled.
- Log distiller: on, with Bello's default model (downloaded once, about 599 MB, at the first run).
- Completion review: GPT-6.2 Sol at high effort may return work to the coder once.
- Adversarial testing: off.
- Revision coder: off.
- Sub-agents:
  - Coder: up to 2; default Terra high; allowed Terra medium/high/xhigh and Sol medium/high.
  - Completion reviewer: up to 2; default Terra high; allowed Terra medium/high/xhigh and Sol medium/high.
- Run map: off; `bello ui` opens it at any time.
- Workspace: keep existing state, do not clean the workspace, and use no protected paths.

If you approve, I can apply this configuration and run Bello.
```

Under the quality priority the three switch lines read, in this short form:

```text
- Smart Execution: on; in Bello's tests its score was a little lower on one of the two tested models.
- NNC: off; in Bello's tests the score was a little lower with it.
- Log distiller: off; in Bello's tests the score was a little lower with it.
```

These are shape examples, not presets. Populate them from the selected setup and omit irrelevant detail:

- Write the recommendation in the user's language.
- State the exact normalized project-root-relative task path.
- For planning, say either that no separate plan is needed or name the exact planner model, effort, and `PLAN.md` output. Planning is prepared before Bello and passed with `--plan`.
- State each of the four switches: runtime supervision, completion review, adversarial testing, and log distiller. Give the coder and each active model role as model plus effort and provider/billing route in compact readable terms. For example, distinguish Claude through the Claude Code subscription from Claude through OpenRouter. Do not bury that distinction in raw config keys. Mention Fast and cheap runtime triage in readable terms.
- If runtime is off, omit its dormant profile and state briefly that live supervision/triage is off with reduced protection; network remains inside the filesystem sandbox and outside-sandbox grants are unavailable. Do not imply C/A are disabled or equivalent live protection remains.
- State whether Goal is on or off (on when the task needs persistence toward a checkable objective; see [SELECTION_POLICY.md](SELECTION_POLICY.md)). When on, say that completion review is mandatory, that runtime supervision is mandatory unless Goal runtime is off (`goal_runtime: false`; then describe runtime as off, exactly as for any runtime-off setup), and that completion returns are unlimited, before and after any adversary pass, until the reviewer accepts, so the run's cost and time are not bounded by a return budget and Bello enforces no cap; the review schedule below then lists the adversary passes only.
- State whether Smart Execution is on or off; when off, name its blocker. Under the quality priority, when on, add the note on its score shown above. For a Windows native setup, state root-read permission when relevant; enabling it needs explicit consent to broad reads and does not grant broad writes. Do not imply advice itself changed permissions.
- State whether No Need For Context (NNC) is on or off. When on, give the compression threshold in tokens and the soft recent-tail target in tokens (`retain_tokens`, default 24,800; for a legacy `retain_percent` setting give the percentage and its derived token target); whole turns can make the actual tail larger. When off, name its blocker and omit dormant threshold/tail settings. Do not imply Goal or Smart Execution automatically enables NNC.
- For log distiller, say on with Bello's default model (downloaded once at first use, about 599 MB), on with the selected local override, or off with its blocker. Omit implementation and timeout details; do not imply a provider subscription, guaranteed savings, or that advice has already downloaded weights.
- Describe the review schedule as maximum allowed returns and adversary passes. For an adversarial schedule, state separately how many completion returns are allowed before the first adversary, how many adversary passes may run, and how many completion returns are allowed after each adversary pass. Make clear that a reviewer may accept earlier when that distinction matters.
- Adversary reports use the completion profile if completion is enabled, otherwise the adversary profile. Mention a report-processing profile only when it adds a role not already clear from the setup; do not add a redundant line for A-only or imply a hidden completion role.
- State whether revision coder is off; when it is on, give its model and effort. Never show its dormant profile when it is off.
- Describe sub-agents separately for each enabled parent role. Give maximum concurrency, the default child profile, and the allowed profile pool in compact prose. Do not show the policy object for a disabled role.
- If all sub-agent policies are disabled, say simply that sub-agents are off.
- State the run map in one line: off, with `bello ui` as the way to open it at any time; or on, opened in the browser or printed as a link, with the model that describes its steps, because that model only costs something while the map is on.
- Summarize `start_over`, `clean`, and `protected_path` as workspace behavior rather than raw fields.

Do not emit JSON, raw config keys, compatibility markers such as `review_limit_format`, dormant role profiles, disabled policy objects, zero-valued implementation fields, runtime-owned state, or a machine-readable advice wrapper. Do not include task analysis, internal reasoning, alternatives, cost or time estimates, quality predictions, model comparisons, sources, citations, confidence statements, or validation narration. The blocker named for a switch that is off, and the note on Smart Execution under the quality priority, are part of the setup, not internal reasoning: keep each to a few words.

Build one complete `ProjectConfig` internally, including every field required by [CONFIG_SCHEMA.md](CONFIG_SCHEMA.md), and validate it silently with `scripts/validate_config.py --file PRIVATE_CONFIG --catalog CATALOG`. When commands are allowed, also pass `--project-root PROJECT_ROOT --task-file TASK_FILE` so the validator checks that the internal config names the exact resolved task. If validation or a checked installed-version compatibility test fails, return only the concise blocker instead of a recommendation. When the user later approves the setup, reconstruct the same active setup from the recommendation, canonicalize hidden dormant fields according to [CONFIG_SCHEMA.md](CONFIG_SCHEMA.md), validate the complete config again, and do not silently change active profiles or the review schedule. Save it only with `bello config --apply`, `--check` first; if Bello exits non-zero, report its issues and stop.
