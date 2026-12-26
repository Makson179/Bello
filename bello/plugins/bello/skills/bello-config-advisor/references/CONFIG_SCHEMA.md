# Current Bello configuration schema

This reference targets Bello 0.9.2's user-facing `ProjectConfig`. The persistent file is `.supervisor/config.json`, but it also contains runtime state after a run starts. Never replace that file directly or feed it directly to the advisor validator; first extract the project settings with `scripts/inspect_config.py`. Save approved settings with `bello config --apply`, described under Current application limitation.

New configurations default the five parent roles to `openai-codex/gpt-6.3-astra` at `xhigh` (stored using the compatible bare `gpt-6.3-astra` alias). Existing partial configuration files use `gpt-6.2-sol` for roles they leave unset, and explicit selections are preserved. Default children and cheap runtime triage use `gpt-6-luna`. Recommendations use the current catalog and the role-fit guidance in `MODEL_ECONOMICS.md`. The complete shape below illustrates independently selectable fields, not a universal recommendation or the new-project defaults.

The inspector deliberately preserves valid dormant values such as saved review budgets, cheap-runtime preference, and a distiller path while their feature is off. Its `current_project_config` is for safe application after selection, not evidence for choosing the setup, and is not necessarily valid under the advisor's stricter canonical output policy. Overlay the selected switches and review fields, zero inactive budgets, and set cheap runtime false when runtime is off before running `validate_config.py`. The inspector checks source syntax, not model capabilities or bundle availability.

## Fully resolved shape

```json
{
  "review_limit_format": "explicit",
  "task": "TASK.md",
  "goal": false,
  "goal_adversary_after_returns": 0,
  "goal_runtime": true,
  "coder_mod": "openai-codex/gpt-6-luna",
  "revision_coder_enabled": false,
  "revision_coder_mod": "openai-codex/gpt-6-luna",
  "runtime_mod": "openai-codex/gpt-6-luna",
  "completion_mod": "openai-codex/gpt-6-luna",
  "adversary_mod": "openai-codex/gpt-6-luna",
  "coder_intelligence": "xhigh",
  "revision_coder_intelligence": "xhigh",
  "runtime_intelligence": "high",
  "completion_intelligence": "xhigh",
  "adversary_intelligence": "xhigh",
  "speed": "usual",
  "runtime_enabled": true,
  "async_tools": true,
  "no_need_for_context": {
    "enabled": false,
    "threshold_tokens": 244800,
    "retain_tokens": 24800
  },
  "windows_native_root_read": false,
  "cheap_runtime": true,
  "log_distiller": {
    "enabled": false,
    "model_path": null
  },
  "start_over": false,
  "completion_review": false,
  "adversary": false,
  "max_adversary_runs": 0,
  "max_completion_returns_before_adversary": 0,
  "max_completion_returns_after_adversary": 0,
  "clean": false,
  "protected_path": [],
  "multi_agent": {
    "enabled": false,
    "max_concurrent": 4,
    "default": {
      "model": "openai-codex/gpt-6-luna",
      "intelligence": "high"
    },
    "allowed": {
      "openai-codex/gpt-6-luna": ["medium", "high", "xhigh"],
      "openai-codex/gpt-6.1-terra": ["medium", "high"]
    }
  },
  "completion_multi_agent": {
    "enabled": false,
    "max_concurrent": 4,
    "default": {
      "model": "openai-codex/gpt-6-luna",
      "intelligence": "high"
    },
    "allowed": {
      "openai-codex/gpt-6-luna": ["medium", "high", "xhigh"],
      "openai-codex/gpt-6.1-terra": ["medium", "high"]
    }
  },
  "adversary_multi_agent": {
    "enabled": false,
    "max_concurrent": 4,
    "default": {
      "model": "openai-codex/gpt-6-luna",
      "intelligence": "high"
    },
    "allowed": {
      "openai-codex/gpt-6-luna": ["medium", "high", "xhigh"],
      "openai-codex/gpt-6.1-terra": ["medium", "high"]
    }
  }
}
```

Always include `"review_limit_format": "explicit"`. Without it, older zero-budget semantics are migrated to `"unlimited"`.

