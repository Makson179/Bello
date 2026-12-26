# Selection policy

Derive the objective from the user's request. Cost, expected quality, and time are separate axes. A request such as “cheaper,” “as strong as practical,” or “finish sooner” is part of the input and should visibly change the recommendation. When the user states no priority, seek low whole-trajectory cost while retaining strong expected quality.

## Priority rules

Resolve the request to one priority before choosing anything else. Read it from the user's own words in the conversation, including the message that asked for this advice, not only from arguments passed to the skill:

- **Speed:** the user wants the result soon (“fast,” “quickly,” “urgent,” a near deadline).
- **Cost:** the user wants to spend little (“cheap,” “keep the cost low,” “on a budget,” “save my limits”), even when they also accept a slower run.
- **Quality:** the user wants the strongest or most reliable result (“best possible,” “thorough,” “must not break”).
- **No stated priority:** aim for the lowest whole-run cost that still has strong expected quality.

When the user ranks several, the first one decides and the next one breaks ties. Hard constraints such as connections, providers, a budget, or a deadline apply under every priority. Ask one focused question only when two priorities are named without an order and they lead to different setups.

Then apply that priority's rules to every decision. Wherever the user's connections leave a choice, two different priorities must produce visibly different setups; do not fall back to one generic profile. Model positioning comes from [MODEL_ECONOMICS.md](MODEL_ECONOMICS.md) and harness overhead from [HARNESS_SPEED.md](HARNESS_SPEED.md). Rules elsewhere in this policy (the planner floor, revision limits, the independence of the switches) still bind.

### Speed

- **Harness:** put as many roles as possible on one engine; never add an engine only for one child pool or one review when an engine already in the setup serves a sufficient model. For Claude models use Claude Code rather than ACP Claude Agent. For an OpenAI model, native Codex and ACP OpenCode showed no measured difference in task time; use the one the other roles already need.
- **Coder:** the fastest model that can still form the central solution, at the lowest effort that keeps that likely (usually `low` or `medium`). Take model speed from [MODEL_ECONOMICS.md](MODEL_ECONOMICS.md); in [HARNESS_SPEED.md](HARNESS_SPEED.md) the model mattered more than the harness for task time.
- **Revision coder:** off.
- **Runtime:** on, a fast inexpensive model at `low`, with cheap triage only when its route runs on an engine the setup already uses.
- **Reviewers:** a fast model at `low` or `medium`.
- **Review schedule:** runtime-only when the coder can validate a local change directly; otherwise `C` with one return. No adversary unless a named attack surface could break the result.
- **Planning:** no separate plan unless it saves more execution time than it takes.
- **Sub-agents:** off for a small task, where each child spawned before the readiness claim lengthened the coder's time in [HARNESS_SPEED.md](HARNESS_SPEED.md). For a larger task, coder children only for independent pieces that run in parallel and take longer than a child's start-up, `max_concurrent` equal to their number (at most four), a fast child profile at `low`; completion and adversary children off.
- **Speed tier:** `fast` when every affected profile and allowed child exposes Bello's Fast setting; it uses more of the user's usage or balance, which this priority accepts unless the user also set a budget. Otherwise `usual`.
- **Switches:** Smart Execution on; log distiller off with the measured delay named as its blocker; NNC on with the speed threshold below.

### Cost

- **Harness:** the routes the user already pays for, keeping each role's billing intent; subscriptions use included usage, API routes use balance, and neither is free. When the user wants to see what a run consumed, prefer harnesses that report token usage: OpenCode and Antigravity report none.
- **Coder:** the cheapest model likely to form the central solution, at `medium`; `low` only for a trivial change with a nearby analogue.
- **Revision coder:** on with a cheaper profile when reviews will likely return bounded, explicit findings; otherwise off.
- **Runtime:** on, the cheapest suitable model at `low`, with cheap triage when its route is connected and allowed.
- **Reviewers:** the cheapest model sufficient for the judgment, at `low` or `medium`.
- **Review schedule:** runtime-only for a local change with a direct check; `C` with one return when requirements can be missed; an adversary only for a named attack surface; no extra returns.
- **Planning:** only when it clearly saves more execution than it costs.
- **Sub-agents:** off, unless a cheaper child model can do bounded work the parent would otherwise do at a higher price.
- **Speed tier:** `usual`.
- **Switches:** Smart Execution, log distiller and NNC on, NNC with the cost threshold below.