Complete recommendations include the shown root fields and both `log_distiller` fields. For compatibility, the validator also accepts older recommendations without `goal`, `goal_runtime`, `async_tools` and `windows_native_root_read`; `goal` and `windows_native_root_read` default to false, `goal_runtime` defaults to true, `async_tools` defaults to true (Smart Execution is on for a config that does not name it; a saved explicit false is kept), and each, when present, must be a Boolean. Sparse saved configs remain supported: missing `runtime_enabled` defaults to true; missing `log_distiller` or its fields defaults to `{"enabled": false, "model_path": null}`. Completion and adversary retain their own switches; neither is inferred from runtime or distiller.

## Providers, models, and effort

The JSON shape above is an illustration, not a preset. Choose models from the current `scripts/inspect_models.py` output. Pass the same catalog to `scripts/validate_config.py --catalog CATALOG` to check active role and child profiles. Its `hiddenModels` (rows with `hidden: true`, which Codex keeps out of its own model list) are never candidates; they are there so that a configuration that already uses one still validates and runs.

Use exact qualified identifiers:

| Route | Identifier form | Billing |
| --- | --- | --- |
| OpenAI subscription | `openai-codex/<model>` | Subscription usage |
| Claude Code subscription | `claude-code/<model>` | Subscription usage |
| ACP harness | `acp-<harness>/<model>` | The user's subscription in that harness |
| OpenAI API | `openai/<model>` | API |
| Anthropic API | `anthropic/<model>` | API |
| OpenRouter | `openrouter/<author>/<model>` | OpenRouter API |
| Other supported Pi provider | `<provider>/<model>` copied from the catalog | Provider API |

The first slash separates the provider; the remaining model ID may contain more slashes. Preserve case and the exact catalog identifier. Legacy bare `gpt-...` IDs map to `openai-codex` for compatibility, but new advice uses qualified IDs. Do not infer a billing route from the model's author.

The optional `api_fallback` key is an object for the roles `coder`, `revision_coder`, `runtime`, `completion`, `adversary` and `describer`. Its values are explicit API `provider/model` ids. A fallback is used only if the role's ACP route reports a sign-in problem or a limit, and every switch is visible.

Models, supported efforts, and service tiers are dynamic. Never use a fixed three-family whitelist or assign every provider the same effort values. Validate active settings against the supplied catalog; `off`, `minimal`, or `ultra` are legitimate only when that exact profile exposes them. A model whose catalog entry advertises no efforts (an empty `supportedEfforts`, for example Claude Haiku 4.5 in Claude Code) uses the effort value `default`, which sends no effort override; do not assign it an invented level. Native Codex and Claude Code also accept `default` for effort-enabled models and choose their engine default. Pi requires an advertised `defaultEffort` when its model exposes efforts. Preserve a saved `default` when a floating alias changes its resolved model; do not silently replace it with a higher effort. A missing catalog entry is unknown, not "no effort". Claude Code floating aliases (`claude-code/sonnet`, `claude-code/default`, ...) report `alias: true` and their current `resolvedModel`; prefer the exact id when the user wants a pinned model. Catalogue compatibility does not establish relative capability or remaining quota.

Dormant fields are still structurally required. Canonicalize disabled role profiles to a valid active profile, and disabled child policies to a valid one-profile pool, without displaying them. Their providers do not need separate authentication while unused. Every enabled child pool must contain its default profile and use available, supported models and efforts. Parents and children need not share a provider.

For price, speed, and quality evidence, use [MODEL_ECONOMICS.md](MODEL_ECONOMICS.md); the runtime catalog is not a performance ranking.

## Planning stage

Planning is an optional pre-run decision, not a `ProjectConfig` field. Never add `plan` or `plan_path` to the fully resolved JSON.

When a separate plan is recommended, use the host's supported planning workflow with the selected planner profile to create one advisory Markdown file and pass it at launch with `bello --task TASK.md --plan PLAN.md`. Bello does not create the plan. The initial coder must treat it as a working hypothesis, verify it against the repository, and deviate when implementation reveals facts or nuances the planner could not know. Do not create a replanning loop.

The plan must be a regular `.md` file inside the project root, distinct from the task, not named `AGENTS.md`, not a link or hardlink, and outside Bello runtime, cache, and dependency directories. In a Git repository it must be untracked and absent from reachable Git history. Bello stages a guarded copy for the initial coder, excludes it from the resulting patch, removes it before switching to a revision coder, and keeps completion review, adversary, and adversary-report normalization plan-blind.

## Runtime and log-distiller switches

`goal` (Boolean, default false) is an opt-in that keeps the run working toward the original task until its completion review accepts it. While it is true, completion review is mandatory and runtime supervision is mandatory unless `goal_runtime` is false (a saved `runtime_enabled: false` or `completion_review: false` is ignored for the run, so a Goal recommendation must set both to true; with `goal_runtime: false` it must set `completion_review: true` and `cheap_runtime: false`, while `runtime_enabled` is the dormant non-Goal preference and keeps its saved value) and completion-review returns are unlimited both before and after any adversary pass; the configured adversary pass count and prompt are unchanged. The completion reviewer returns work only for a concrete unmet requirement of the original task, and the coder is told to keep a `GOAL_MAP.md` of approaches tried, their results and untried ideas. Because the returns are unlimited, the number of review-and-repair cycles, and with it the run's cost and time, is not bounded by a return budget; Bello enforces no dollar or token cap. Goal never changes `async_tools`, the revision coder, `no_need_for_context` or the log distiller. Recommend it when the task needs persistence toward a checkable objective (see [SELECTION_POLICY.md](SELECTION_POLICY.md)), whether or not the user asked for it; during application, write the value of the approved recommendation.

`goal_adversary_after_returns` (non-negative integer, default `0`; Booleans are invalid) optionally schedules the first adversary while Goal completion review is still returning work. `0` preserves the default Goal schedule. With both Goal and adversary enabled, a positive value starts the first adversary after that many completion returns; an earlier completion accept starts it immediately. After the adversary, Goal completion returns remain unlimited until acceptance. This field never enables Goal or adversary and never changes `max_adversary_runs`; it is dormant if either switch is off or no adversary passes are configured. For up to three returns, one adversary, then completion until acceptance, use `goal: true`, `adversary: true`, `max_adversary_runs: 1`, and `goal_adversary_after_returns: 3`. Keep the two ordinary completion budgets `"unlimited"` in a Goal recommendation; the checkpoint is separate. Older configs may omit the field. Preserve saved values unless the user requests a change; `--goal-adversary-after-returns N` overrides it for one run, and an explicit `0` disables it.

`goal_runtime` (Boolean, default true) is Goal's own runtime-supervision switch; it is dormant when `goal` is false, where `runtime_enabled` alone decides. `true` keeps the default mandatory runtime supervision. `false` runs Goal with runtime off: no runtime agent, cheap-triage, runtime self-test or Goal progress review model calls and no non-binding Goal advisory, with exactly the execution policy and reduced protection of `runtime_enabled: false` described below (network inside the filesystem sandbox, no outside-sandbox escalation, no behavioral-readiness gate). As in any runtime-off run, the final patch also skips the name-based guesses for secret-like files and grading/hidden-looking paths; declared `protected_path` entries and controller/Git state stay protected, so declare hidden graders explicitly. Completion review stays mandatory with unlimited returns, successful coder turns still continue automatically, completion review still starts on the coder's readiness marker, and `goal_adversary_after_returns` still applies. Recommend `false` only when the user asks for Goal without runtime supervision (for example to avoid runtime model cost) and accepts the reduced protection. Older configs may omit the field. Preserve saved values unless the user requests a change; `--goal-runtime/--no-goal-runtime` selects it for a run and, like the other switches, is recorded for later runs (Bello prints a notice when a Goal run uses a saved `false`). The choice binds a started run: changing it requires a fresh run rather than recovery of the old one.

`async_tools` (Smart Execution) defaults on for new configurations, so a config that does not name it runs with it on; a saved explicit `false` is preserved, and `--async-tools/--no-async-tools` overrides it for one run. It is independent of runtime, reviews, goal, and distillation. It enables event-driven execution of independent tools for coder/reviewer threads and their children; it does not change models, billing routes, sandbox authority, or runtime's bounded wakeups. Choose it before starting a fresh run. Native Codex requires an explicitly compatible `bello_async_tools` build; do not treat an older selection-only helper as sufficient or silently substitute an engine. The advisor recommends it on unless no compatible build exists for a native Codex role on the user's platform.