### Quality

- **Harness:** the harness that gives each role the strongest suitable model on the user's connections and supports Smart Execution for its engine and platform; harness speed is secondary.
- **Coder:** the strongest suitable model at `high`, or `xhigh` when the catalog offers it and the central reasoning needs it.
- **Revision coder:** off, or the coder's own profile when several correction cycles are likely.
- **Runtime:** on, a capable model at `medium`, without cheap triage so that every runtime check uses the full profile.
- **Reviewers:** a strong completion reviewer and adversary at `high`.
- **Review schedule:** completion review with up to two returns, then one adversary pass with one more completion return after it, whenever the change has inputs, interactions, or boundaries an attack could break; under this priority those are the named attack surface. Without any, `C` with two returns.
- **Planning:** a separate plan when the task has cross-subsystem constraints that can be resolved before editing.
- **Sub-agents:** completion children for independent requirement groups and adversary children for distinct attack surfaces, up to three each, with a mid-tier child at `medium` or `high`; coder children for investigation or a requirement audit in a large repository.
- **Speed tier:** `usual`.
- **Switches:** Smart Execution on, with the short note on its score; log distiller and NNC off with the measured score named as their blocker.

### No stated priority

- **Harness:** the engines the coder needs anyway, with as few additional engines as the roles allow.
- **Coder:** the cheapest model that is still strong for the central reasoning, at `medium`.
- **Revision coder:** on with a cheaper profile when bounded repairs are likely; otherwise off.
- **Runtime:** on, an inexpensive model at `low`, with cheap triage when its route is connected.
- **Reviewers:** a cheaper model sufficient for the judgment, at `medium`.
- **Review schedule:** `C` with one return; an adversary pass only for a named attack surface.
- **Planning:** the planning decision below.
- **Sub-agents:** off unless a named independent workstream repays them.
- **Speed tier:** `usual`.
- **Switches:** Smart Execution, log distiller and NNC on, NNC with the no-priority threshold below.

## Harness choice

Weigh how fast each harness is, not only each model. [HARNESS_SPEED.md](HARNESS_SPEED.md) records Bello's measured overhead per harness: the engine checks before the coder starts, the time to a coder's first event, review-stage and child-job times, and the effect of child spawns, delivered messages and the distiller. It is maintained harness information measured on made-up projects, not evidence from the user's project. Use it as follows:

- Every engine that any role or child pool uses is checked before the coder starts; native Codex or ACP Claude Agent anywhere in the setup delayed the coder's start by several seconds. Count that once per run, and more when runtime is on, because the runtime self-test runs on the runtime's model.
- Native Codex and ACP OpenCode with the same model, and Claude Code and ACP Claude Agent with the same model family, showed no measured difference in small-task time; they differed in start-up and in single review stages. Choose between them by start-up, billing route, and the switches each supports for the user's platform.
- Review stages, report normalization, and returns run one after another around the coder. Add their measured per-pass time on the chosen harness and model to the run, not only the coder's time.
- Where the reference lists a comparison as not fair (its last section: Pi, ACP Antigravity, the exact Claude model pairing, higher efforts and longer tasks, the Fast tier, the distiller alone, NNC compaction time), do not infer a harness speed difference; decide from model information, billing, and the other rules.

## Decision evidence

Use concrete facts and uncertainties that can change a configuration choice:

- the central implementation and whether a nearby command, adapter, data flow, subsystem, or other existing analogue constrains the intended architecture;
- task requirements that are ambiguous, coupled, or independently missable;
- task-relevant edge cases, invalid inputs, interactions, protocols, concurrency, security, recovery, or compatibility behavior;
- consequences of mistakes and any safety or reversibility constraints;
- useful delegation work such as implementation branches, repository investigation, requirement audits, or independent attack surfaces.

Do not assign `low`, `medium`, or `high` difficulty labels to the task or to these dimensions. Repository size, task length, or estimated changed lines alone do not determine a model or schedule. Keep missing information as an explicit unknown instead of automatically buying a stronger pipeline.

Ignore the project's tests, test directories, CI configuration and results, Bello benchmark artifacts, previous run outcomes, telemetry, and saved Bello configuration when selecting the setup. Public model comparisons in official documentation are permitted model information. Do not make their presence or absence change the recommendation. A testing requirement written in the task remains task evidence, but the existing test suite is not an additional input. [HARNESS_SPEED.md](HARNESS_SPEED.md) is maintained harness information shipped with this skill, not an outcome of the user's project; use it as described under Harness choice.

## Planning decision

Make one explicit planning decision before choosing the execution profile:

- Recommend a separate plan when task-wide architecture, coupled requirements, ordering, or cross-subsystem constraints can be resolved meaningfully before implementation, and one dedicated planning pass is likely to reduce enough execution work or risk to repay its own cost and time.
- Skip a separate plan for a small local change, when a nearby implementation already supplies the needed structure, or when the decisive facts can only be discovered by editing and running the code.
- When planning is recommended, the planner's expected task-relevant capability must be at least as high as the initial coder's. Never choose a weaker planner to save cost or time. Within one family, the planner must use the coder's effort or a higher one. Across families, use a different planner only when current evidence makes its non-inferiority defensible; if the ordering is uncertain, use the exact coder profile or a clearly stronger same-family profile for planning. The expected reduction in execution cost or risk must still repay the extra call, and family names alone do not prove capability dominance.
- Use the host's supported planning workflow with the selected planner profile, only after approval. Its only artifact is one advisory Markdown plan; do not create a custom planner service, planning agent chain, or replanning loop. If that profile cannot be selected in the host, report the limitation before execution rather than use the current frontend model silently.
- The executor must verify the plan against the task and repository and may deviate when implementation reveals facts or nuances the planner could not know. A plan can reduce architecture-discovery burden, but it is not a reason to choose an executor incapable of checking and adapting it.

Planning is separate from Bello's persistent project configuration. When a recommendation is later applied, pass the private plan as a run-only `--plan` input. Keep it untracked and absent from reachable Git history so Bello can keep completion review, adversary, and a revision coder plan-blind.

## Roles

Choose each role for the judgment it must perform rather than copying a preset profile.

- **Initial coder:** forms the architecture and first candidate. A strong review pipeline cannot rescue a coder that is unlikely to discover the central solution.
- **Revision coder:** when enabled, takes over after a reviewer or adversary returns the candidate and continues handling later correction cycles in its revision thread. It may be cheaper than the initial coder when the remaining work is mainly applying concrete findings. Keeping it disabled avoids the thread handoff and preserves the initial coder's context.
- **Runtime supervisor:** observes the live trajectory, commands, edits, validation, approvals, drift, and material risks, and steers when needed. Cheap runtime is a triage layer, not a replacement for this parent.
- **Completion reviewer:** independently compares a claimed-ready candidate and its validation evidence with the whole task. It may accept or return concrete missing, incorrect, or insufficiently validated work.
- **Adversary:** attacks an isolated candidate through task-relevant counterexamples and failure surfaces. Its report may return real findings to the coder, but adversarial testing is not itself a general completeness proof.

Every available provider/model profile is eligible for primary roles whose interface it supports. Choose each role's model and effort from the judgment it must perform, the user's objective, and the expected trajectory. Do not impose a provider or family floor merely because a role is a reviewer; an inexpensive completion reviewer or adversary can be the right choice in a cost-sensitive configuration. Reviewer parents remain responsible for synthesis, final judgment, and the report when they delegate bounded work to children.

### Runtime and distiller decisions