`no_need_for_context` (No Need For Context) is an optional object with `enabled` (Boolean, default false), `threshold_tokens` (positive integer, default 244800), and `retain_tokens` (positive integer, default 24800, at most half of `threshold_tokens`, so a threshold below 49600 needs an explicit smaller `retain_tokens` or `retain_percent`). Legacy `retain_percent` (finite number greater than 0 and at most 50) is still accepted instead of `retain_tokens`; never supply both. Explicit saved percentage settings keep their existing meaning and are not converted. It works with the Pi, Claude Code subscription (Agent SDK) and native Codex engines and with ACP harnesses. When a coder, revision coder, completion or adversary thread (or a descendant; never runtime) reaches the input-token threshold, the older middle of its history is replaced by a plain-text summary, while the original task and instructions and the most recent whole turns, including complete tool-call and tool-result groups, are kept. `retain_tokens` is a soft target for that recent tail (24,800 with the defaults), not the final total context size; complete turns can exceed it. In legacy percentage mode the target remains `threshold_tokens * retain_percent / 100`. The configured threshold is honored exactly, never automatically lowered for model capacity or an SDK compaction trigger. Bello refuses a threshold below the minimum of any compacting role's engine (every role but the runtime supervisor, including child pools): Claude Code 40,000, native Codex 55,000, Pi 20,000, ACP harnesses 45,000 tokens, both in its configuration check and at run start. It also refuses a threshold the model cannot hold: native Codex refuses one above its usable window (95% of the model's window for current models) minus a 4,000-token summary reserve and a 4,096-token margin, 250,304 for a 272,000-token window; Pi requires the threshold to fit the context window minus the model's output allowance (16,384 when unreported) and 4,096; Claude Code refuses a threshold above the context window minus the larger of 8,192 and 5% of the window, and sends a summary request only when the summarizer session's own context, the summary prompt (the history being summarized) plus a quarter of it as margin, a 64,000-token output allowance and an 8,192-token margin fit the window. ACP harnesses have no such capacity check; Bello turns their own automatic compaction off where it can. An unusable summary (empty, refusal-only or truncated) is rejected and the original history is kept. It adds no sandbox, approval or escalation rules: permissions are exactly those of a run without it. Choose it before a fresh run. Native Codex requires a compatible build. Older recommendations may omit this object; explicit saved thresholds and retention modes remain unchanged. The advisor recommends it on, with a threshold and tail chosen for the selected models as described in [SELECTION_POLICY.md](SELECTION_POLICY.md), unless a named blocker there applies.

`windows_native_root_read` defaults off. It is an explicit Windows native-Codex opt-in to read the workspace's drive/share root while writes stay scoped and known private controller/Codex homes remain denied. Enable it only with the user's explicit consent to that broader read scope; never infer consent from a request to make Windows work. Other platforms and engines ignore it. Changing saved-thread consent requires a fresh run. Preserve an existing setting during application unless changing it was authorized.

`runtime_enabled`, `completion_review`, `adversary`, and `log_distiller.enabled` are four independent Booleans. Any combination is supported, subject to each feature's own model, budget, or backend requirements.

Runtime supervision defaults on. With `runtime_enabled: false`, use `cheap_runtime: false`: no runtime agent, cheap-triage calls, runtime self-tests, semantic approval decisions, steering, or behavioral-readiness gate runs. User messages go directly to the coder; separately enabled completion and adversary checks still run. This is a lower-protection mode, not equivalent live supervision for less cost. Filesystem sandboxing, protected paths, protocol/lifecycle checks, snapshot integrity, child lifecycle handling, and final-patch handling remain. Network access is preauthorized inside the filesystem sandbox; unsupported outside-sandbox requests are denied without a hidden approval model or automatic `danger-full-access` grant.

Log distiller defaults off. It selects original excerpts from eligible coder and coder-child tool output on local CPU; it is not a generative summary or another provider/model role. Unchanged logs remain available to the controller as evidence. The advisor recommends it on unless a named blocker in [SELECTION_POLICY.md](SELECTION_POLICY.md) applies, and does not promise a saving. Each request has a 300-second total deadline including queue time; failures, timeouts, or unusable selections retain the ordinary bounded result.

`log_distiller` contains exactly `enabled` (Boolean) and `model_path` (non-empty local folder path or null). With `enabled: true` and `model_path: null`, an approved run downloads Bello's pinned default model from Hugging Face (about 599 MB) once and reuses the cache, including offline. An explicit path selects a local compatible bundle instead; relative paths resolve from the project root. A disabled saved path may remain dormant. The advisor validator accepts the default without downloading it; for an explicit path it checks manifest compatibility and required local files without loading/hashing weights or making provider calls. This does not prove runtime readiness: `log-distiller` dependencies must be installed, and subscription Codex needs its compatible selection-hook executable. On supported platforms an approved run prepares that pinned helper automatically in Bello's cache, without changing global Codex; other platforms require an explicit compatible build. Report unmet setup requirements without installing or downloading anything during advice. The worker verifies checkpoint hashes and tensors at use.