Decide runtime supervision, completion review, adversary, and log distiller independently. Runtime defaults on. Runtime-off can fit an explicitly requested raw-coder comparison or a task whose live-risk tradeoff the user accepts; explain its reduced protection. It makes zero runtime/cheap-triage calls, skips semantic approval/steering/readiness gates, and routes user messages directly to the coder. It keeps the filesystem sandbox and protocol/integrity checks, preauthorizes network inside that sandbox, and denies unsupported outside-sandbox requests without automatic escalation. Completion and adversary can still be enabled independently; neither replaces live supervision.

### Smart Execution, log distiller and NNC

Recommend all three on, except under the quality priority, where only Smart Execution stays on. Bello's own defaults are unchanged by this: Smart Execution is on for new configurations (a saved explicit off is kept), while the log distiller and NNC stay off until a configuration enables them. Turn one of the three off only for a concrete blocker, and name the blocker in that switch's line of the recommendation:

- **No compatible build.** Native Codex needs Bello's pinned helper builds for Smart Execution, the distiller's selection hook, and NNC compaction; Bello publishes them for Linux x86_64 with glibc 2.35 or newer, macOS arm64, and Windows x86_64 and prepares them automatically there, without replacing global Codex. On another platform a native Codex role needs an explicitly configured compatible build; without one, the switch it lacks is off. Claude Code, Pi, and ACP harnesses use Bello's own tool host and need no extra build.
- **The user asks for it off.** An explicit request to turn a switch off is a blocker; name it as the user's choice.
- **Distiller download, packages, or machine.** The user does not want the distiller's one-time model download (about 599 MB) or its optional `log-distiller` packages (PyTorch and Transformers, installed as `bello[log-distiller]`) in Bello's environment, or the machine cannot run the local CPU selector. When the packages are only missing, keep the distiller on and name installing them as a setup step before the run.
- **Distiller with ACP Claude Agent.** Bello asks every coder for a short focus on each text read; with a coder on ACP Claude Agent, Bello's own tests saw whole source files come back cut, which the coder then read or rewrote again. That is the distiller's known extra cost there, so turn it off when the coder, the revision coder, or a coder child runs on ACP Claude Agent.
- **Distiller under the speed priority.** On Bello's measured short tasks, with up to three runs sharing the machine, the distiller lengthened the coder's time to its first readiness claim by about 1.7 to 1.9 times ([HARNESS_SPEED.md](HARNESS_SPEED.md)). Under the speed priority, turn it off and name this blocker briefly, without numbers.
- **Distiller and NNC under the quality priority.** In Bello's own tests the score was a little lower with them: with the distiller 62.22% → 60.57% (Astra) and 56.75% → 55.45% (Luna), with NNC 58.88% → 55.97% (Astra). Three to six runs per setup are a hint and no proof, but this priority does not take that risk to save cost. Turn both off and name this blocker briefly, without numbers; only the user's explicit request turns one of them on here. Smart Execution stays on, and its line says in a few words that its score was a little lower on one of the two tested models (Sonnet 5, 43.98% → 42.37%; on Astra 58.88% → 58.44%).
- **NNC cannot fit.** No threshold meets the limits below for the selected models.

Nothing else turns one of them off: not the size of the task, not an unproven saving, not these scores under another priority, and not the advisor's own preference for fewer features. With the distiller on, Bello's pinned default model downloads once on the first approved enabled run; a user-supplied compatible local bundle is an optional override. Advice remains read-only: do not inspect previous runs, fetch weights, or install dependencies, and report unmet setup requirements instead. The local CPU selector can omit useful context (a file read again in the same thread comes back whole); its 300-second request budget includes queue time, and unusable output or failure retains the ordinary bounded result. Do not promise token savings, equivalent context fidelity, or faster completion. Distiller is not a chat-model profile and does not require a provider-catalog entry.

#### NNC threshold and tail

Choose `threshold_tokens` and `retain_tokens` for the models actually selected:

1. The compacting roles are the coder, the revision coder when enabled, the completion reviewer, the adversary, and every model of an enabled child pool. The runtime supervisor never compacts.
2. **Floor:** the largest of Bello's minimums among the engines of those roles: Claude Code 40,000, native Codex 55,000, Pi 20,000, ACP harnesses 45,000 tokens. Bello refuses a lower threshold in its configuration check and at run start.
3. **Ceiling:** the smallest limit among the compacting models. Take each model's context window and output allowance from the catalog's `contextWindow` and `maxTokens` when present, otherwise from its official model page. A subscription harness (Claude Code or an ACP harness) can serve a smaller window than the provider's page lists; when the catalog reports none for such a model, use the smaller of the page's window and 200,000:
   - native Codex: Codex's usable window (95% of the model's window for current models) minus 8,096 (a 4,000-token summary reserve and a 4,096-token margin); a 272,000-token window gives 250,304;
   - Pi: the window minus the output allowance (16,384 when none is reported) minus 4,096; Pi refuses more;
   - Claude Code: the window Claude Code serves for that exact model id, minus the larger of 8,192 and 5% of it, which Bello refuses to exceed at the session start;
   - ACP harnesses: 60% of the window, because Bello has no capacity check of its own there and the harness's prompt and the summary call need room;
   - a compacting model whose window cannot be found: twice the floor, which also passes step 6 for a 200,000-token Claude window.
4. **Threshold by priority,** starting from Bello's default of 244,800: no stated priority and speed, 244,800; cost, half of it, 122,400; quality, where only the user's request turns NNC on, twice it, 489,600. When the ceiling is lower, use the ceiling rounded down to a multiple of 5,000; never go below the floor. A lower threshold compacts earlier and keeps later requests smaller; a higher one keeps more of the original history.
5. **Recent tail:** `retain_tokens` 24,800 (Bello's default), or half the threshold when that is smaller; under the quality priority, a quarter of the threshold when that is larger. Recompute it whenever the threshold changes.
6. **Claude Code summaries:** when a compacting role runs on Claude Code, a summary request must fit as well: (threshold − retain_tokens) × 1.25 + 92,192 must stay below that model's window (a 64,000-token summary allowance, an 8,192-token margin, and about 20,000 assumed for the summarizer's own session). Lower the threshold in steps of 5,000, recomputing the tail, until it does.
7. If no threshold at or above the floor meets these limits, recommend NNC off and name that blocker. Otherwise report both numbers; whole turns can make the actual tail larger.

### Goal

Goal is off by default. Recommend it when the task needs persistence toward a checkable objective that the task itself states: long, iterative work that has to continue until a target that can be checked is met, such as making a large failing test suite pass, reaching a stated score, or clearing every error that a named checker reports. Take the objective from the task text, not from inspecting the project's tests. Recommend it under any priority, whether or not the user asked for Goal by name. Keep it off for a bounded change that one completion review can judge, and for open-ended work without a checkable target. A hard budget or deadline the user states wins: then keep Goal off and use the priority's bounded schedule, because Bello cannot stop a Goal run at a limit.

With Goal on, completion review is mandatory, and runtime supervision is mandatory unless Goal runtime is off; completion-review returns are unlimited before and after any adversary pass. The reviewer returns work only for a concrete unmet requirement of the original task, and the coder keeps `GOAL_MAP.md` of approaches tried. The number of review-and-repair cycles, and with it the run's cost and time, is therefore not bounded by a return budget, and Bello enforces no dollar or token cap: the run continues until the reviewer accepts or the user stops it. Keep Goal runtime on unless the user asks for Goal without runtime supervision and accepts its reduced protection. The priority still decides the reviewer and runtime profiles; under the quality priority an adversary checkpoint (`goal_adversary_after_returns`) can follow a few returns. See [CONFIG_SCHEMA.md](CONFIG_SCHEMA.md) for the fields.

### Run map