Changed runtime/distiller settings require a fresh run when persisted threads have a different tool contract. Do not silently resume with altered policy, clear history, or restart without authorization. An ordinary transport restart or revision-coder switch within a run retains the run's selected settings.

## Run map

`run_map` (`"open"`, `"link"` or `"off"`; `"off"` by default since 0.9.1) decides whether each run starts its live map, a local read-only page. `open` prints its link and opens it in the browser once the run has started; `link` only prints the link. It changes nothing in the run itself. The field is optional and a missing one means `off`; during application, write the approved value, `off` included, because `bello config --apply` keeps a saved value it is not given. An `open` that Bello 0.9.0 wrote into every config by itself is read as `off`. `bello ui` opens the map of a running or finished run at any time, whatever this field says. For one run `--ui/--no-ui` and `--no-open` decide; without them `BELLO_UI` comes before the saved value.

`describer` is an optional object for the map's own model, which names the map's steps in plain words: `enabled` (Boolean, default true), `model` (a model id or null, the default) and `effort` (default `medium`). With `model: null` it is `claude-code/claude-sonnet-5-5` when runtime supervision runs on Claude Code, otherwise the runtime model. It only costs something while the map is on, or when the user runs `bello describe` for a finished run. Omit it unless the user wants another model or no descriptions; `--describer/--no-describer` decides for one run.

The advisor recommends the map only when the user wants to watch or follow the run (see [SELECTION_POLICY.md](SELECTION_POLICY.md)).

## Review scheduler semantics

Completion and adversary have independent switches and three budgets; runtime may be on or off for any final-review schedule. The following modes are frequent baselines, not a closed menu:

| Mode | `completion_review` | `adversary` | Returns before A | A passes | Returns after A |
| --- | --- | --- | ---: | ---: | ---: |
| No final review | `false` | `false` | 0 | 0 | 0 |
| `C` | `true` | `false` | 1 | 0 | 0 |
| `A` | `false` | `true` | 0 | 1 | 0 |
| `C+A` | `true` | `true` | 1 | 1 | 0 |

For `A`, completion is genuinely off; there is no hidden completion-model requirement. No final review with runtime on is often called `runtime-only`; with runtime off, the coder has no semantic supervisor or final reviewer. These modes describe bounded opportunities, not guaranteed literal model-call sequences.

The underlying values remain a general scheduler. Select a custom schedule whenever concrete task evidence or an explicit user preference justifies it; there is no need to prove that every baseline fails first. Every additional return or adversary pass should have a distinct reason and an acknowledged time cost.

- With `completion_review: false`, set both completion-return budgets to `0`. Keep the independently selected adversary switch and pass budget.
- With `completion_review: true` and `adversary: false`, `max_completion_returns_before_adversary` is the maximum number of completion-review **return decisions** before Bello completes after the coder's next readiness. Set adversary runs and post-adversary returns to `0`.
- With both switches true, `max_completion_returns_before_adversary` bounds completion-review returns before the first adversary. An earlier completion accept starts the adversary immediately; reaching the return limit also starts it without another completion-review call.
- `max_adversary_runs` is the maximum number of adversary passes. It must be positive when adversary is active.
- `max_completion_returns_after_adversary` bounds completion-review returns after each adversary pass. At the limit Bello starts another remaining adversary pass or completes after the final pass. An earlier completion accept advances immediately.
- Every adversary report is separately processed by `adv_report_controller`, using the completion profile when completion is enabled, otherwise the adversary profile. Its normalization call is not itself one of the completion-return budget units, but it adds cost and time and can return a genuine finding to the coder. A-only completes after a no-finding report or exhaustion of its pass budget following coder repair; it does not claim completion-review acceptance.

Each return budget accepts any supported non-negative integer or `"unlimited"`; adversary runs accept any non-negative integer. Therefore schedules commonly abbreviated as `2C+A`, `C+A+C`, repeated adversary cycles, and many other combinations are expressible. These abbreviations describe configured opportunities, not a guaranteed literal call sequence: reviewers may accept early, an adversary may find nothing, or a finding may send the coder back into the loop.