The live map of a run is off by default. Recommend it only when the user wants to watch or follow the run: `open` shows it in the browser once the run has started, `link` only prints its address, for example for a user on SSH. Otherwise keep it off under every priority; `bello ui` opens the map of a running or finished run at any time. The map itself calls no model. Its describer does, only while the map is on, so name the describer's model in the map's line. See [CONFIG_SCHEMA.md](CONFIG_SCHEMA.md) for the fields.

### Review schedules

The following are frequent useful baselines, not the only valid choices:

- **No final review:** neither completion nor adversary; called `runtime-only` if runtime is on, or a raw-coder run if runtime is also off;
- **`C`:** one bounded completion-review return opportunity;
- **`A`:** completion off and one adversary pass; report normalization uses the adversary profile;
- **`C+A`:** one completion-review return opportunity followed by one adversary pass.

Bello's underlying scheduler is general. Select `2C+A`, `C+A+C`, multiple adversary cycles, or another supported schedule whenever a concrete residual risk or user preference makes the extra opportunity worthwhile. There is no need to prove that every common baseline fails first. Internally tie each additional return or pass to a concrete purpose and account for its possible serial reviewer call, coder repair, and revalidation.

Review budgets are upper bounds, not guaranteed call counts. An early accept can advance the schedule, while a useful finding can return work to the coder. The adversary-report controller also adds a normalization call even though it is not a completion-return budget unit.

All final-review schedules allow runtime on or off. Completion-off zeros only its two return budgets, not the adversary switch or its pass budget. Adversary-off zeros its pass budget and post-adversary completion returns. Cheap runtime must be off whenever runtime is off.

## Model and effort choices

Before comparing profiles, run `scripts/inspect_models.py`. It reads Bello's available multi-provider catalog, not the frontend host's model list. Choose exact qualified identifiers from its `models` and supported effort values; never recommend one of its `hiddenModels`. Preserve the route: a subscription model and an API model with a similar name are not interchangeable.

Read [MODEL_ECONOMICS.md](MODEL_ECONOMICS.md) and [HARNESS_SPEED.md](HARNESS_SPEED.md), and refresh the relevant official documentation. Use published prices, model positioning, numerical comparisons where available, and reasonable approximate internal judgments where not. Exact comparative measurements are not a prerequisite for recommending a setup. Do not replace current information with a fixed Sol/Terra/Luna ranking or invented cross-provider multipliers.

Treat every choice as a **provider/model/effort profile**. Reasoning labels are provider- and model-specific; same-named levels across providers need not consume similar time or tokens. Use current exposed capabilities rather than a universal effort ladder. A model can be sufficient at a lower effort when a nearby production implementation supplies the structure. An optional planner still must not be weaker than the coder for the task; uncertain cross-model ordering favors the same profile or a clearly stronger one.

### Initial and revision coders

Choose the initial coder from the reasoning needed to form or execute the solution, domain novelty, coupling, existing analogues, the planning decision, and user preference. Treat inexpensive models as legitimate options rather than fallbacks by definition. A useful private plan or a clear nearby analogue can make a cheaper coder appropriate, provided that coder can still verify assumptions and respond to implementation evidence.

Choose the revision coder for applying findings that completion or adversary has already made concrete. It is dormant when neither final reviewer is enabled, so keep it disabled when no review stage can return work. A-only may use revision coder even with runtime off. With reviews active, enable it only when bounded findings are plausible and one or more likely correction cycles make a cheaper fresh thread worth the handoff; a single likely-small repair normally stays with the initial coder. Do not use it as planned capability escalation: a recommendation must not make the revision profile more capable than the initial coder. If the initial profile may be unable to form the architecture, strengthen the initial profile instead of expecting review to rescue it later. Prefer a cheaper revision profile when the expected repairs are bounded and explicit; use the same profile or leave revision disabled when findings may require architectural reasoning, broad redesign, or the original thread's context.