A zero pre-adversary budget with a positive adversary budget skips the preceding completion-review call. Always keep `"review_limit_format": "explicit"`; otherwise legacy loading can reinterpret zero limits as unlimited.

## Revision-coder semantics

`revision_coder_enabled`, `revision_coder_mod`, and `revision_coder_intelligence` configure an optional one-time profile switch for review-driven repair:

- With `revision_coder_enabled: false`, completion-review and normalized adversary findings are delivered to the current coder thread.
- With `revision_coder_enabled: true`, the first completion-review return or the first finding returned by `adv_report_controller` quiesces the current coder tree and starts one fresh coder thread with the configured revision model and effort. This planned switch is not a health restart and does not consume the health-restart budget. Later reviewer findings and runtime steering reuse that revision thread; Bello does not create a new revision thread for each stage.
- The revision coder works in the same candidate workspace and receives the persisted handoff plus the triggering reviewer feedback. It uses the coder's `multi_agent` policy; there is no separate revision-coder multi-agent object.
- The revision profile is dormant when no reviewer finding is returned, including any schedule with neither completion nor adversary. It may be enabled for A-only regardless of runtime. Any available supported provider/model profile remains eligible, including a different provider from the initial coder.

The model and effort fields remain structurally required even while the switch is disabled. When omitted from a sparse saved config, Bello defaults the revision model to the selected coder model and its effort to the selected coder effort.

## Multi-agent invariants

Bello has three independent multi-agent policy objects with the same shape:

- `multi_agent` controls the initial coder and, after a profile switch, the revision coder;
- `completion_multi_agent` controls only completion-review threads;
- `adversary_multi_agent` controls only adversary threads.

For every object, `max_concurrent` is a positive integer. The default child model/effort pair must appear in that object's `allowed` map, and every allowed effort must be valid for its model. Enabling or editing one policy does not change either of the other two.

The advisor owns each role's `enabled` recommendation: it must choose `true` or `false` from the task evidence and user constraints rather than passively preserving the baseline switch. A `false` recommendation still carries a structurally valid child policy, but those child-policy values are dormant.

Coder children may perform bounded implementation or investigation work. Completion-review children may inspect independent requirements, modules, or validation questions, while the parent completion reviewer retains the final accept-or-return judgment. Adversary children may probe independent attack surfaces or failure hypotheses, while the parent adversary retains the final report judgment. Reviewer delegation is one child level deep, and the parent independently verifies relevant child findings.

Runtime supervision and `adv_report_controller` do not have multi-agent policy objects. In particular, `completion_multi_agent` is not used by adversary-report normalization. It is dormant in an adversary-only (`A`) schedule because that schedule has no completion-review call; `adversary_multi_agent` may still be active for its adversary pass.

This illustrates a child policy shape, not a required default or provider choice:

```json
{
  "enabled": true,
  "max_concurrent": 2,
  "default": {
    "model": "openai-codex/gpt-6-luna",
    "intelligence": "high"
  },
  "allowed": {
    "openai-codex/gpt-6-luna": ["medium", "high", "xhigh"],
    "openai-codex/gpt-6.1-terra": ["medium", "high"]
  }
}
```

For any enabled policy, set `max_concurrent` to the number of named independent workstreams, normally no more than four. Do not add expensive child profiles without a task-specific reason. Child and parent profiles are chosen independently; an inexpensive model may be used in either when it is sufficient.

## Task path

The advisor always owns `task` in its returned recommendation. Resolve the current task independently of any saved Bello configuration, require it to be a regular file inside the project root, and emit its normalized project-root-relative path with `/` separators. `task` must never be `null`, empty, absolute, drive-relative, UNC, contain `..`, or retain a temporary-workspace prefix. A nested path such as `tasks/TASK.md` is valid.

The inspector may return `task: null` as a baseline when the saved configuration has no task. Before validating or returning advice, replace that baseline with the current resolved task path. When command execution is allowed, pass `--catalog`, `--project-root`, and `--task-file` to `scripts/validate_config.py` so it can verify that the JSON names the exact input file.

## Safe project-field defaults

- `start_over`: emit `false` for advice. It controls Bello history/recovery state and may be changed only when the user explicitly requests it during apply.
- `clean`: emit `false`; use `true` only after the user confirms that this run's workspace is disposable.
- `protected_path`: derive only from an explicit task requirement or user preference; otherwise emit `[]`. Bello denies both reads and writes to these roots, so this is not a read-only-file mechanism. Do not add the task file, whose integrity Bello already checks, or a reference executable that the task requires the coder to use. Bello also removes these roots from every commit in the coder's copy of the Git history; that copy's commit ids then differ from the project's and each commit message ends with `Bello-original-commit: <original id>`.
- `speed`: use `usual` unless the speed priority applies (see [SELECTION_POLICY.md](SELECTION_POLICY.md)); `fast` requests the `priority` service tier, not a universal speed boost. It affects coder, active revision coder, runtime, completion/report-controller, and applicable child turns. Use it only when all affected profiles expose that tier. In particular, do not assume the official Claude Code backend accepts Bello's Fast setting.

`cheap_runtime` is a Boolean, canonicalized to false when runtime is off. The default triage route is `openai-codex/gpt-6-luna`; `BELLO_RUNTIME_TRIAGE_MODEL` is an advanced existing model override. There is no separate triage model/effort field in `ProjectConfig`. Bello explicitly sends `medium` for that default Luna model (qualified or bare ID); for a different model override it omits the effort and uses the engine default. Enable triage only when runtime is on and its effective route is available and allowed by the user's preferences. For a Claude-only setup without that route, choose `false`; do not invent an extra subscription or a saved field. Do not choose a separate triage effort or change environment overrides just to make a recommendation work.

The validator uses that default triage route. If an existing `BELLO_RUNTIME_TRIAGE_MODEL` override has been explicitly verified, pass its exact qualified ID with `--triage-model`; that option validates the existing route and does not configure or change it.

## Current application limitation

The current run CLI exposes initial-coder, runtime, completion, and adversary models and efforts; `--goal/--no-goal`; `--goal-runtime/--no-goal-runtime` (Goal's runtime switch, ignored while goal is off); `--runtime/--no-runtime` (ignored while goal is on); `--async-tools/--no-async-tools`; `--no-need-for-context/--no-no-need-for-context` with `--context-threshold-tokens` and either `--context-retain-tokens` or legacy `--context-retain-percent` (mutually exclusive); review/adversary toggles; `--log-distiller/--no-log-distiller` and `--distiller-model PATH`; the run map's `--ui/--no-ui`, `--no-open` and `--describer/--no-describer`; adversary count; speed; task; an optional private `--plan PATH`; start-over; clean; and protected paths. These one-run flags override the corresponding saved values for that run. A started run records the switches it actually used (runtime, Smart Execution, Goal and its runtime switch, context compaction, log distiller) in `.supervisor/config.json`, which `bello` reads as the saved configuration next time; change them back with `bello config` or an explicit flag. `--plan` has no persistent config counterpart and applies only to that run.

It does not expose Windows native root-read, revision-coder enablement/model/effort, cheap runtime, completion-return budgets, or any of the three multi-agent policy objects as one-run flags. Those fields require the saved configuration: `bello config --apply` or the interactive `bello config` editor. A one-run initial-coder override does not implicitly rewrite the persisted revision-coder profile.

`bello config --apply FILE` (`-` reads stdin) saves a full or partial JSON object with the keys of the shape above, plus `describer`, `run_map` and `api_fallback`; unknown keys and legacy aliases such as `coder_model` or `fast` are refused. Values replace the saved ones and nested objects merge field by field (an `allowed` map is replaced whole; a `null` `api_fallback` role removes it). A model given without its effort keeps the saved effort when the live catalog offers it for that model, else the nearest lower one, as the editor does, and prints a note. It validates against the live catalog exactly as the editor does, and writes nothing on an error or when discovery fails; `--check` validates and writes nothing. It keeps runtime-owned state, refuses while a run owns the project, and keeps the saved `start_over` and `protected_path`: a different value is refused and is changed in the interactive editor or with a run flag. Exit codes: 0 saved or valid, 1 invalid or refused, 2 malformed input.

The 0.9.2 `bello-delegate` helper starts the installed Bello with the already selected saved configuration and explicitly approved task/plan paths. It does not select models or apply configuration itself. Finish the authorized configuration step before delegating the launch; do not silently drop settings to fit an older plugin.