Reviewer parents may use a more reasoning-intensive profile than either coder because discovering omissions and adversarial failures is their independent job, but they may also use an inexpensive model when the bounded review judgment and cost objective make it sufficient. A demanding review profile does not imply the repair role needs equal capability once the reviewer has supplied a precise diagnosis. Avoid obvious upward revision steps such as a higher effort on the same model. For cross-family profiles whose capability ordering is unclear, resolve the uncertainty in favor of the initial coder rather than building a weak-first/strong-later repair strategy.

### Reviewers

Choose completion effort for independent requirement and evidence adjudication. Choose adversary effort for generating and evaluating plausible attacks. Choose runtime effort for the live steering and risk decisions expected during implementation. Do not mirror the coder's model or effort automatically.

Add completion or adversary because it addresses a named gap, not as a generic quality ritual. A completion review is useful for independently missable requirements and weak final evidence; an adversary is useful when plausible candidates can be broken by interactions, invalid inputs, boundary conditions, protocols, concurrency, security, or similar attack surfaces.

## Multi-agent decisions

Make three separate decisions:

1. **Coder multi-agent:** useful for independent implementation pieces, repository investigation, or a requirement audit that helps the active coder. It need not imply several children editing separate files.
2. **Completion multi-agent:** useful when independent requirement groups, platform behavior, or subsystems can be checked separately. Children gather bounded evidence; the completion parent decides accept versus return.
3. **Adversary multi-agent:** useful when distinct attack surfaces or probe families can be explored independently. Children propose and execute bounded attacks; the adversary parent judges and synthesizes findings.

Do not enable a role merely because sub-agents are available. Enable it when the expected evidence or parallelism repays delegation, context, and integration overhead. For each enabled role:

- set `max_concurrent` to the number of useful simultaneous delegated jobs, subject to the user's resource and time constraints;
- choose the cheapest sufficient default child model and effort;
- expose a small allowed model-effort map that lets the parent select a more reasoning-intensive child only when a delegated job warrants it;
- enable the policy only when the intended child work is concrete enough to justify the numeric setting.

The coder, completion, and adversary policies are independent. Disabling one must not silently disable or clone another. When a role's multi-agent policy is disabled, its saved child fields are dormant and need no detailed defense in the human explanation.

## Select one configuration

Recommend exactly one concrete configuration shaped by the user's objective and the inspected task evidence. Do not make the user choose among a cheap, balanced, and strong menu. Resolve the tradeoff yourself, and ask one focused question only when a missing constraint would materially change the answer.

Reject a candidate when it is unlikely to form the central solution, leaves a named validation or attack risk untreated, violates a hard constraint, or adds a costly stage without a task-specific reason.

Compare the whole trajectory, not only model prices. Include an optional planning pass, runtime escalation, completion calls, adversary calls, adversary-report normalization, reviewer returns, revision-thread switching, repeated validation, and sub-agent work. Review stages are mostly serial around the coder and can dominate elapsed time even if their models are cheap; [HARNESS_SPEED.md](HARNESS_SPEED.md) gives their measured per-pass time on each harness. Use `speed: usual` unless the speed priority applies, the user accepts the associated cost, and every affected active profile and allowed child supports Bello's requested Fast service tier.

Use only the four allowed inputs: the resolved task, production repository, current model/effort information, and user preferences, together with the information maintained in this skill: [HARNESS_SPEED.md](HARNESS_SPEED.md) and the measured scores named for the three switches. Do not otherwise consult or transfer conclusions from project tests, CI, Bello benchmarks, previous runs, telemetry, or saved configuration. Compare the complete proposed trajectory using current model documentation and approximate role-fit judgments. Treat any quality ordering as an internal estimate rather than a guarantee.

## Guardrails

- Bello does not enforce a hard dollar or token cap; describe a numeric budget as a planning constraint.
- Do not promise an optimal, guaranteed, or budget-capped result.
- Do not choose `clean: true`, destructive settings, or unbounded review budgets as generic quality boosts.
- Treat `protected_path` as a no-access grading/hidden root, not as a read-only path. A task-provided reference executable that the coder must query must remain accessible.
- Preserve fields outside the advisor's scope and require explicit authorization before mutating or launching anything.
