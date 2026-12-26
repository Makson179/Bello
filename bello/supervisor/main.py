from __future__ import annotations

import asyncio
import json
import os
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Coroutine

import click

from supervisor.config_editor import run_config_editor
from supervisor import doctor, update_check
from supervisor.controller import BelloController
from supervisor.project_config import (
    INTELLIGENCE_CHOICES,
    LogDistillerConfig,
    NoNeedForContextConfig,
    ProjectConfig,
    ProjectConfigError,
    ensure_runtime_state_initialized,
    intelligence_choices_for_model,
    load_project_config,
    project_config_path,
    removed_model_message,
)
from supervisor.runtime.models import NO_EFFORT
from supervisor.schemas import BelloStatus
from supervisor.task_select import TaskSelectionError


OPTIONAL_BOOL_FLAGS = {"--fast", "--start-over", "--clean", "--adversary", "--completion-review"}
# The values click.BOOL reads; any other word after a bare switch is not its value (`bello --clean "fix it"`).
BOOL_WORDS = frozenset({"1", "0", "true", "false", "t", "f", "yes", "no", "y", "n", "on", "off"})
# `default` sends no effort: for a model that advertises none (e.g. Claude Haiku).
EFFORT_FLAG_CHOICES = ("off", "minimal", *INTELLIGENCE_CHOICES, NO_EFFORT)
EFFORT_FLAG_NOTE = (
    f"Must be advertised for that exact model; '{NO_EFFORT}' sends no effort (models with none, such as Claude Haiku)."
)


class BelloClickGroup(click.Group):
    def main(self, args: list[str] | tuple[str, ...] | None = None, **extra: Any) -> Any:
        normalized_args = _normalize_optional_bool_args(list(args) if args is not None else sys.argv[1:])
        # Console/module entrypoints use the process watchdog. Explicit Python
        # callers (including Click's test runner) retain an in-process API.
        context = extra.setdefault("obj", {})
        if isinstance(context, dict):
            context["bello_process_launch"] = args is None
            context["bello_process_args"] = normalized_args
        return super().main(args=normalized_args, **extra)

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        return super().parse_args(ctx, _task_argument(self, ctx, list(args)))

    def resolve_command(self, ctx: click.Context, args: list[str]) -> Any:
        try:
            return super().resolve_command(ctx, args)
        except click.exceptions.NoSuchCommand as exc:
            if not exc.possibilities:
                exc.message += (' A task given in the command needs at least two words, in quotes: '
                                'bello "fix the login"; a task file: bello TASK.md or bello --task TASK.md.')
            raise


@click.group(
    name="bello",
    cls=BelloClickGroup,
    invoke_without_command=True,
    no_args_is_help=False,
    subcommand_metavar='["TASK TEXT" | TASK.md | COMMAND [ARGS]...]',
    context_settings={"help_option_names": ["-h", "--help"]},
    help=('Run a coding task: bello "fix the login" (the task as text, kept in Bello\'s state folder), '
          "bello TASK.md or bello --task TASK.md (a task file). With neither, Bello resumes the last task "
          "given as text, else uses the saved or the only task file."),
)
@click.option("--task", "task_path", type=click.Path(exists=False, dir_okay=False, path_type=Path))
@click.option("--task-text", "task_text", default=None, hidden=True,
              help='The task as text, as `bello "fix the login"` gives it; Bello keeps it in its state folder.')
@click.option(
    "--plan",
    "plan_path",
    type=click.Path(exists=False, dir_okay=False, path_type=Path),
    help=(
        "Optional advisory plan for the initial coder; it must be untracked and "
        "absent from reachable Git history."
    ),
)
@click.option("--coder-mod", "coder_model", default=None, help="Model to use for coder turns.")
@click.option("--runtime-mod", "runtime_model", default=None, help="Model to use for runtime supervisor turns.")
@click.option("--completion-mod", "completion_model", default=None, help="Model to use for completion review turns.")
@click.option("--adversary-mod", "adversary_model", default=None, help="Model to use for adversarial tester turns.")
@click.option(
    "--super-mod",
    "legacy_supervisor_model",
    default=None,
    hidden=True,
    help="Legacy alias that sets both runtime and completion models.",
)
@click.option(
    "--coder-intelligence",
    default=None,
    type=click.Choice(EFFORT_FLAG_CHOICES),
    help=f"Reasoning effort for coder turns. {EFFORT_FLAG_NOTE}",
)
@click.option(
    "--runtime-intelligence",
    "runtime_intelligence",
    default=None,
    type=click.Choice(EFFORT_FLAG_CHOICES),
    help=f"Reasoning effort for runtime supervisor turns. {EFFORT_FLAG_NOTE}",
)
@click.option(
    "--completion-intelligence",
    default=None,
    type=click.Choice(EFFORT_FLAG_CHOICES),
    help=f"Reasoning effort for completion review turns. {EFFORT_FLAG_NOTE}",
)
@click.option(
    "--adversary-intelligence",
    default=None,
    type=click.Choice(EFFORT_FLAG_CHOICES),
    help=f"Reasoning effort for adversarial tester turns. {EFFORT_FLAG_NOTE}",
)
@click.option(
    "--super-intelligence",
    "legacy_supervisor_intelligence",
    default=None,
    hidden=True,
    type=click.Choice(EFFORT_FLAG_CHOICES),
    help="Legacy alias that sets both runtime and completion reasoning effort.",
)
@click.option(
    "--fast",
    default=None,
    type=click.BOOL,
    metavar="[true|false]",
    help=(
        "Bello Fast: request the OpenAI/Codex priority service tier for coder, revision-coder, runtime and "
        "completion-review turns and their subagents. Not Smart Execution (--async-tools) and not Claude Code's "
        "fast mode; profiles without the tier, such as claude-code models, fail preflight. Bare --fast means true."
    ),
)
@click.option(
    "--start-over",
    default=None,
    type=click.BOOL,
    metavar="[true|false]",
    help="Reinitialize .supervisor state files. Bare --start-over means true.",
)
@click.option(
    "--protected-path",
    "protected_paths",
    multiple=True,
    type=click.Path(exists=False, path_type=Path),
    help="Path declared by the harness as hidden/grading material. Repeated.",
)
@click.option(
    "--clean",
    default=None,
    type=click.BOOL,
    metavar="[true|false]",
    help="Delete everything except the selected task, optional plan, and protected paths before starting.",
)
@click.option(
    "--goal/--no-goal",
    default=None,
    help=(
        "Keep working toward the original task until its completion review accepts it. While on, completion "
        "review is mandatory (--completion-review false is ignored), runtime supervision follows "
        "--goal-runtime/--no-goal-runtime instead of --runtime/--no-runtime (on by default), and completion "
        "returns are unlimited. Smart Execution, the revision coder, context compaction and the log distiller "
        "keep their own settings."
    ),
)
@click.option(
    "--goal-adversary-after-returns",
    default=None,
    type=click.IntRange(min=0),
    help=(
        "In Goal mode, start the first adversary after this many completion returns; an earlier accept "
        "starts it immediately. Requires Goal and adversary enabled. 0 disables the checkpoint "
        "(default); omitted preserves the saved value. Completion returns after adversary stay unlimited."
    ),
)
@click.option(
    "--goal-runtime/--no-goal-runtime",
    "goal_runtime",
    default=None,
    help=(
        "Enable or disable runtime supervision for Goal runs (on unless a saved goal_runtime=false says "
        "otherwise). Off makes no runtime, cheap-triage or Goal progress review model calls and, as with "
        "--no-runtime, enables network inside the filesystem sandbox with no outside-sandbox escalation. Like "
        "the other switches it is recorded for later runs; it has no effect while Goal is off."
    ),
)
@click.option(
    "--runtime/--no-runtime",
    "runtime_enabled",
    default=None,
    help=("Enable or disable runtime supervision for this run (ignored while --goal is on; use "
          "--goal-runtime/--no-goal-runtime there)."),
)
@click.option(
    "--async-tools/--no-async-tools",
    default=None,
    help="Enable or disable Smart Execution (event-driven tool execution) for this run (default: on).",
)
@click.option(
    "--no-need-for-context/--no-no-need-for-context",
    "no_need_for_context_enabled",
    default=None,
    help=(
        "Enable No Need For Context: past a token threshold, replace older middle context with a plain-text "
        "summary for coder, completion, adversary and their descendants, on Pi, Claude subscription and "
        "native Codex (default: off; runtime excluded)."
    ),
)
@click.option(
    "--context-threshold-tokens",
    "no_need_for_context_threshold_tokens",
    type=click.IntRange(min=1),
    default=None,
    help="Positive input-token threshold at which No Need For Context summarizes (default: 244800).",
)
@click.option(
    "--context-retain-tokens",
    "no_need_for_context_retain_tokens",
    type=click.IntRange(min=1),
    default=None,
    help=("Soft recent-context target in tokens (default: 24800); whole turns and tool-call groups can "
          "exceed it. Mutually exclusive with --context-retain-percent."),
)
@click.option(
    "--context-retain-percent",
    "no_need_for_context_retain_percent",
    type=click.FloatRange(min=0, max=50, min_open=True),
    default=None,
    help=(
        "Soft recent-context target as a percentage of the threshold, greater than 0 and at most 50 "
        "(legacy percentage mode); whole turns and tool-call groups can exceed it. "
        "Mutually exclusive with --context-retain-tokens."
    ),
)
@click.option(
    "--log-distiller/--no-log-distiller",
    "log_distiller_enabled",
    default=None,
    help="Enable or disable local tool-output distillation for this run.",
)
@click.option(
    "--distiller-model",
    "distiller_model_path",
    type=click.Path(exists=False, file_okay=False, path_type=Path),
    default=None,
    help="Local log-distiller bundle override; otherwise download and cache the published model.",
)
@click.option(
    "--describer/--no-describer",
    "describer_enabled",
    default=None,
    help=("Turn the run map's describer on or off for this run only (default: the saved describer setting, "
          "on). It runs only with the run map (see --ui): a cheap model, the runtime model by default, "
          "gives the map's key steps short plain titles and descriptions."),
)
@click.option(
    "--completion-review",
    "completion_review",
    default=None,
    type=click.BOOL,
    metavar="[true|false]",
    help=(
        "Run the completion review before finishing. Independent of runtime supervision and adversary; "
        "always on while --goal is on."
    ),
)
@click.option(
    "--adversary",
    default=None,
    type=click.BOOL,
    metavar="[true|false]",
    help="Run the adversarial tester before final completion, independently of completion review.",
)
@click.option(
    "--adversary-runs",
    default=None,
    type=click.IntRange(min=0),
    metavar="N",
    help="Maximum adversarial tester passes before final completion (default 1; 0 disables).",
)
@click.option(
    "--auto-recover/--no-auto-recover",
    default=True,
    help="Automatically restore eligible controller crashes, with at most three restarts per run.",
)
@click.option(
    "--recover",
    is_flag=True,
    help="Restore a previously fenced interrupted run; never starts a fresh task.",
)
@click.option(
    "--ui/--no-ui",
    "ui_choice",
    default=None,
    help="Start the live run map (local, read-only) with this run, print its link and open it in the browser "
         "once the run has started: off by default. BELLO_UI=1 and the saved run_map setting (open or link) "
         "turn it on too; --no-ui runs without it. `bello ui` opens a run's map at any time.",
)
@click.option(
    "--no-open",
    "no_open",
    is_flag=True,
    help="With the run map on, print its link but do not open a browser (the saved run_map=link does the "
         "same). A browser is never opened under CI or over SSH without a display.",
)
@click.option(
    "--version",
    "-V",
    is_flag=True,
    is_eager=True,
    expose_value=False,
    callback=lambda ctx, param, value: _version_callback(ctx, value),
)
@click.pass_context
def cli(
    ctx: click.Context,
    task_path: Path | None,
    task_text: str | None,
    plan_path: Path | None,
    coder_model: str | None,
    runtime_model: str | None,
    completion_model: str | None,
    adversary_model: str | None,
    legacy_supervisor_model: str | None,
    coder_intelligence: str | None,
    runtime_intelligence: str | None,
    completion_intelligence: str | None,
    adversary_intelligence: str | None,
    legacy_supervisor_intelligence: str | None,
    fast: bool | None,
    start_over: bool | None,
    protected_paths: tuple[Path, ...],
    clean: bool | None,
    goal: bool | None,
    goal_adversary_after_returns: int | None,
    goal_runtime: bool | None,
    runtime_enabled: bool | None,
    async_tools: bool | None,
    no_need_for_context_enabled: bool | None,
    no_need_for_context_threshold_tokens: int | None,
    no_need_for_context_retain_percent: float | None,
    no_need_for_context_retain_tokens: int | None,
    log_distiller_enabled: bool | None,
    distiller_model_path: Path | None,
    describer_enabled: bool | None,
    completion_review: bool | None,
    adversary: bool | None,
    adversary_runs: int | None,
    auto_recover: bool,
    recover: bool,
    ui_choice: bool | None,
    no_open: bool,
) -> None:
    if ctx.invoked_subcommand is not None:
        return
    if no_need_for_context_retain_tokens is not None and no_need_for_context_retain_percent is not None:
        raise click.UsageError("--context-retain-tokens and --context-retain-percent are mutually exclusive")
    from supervisor.process_fence import configure_worker
    from supervisor.watchdog import PERMIT_ENV, WORKER_ENV, watch_cli
    configure_worker()
    is_watchdog_worker = os.environ.pop(WORKER_ENV, None) == "1"
    if recover and not auto_recover:
        raise click.ClickException("--recover cannot be combined with --no-auto-recover")
    if recover and (start_over or clean):
        raise click.ClickException("--recover cannot be combined with --start-over or --clean")
    from supervisor.coder import coder_sandbox_mode
    try:
        # Before the run map, the guardian or any run state is created.
        coder_sandbox_mode()
    except RuntimeError as exc:
        raise click.ClickException(str(exc)) from exc
    # Before the run map, the describer or any run state: where the models of roles the project leaves
    # unset come from (the watchdog worker inherits the decision).
    picked_runtime_model = None
    if not is_watchdog_worker:
        picked_runtime_model = _decide_subscription_defaults(
            recover=recover, start_over=start_over,
            models={"coder": coder_model, "runtime": runtime_model or legacy_supervisor_model,
                    "completion": completion_model or legacy_supervisor_model, "adversary": adversary_model},
            efforts={"coder": coder_intelligence, "runtime": runtime_intelligence or legacy_supervisor_intelligence,
                     "completion": completion_intelligence or legacy_supervisor_intelligence,
                     "adversary": adversary_intelligence},
            goal=goal, goal_runtime=goal_runtime, runtime_enabled=runtime_enabled,
            completion_review=completion_review, adversary=adversary)
    # The run map server belongs to the outermost process, so its link survives
    # controller restarts; a watchdog worker reuses the link it inherited.
    ui_process = None
    describer_process = None
    line_process = None
    exit_code = None
    if not is_watchdog_worker:
        from supervisor.ui.cli import UI_ENV_OPEN, browser_unavailable, run_map_switches, start_with_run
        os.environ.pop(UI_ENV_OPEN, None)
        start_map, open_map = run_map_switches(Path.cwd(), ui=ui_choice, no_open=no_open)
        if start_map:
            ui_process = start_with_run(Path.cwd())
            if ui_process is None:
                click.echo("run map: could not start; open it later with `bello ui`", err=True)
            else:
                if open_map and browser_unavailable() is None:
                    # The controller opens the link once the run has started (never for a refused run).
                    os.environ[UI_ENV_OPEN] = "1"
                # The describer runs next to the map, in its own process: it never blocks the run.
                from supervisor.describer import start_with_run as start_describer
                describer_process = start_describer(Path.cwd(), enabled=describer_enabled,
                                                    runtime_model=(runtime_model or legacy_supervisor_model
                                                                   or picked_runtime_model),
                                                    async_tools=async_tools)
        # The numbers for the terminal's live line, for every run, also from a process of its own.
        from supervisor.run_line_writer import start_with_run as start_run_line
        line_process = start_run_line(Path.cwd())
    try:
        _run_cli_body(ctx, is_watchdog_worker=is_watchdog_worker, recover=recover, auto_recover=auto_recover,
                      watch_cli=watch_cli, PERMIT_ENV=PERMIT_ENV, task_path=task_path, task_text=task_text,
                      plan_path=plan_path,
                      coder_model=coder_model, runtime_model=runtime_model, completion_model=completion_model,
                      adversary_model=adversary_model, legacy_supervisor_model=legacy_supervisor_model,
                      coder_intelligence=coder_intelligence, runtime_intelligence=runtime_intelligence,
                      completion_intelligence=completion_intelligence, adversary_intelligence=adversary_intelligence,
                      legacy_supervisor_intelligence=legacy_supervisor_intelligence, fast=fast, start_over=start_over,
                      protected_paths=protected_paths, clean=clean, goal=goal,
                      goal_adversary_after_returns=goal_adversary_after_returns, goal_runtime=goal_runtime,
                      runtime_enabled=runtime_enabled, async_tools=async_tools,
                      no_need_for_context_enabled=no_need_for_context_enabled,
                      no_need_for_context_threshold_tokens=no_need_for_context_threshold_tokens,
                      no_need_for_context_retain_percent=no_need_for_context_retain_percent,
                      no_need_for_context_retain_tokens=no_need_for_context_retain_tokens,
                      log_distiller_enabled=log_distiller_enabled, distiller_model_path=distiller_model_path,
                      describer_enabled=describer_enabled,
                      completion_review=completion_review, adversary=adversary, adversary_runs=adversary_runs)
    except SystemExit as stop:
        exit_code = stop.code
        raise
    except KeyboardInterrupt:
        exit_code = 130
        raise
    except Exception:
        exit_code = 1
        raise
    finally:
        if describer_process is not None:
            from supervisor.describer import stop_with_run as stop_describer
            stop_describer(describer_process)
        if ui_process is not None:
            from supervisor.ui.cli import UI_ENV_OPEN, stop_with_run
            os.environ.pop(UI_ENV_OPEN, None)
            stop_with_run(ui_process)
        if line_process is not None:
            from supervisor.run_line_writer import end_with_run
            if end_with_run(line_process, exit_code):
                from supervisor.tui import print_run_summary
                print_run_summary(Path.cwd())


def _run_cli_body(ctx: click.Context, *, is_watchdog_worker: bool, recover: bool, auto_recover: bool, watch_cli: Any,
                  PERMIT_ENV: str, task_path: Path | None, plan_path: Path | None, coder_model: str | None,
                  runtime_model: str | None, completion_model: str | None, adversary_model: str | None,
                  legacy_supervisor_model: str | None, coder_intelligence: str | None, runtime_intelligence: str | None,
                  completion_intelligence: str | None, adversary_intelligence: str | None,
                  legacy_supervisor_intelligence: str | None, fast: bool | None, start_over: bool | None,
                  protected_paths: tuple[Path, ...], clean: bool | None, goal: bool | None,
                  goal_adversary_after_returns: int | None, goal_runtime: bool | None, runtime_enabled: bool | None,
                  async_tools: bool | None, no_need_for_context_enabled: bool | None,
                  no_need_for_context_threshold_tokens: int | None, no_need_for_context_retain_percent: float | None,
                  no_need_for_context_retain_tokens: int | None, log_distiller_enabled: bool | None,
                  distiller_model_path: Path | None, completion_review: bool | None, adversary: bool | None,
                  adversary_runs: int | None, describer_enabled: bool | None = None,
                  task_text: str | None = None) -> None:
    if auto_recover and not is_watchdog_worker and isinstance(ctx.obj, dict) and ctx.obj.get("bello_process_launch"):
        try:
            raise SystemExit(watch_cli(ctx.obj["bello_process_args"], explicit_recovery=recover))
        except RuntimeError as exc:
            raise click.ClickException(str(exc)) from exc
    _startup_update_gate()
    from supervisor import subscription_defaults
    from supervisor.controller_recovery import RunOwner
    # Read once by the process that runs the task; its engines need not inherit it.
    decision = subscription_defaults.decision_from_env()
    os.environ.pop(subscription_defaults.DECISION_ENV, None)
    owner = None
    owned = False
    try:
        owner = RunOwner(Path.cwd())
        owner.__enter__()
        owned = True
        if task_text is not None:
            task_path = _task_text_file(task_text, task_path)
        if recover:
            from supervisor.controller_recovery import recover_option_refusal, recovery_disposition
            if not os.environ.get(PERMIT_ENV):
                raise RuntimeError(recover_option_refusal(Path.cwd()))
            state = recovery_disposition(Path.cwd())
            if not state.get("eligible"):
                raise RuntimeError(recover_option_refusal(Path.cwd(), state.get("reason", "the run is not recoverable")))
        # Preserved recovery state must be validated before any missing config
        # is synthesized. A new explicit run may create its initial config.
        has_run = (owner.root / "run.json").exists()
        create = bool(start_over) or not has_run
        project_config = load_project_config(Path.cwd(), create=False)
        if create:
            if decision is not None:
                project_config = _with_subscription_defaults(
                    project_config, decision,
                    models={"coder": coder_model, "runtime": runtime_model or legacy_supervisor_model,
                            "completion": completion_model or legacy_supervisor_model, "adversary": adversary_model},
                    efforts={"coder": coder_intelligence,
                             "runtime": runtime_intelligence or legacy_supervisor_intelligence,
                             "completion": completion_intelligence or legacy_supervisor_intelligence,
                             "adversary": adversary_intelligence})
            # A new run creates the project's first configuration, with those models.
            ensure_runtime_state_initialized(Path.cwd(), project_config)
        if task_path is None and not project_config.task:
            # A plain `bello` resumes the last task given as text, as it finds a task file.
            from supervisor.task_text import last_task_text
            task_path = last_task_text(Path.cwd())
        run_settings = _resolve_run_settings(
            project_config=project_config,
            task_path=task_path,
            plan_path=plan_path,
            coder_model=coder_model,
            runtime_model=runtime_model,
            completion_model=completion_model,
            adversary_model=adversary_model,
            legacy_supervisor_model=legacy_supervisor_model,
            coder_intelligence=coder_intelligence,
            runtime_intelligence=runtime_intelligence,
            completion_intelligence=completion_intelligence,
            adversary_intelligence=adversary_intelligence,
            legacy_supervisor_intelligence=legacy_supervisor_intelligence,
            fast=fast,
            start_over=start_over,
            protected_paths=protected_paths,
            clean=clean,
            goal=goal,
            goal_adversary_after_returns=goal_adversary_after_returns,
            goal_runtime=goal_runtime,
            runtime_enabled=runtime_enabled,
            async_tools=async_tools,
            no_need_for_context_enabled=no_need_for_context_enabled,
            no_need_for_context_threshold_tokens=no_need_for_context_threshold_tokens,
            no_need_for_context_retain_percent=no_need_for_context_retain_percent,
            no_need_for_context_retain_tokens=no_need_for_context_retain_tokens,
            log_distiller_enabled=log_distiller_enabled,
            distiller_model_path=distiller_model_path,
            describer_enabled=describer_enabled,
            completion_review=completion_review,
            adversary=adversary,
            adversary_runs=adversary_runs,
        )
        for notice in run_settings.goal_notices:
            click.echo(notice, err=True)
        _ensure_run_dependencies(run_settings, project_config)
        _run_async_cleanly(_run_bello(run_settings))
    except ProjectConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    except TaskSelectionError as exc:
        raise click.ClickException(str(exc)) from exc
    except RuntimeError as exc:
        raise click.ClickException(str(exc)) from exc
    finally:
        if owned and owner is not None:
            owner.__exit__(None, None, None)


def _task_text_file(text: str, task_path: Path | None) -> Path:
    """Keep a task given as text in Bello's state folder; the run uses that file as its task."""
    from supervisor.task_text import TaskTextError, task_text_path, write_task_text

    try:
        stored = task_text_path(Path.cwd(), text)
    except TaskTextError as exc:
        raise click.UsageError(str(exc)) from exc
    if task_path is not None and Path(task_path).resolve() != stored.resolve():
        raise click.UsageError("Give the task either as text or with --task, not both.")
    return write_task_text(Path.cwd(), text)


class StoppedBeforeRun(click.ClickException):
    """Something the run needs is missing, found before any run state exists.

    Exit code 2, like a provider failure, which the watchdog passes through without a recovery message.
    """

    exit_code = 2


def _decide_subscription_defaults(*, recover: bool, start_over: bool | None, models: dict[str, str | None],
                                  efforts: dict[str, str | None], goal: bool | None, goal_runtime: bool | None,
                                  runtime_enabled: bool | None, completion_review: bool | None,
                                  adversary: bool | None) -> str | None:
    """Ask which subscriptions are signed in when the saved configuration leaves a role's model to Bello;
    return the runtime supervisor's model when it is chosen here (for the describer).

    A resumed run keeps the models it started with, and a project whose saved roles all name a model is
    never checked. Neither Codex nor Claude Code signed in stops here, before anything is created, when a
    role this run starts has no model (a flag for this run counts).
    """
    from supervisor import subscription_defaults as defaults
    from supervisor.controller_recovery import recovery_root
    os.environ.pop(defaults.DECISION_ENV, None)
    root = Path.cwd()
    if recover or (not start_over and (recovery_root(root) / "run.json").exists()):
        return None
    try:
        config = load_project_config(root, create=False)
    except ProjectConfigError:
        return None  # the run reports it
    goal_on = config.goal if goal is None else goal
    if goal_on:
        runtime_on = config.goal_runtime if goal_runtime is None else goal_runtime
    else:
        runtime_on = config.runtime_enabled if runtime_enabled is None else runtime_enabled
    completion_on = goal_on or (config.completion_review if completion_review is None else completion_review)
    # The flags are for this run only: the saved configuration still needs models for what it leaves.
    if not defaults.unset_settings(root):
        return None
    needed = defaults.needs_models(defaults.unset_settings(root, models=models, efforts=efforts), config,
                                   runtime=runtime_on, completion=completion_on,
                                   adversary=config.adversary if adversary is None else adversary)
    try:
        decision = defaults.decide(prepare_codex=_prepare_codex_helpers if needed else None)
    except defaults.NoSubscriptionSignedIn as exc:
        if needed:
            raise StoppedBeforeRun(str(exc)) from exc
        return None  # every role this run starts is named by a flag: as before
    os.environ[defaults.DECISION_ENV] = decision.to_env()
    runtime_left = not models.get("runtime") and "runtime" in defaults.unset_settings(root).models
    return defaults.CLAUDE_CODE_PROFILES["runtime"][0] if decision.source == "claude-code" and runtime_left else None


def _with_subscription_defaults(config: ProjectConfig, decision: Any, *, models: dict[str, str | None],
                                efforts: dict[str, str | None]) -> ProjectConfig:
    """The decision applied to what the saved configuration leaves unset, announced in the run header for
    the roles this run's flags do not name."""
    from supervisor import subscription_defaults as defaults
    chosen = defaults.with_defaults(config, defaults.unset_settings(Path.cwd()), decision.source)
    line = defaults.header_line(decision, chosen, defaults.unset_settings(Path.cwd(), models=models, efforts=efforts))
    if line:
        click.echo(f"[SYSTEM] {line}")
    return chosen


def _ensure_run_dependencies(settings: RunSettings, project_config: ProjectConfig) -> None:
    """Install the run's missing optional packages before the controller starts.

    Crash recovery refuses a run whose installed distributions changed after it began
    (controller_recovery.implementation_fingerprint), so this never happens during a run.
    """
    from supervisor.runtime import dependency_install

    def echo(message: str) -> None:
        click.echo(message, err=True)

    def claude_code(models: list[str | None]) -> bool:
        return any(isinstance(model, str) and model.startswith("claude-code/") for model in models)

    roles, helpers = _run_models(settings, project_config)
    if claude_code(roles):
        try:
            dependency_install.ensure_claude_sdk(echo)
        except dependency_install.DependencyInstallError as exc:
            raise StoppedBeforeRun(str(exc)) from exc
    elif claude_code(helpers):
        # Cheap triage and the map's describer never stop a run; without the SDK they are unavailable.
        try:
            dependency_install.ensure_claude_sdk(echo)
        except dependency_install.DependencyInstallError as exc:
            echo(f"{exc}\nThe run continues; cheap triage and the run map's describer cannot use Claude Code.")
    if settings.log_distiller.enabled:
        try:
            dependency_install.ensure_distiller_packages(echo)
        except dependency_install.DependencyInstallError as exc:
            raise StoppedBeforeRun(str(exc)) from exc


def _run_models(settings: RunSettings, project_config: ProjectConfig) -> tuple[list[str | None], list[str | None]]:
    """The models this run may start: (its roles and their sub-agent pools, cheap triage and the map's describer)."""
    from supervisor.approval_triage import runtime_triage_config_from_env

    roles: list[str | None] = [settings.coder_model]
    helpers: list[str | None] = []
    pools = [project_config.multi_agent]
    if settings.runtime_enabled:
        roles.append(settings.runtime_model)
    if settings.completion_review:
        roles.append(settings.completion_model)
        pools.append(project_config.completion_multi_agent)
    if settings.adversary:
        roles.append(settings.adversary_model)
        pools.append(project_config.adversary_multi_agent)
    if project_config.revision_coder_enabled and (settings.completion_review or settings.adversary):
        roles.append(project_config.revision_coder_mod)
    for pool in pools:
        if pool.enabled:
            roles.extend((pool.default.model, *pool.allowed))
    if settings.runtime_enabled and project_config.cheap_runtime:
        helpers.append(runtime_triage_config_from_env(runtime_model=settings.runtime_model, run_models=roles).model)
    # The describer runs next to the run map and follows the runtime model unless it has its own.
    describer = project_config.describer
    describer_on = describer.enabled if settings.describer is None else settings.describer
    if describer_on:
        helpers.append(describer.effective_model(settings.runtime_model))
    return roles, helpers


@cli.command("update")
@click.option("--check", "check_only", is_flag=True, help="Check for updates without installing them.")
@click.option("--json", "json_output", is_flag=True, help="Emit update status as JSON. Implies --check.")
def update_command(check_only: bool, json_output: bool) -> None:
    """Update Bello and prepare its compatible execution dependencies."""
    status = update_check.check_for_update()
    info = status.install_info
    if check_only or json_output:
        if json_output:
            click.echo(json.dumps(_update_status_payload(status), sort_keys=True))
        else:
            click.echo(_format_update_check_report(status))
        return

    if status.state == update_check.UpdateState.UNKNOWN:
        raise click.ClickException(status.warning or "Could not check for Bello updates")
    if status.state == update_check.UpdateState.CURRENT:
        click.echo("Checking Bello's execution dependencies...")
        try:
            prepared = update_check.prepare_runtime()
        except update_check.UpdateCheckError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo("Bello is up to date.")
        click.echo(f"Installed: {prepared.version}")
        click.echo("Compatible runtime ready.")
        return

    assert status.latest_version is not None
    old_version = info.version
    click.echo("Updating Bello and preparing its execution dependencies...")
    try:
        prepared = update_check.run_update(info)
    except update_check.UpdateCheckError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("Bello updated.")
    click.echo(f"Previous: {old_version}")
    click.echo(f"Current:  {prepared.version}")
    click.echo("Compatible runtime ready.")


def _update_status_payload(status: update_check.UpdateStatus) -> dict[str, Any]:
    info = status.install_info
    return {
        "package": info.package_name,
        "installed_version": info.version,
        "latest_version": status.latest_version,
        "state": status.state.value,
        "update_available": status.state == update_check.UpdateState.OUTDATED,
        "install_mode": info.install_mode,
        "warning": status.warning,
    }


def _format_update_check_report(status: update_check.UpdateStatus) -> str:
    info = status.install_info
    lines = [f"Bello {info.version}"]
    if status.state == update_check.UpdateState.CURRENT:
        lines.append("status: up to date")
        lines.append(f"latest: {status.latest_version or info.version}")
    elif status.state == update_check.UpdateState.OUTDATED:
        lines.append("status: update available")
        lines.append(f"installed: {info.version}")
        lines.append(f"latest:    {status.latest_version}")
    else:
        lines.append("status: unknown")
        lines.append(f"warning: Could not check for Bello updates: {status.warning or 'unknown error'}")
    return "\n".join(lines)


def _register_ui_command() -> None:
    from supervisor.describer import describe_command
    from supervisor.ui.cli import ui_command

    cli.add_command(ui_command)
    cli.add_command(describe_command)


_register_ui_command()


@cli.command("card-server", hidden=True)
def card_server_command() -> None:
    """The server behind a run's card in the Codex app (MCP over stdio); the Bello plugin starts it."""
    from supervisor.run_card import serve

    serve(sys.stdin.buffer, sys.stdout.buffer)


@cli.group("plugin")
def plugin_group() -> None:
    """Add the Bello plugin to your coding agents (Codex, Claude Code)."""


@plugin_group.command("install")
@click.option("--dry-run", is_flag=True, help="Only show the commands each agent found would run.")
def plugin_install_command(dry_run: bool) -> None:
    """Install the Bello plugin into every coding agent found on PATH, or into Codex
    through the ChatGPT desktop app on macOS when no codex is on PATH.

    Codex: codex plugin marketplace add AlexeyKulaev/Bello-codex-marketplace --ref main,
    then codex plugin add bello@bello-marketplace. Claude Code: claude plugin marketplace
    add Makson179/Bello, then claude plugin install bello@bello-marketplace. An agent that
    is missing is skipped and one that fails never stops the others; the exit code is 1
    when one failed or none was found.
    """
    from supervisor.plugin_install import exit_code, install_plugins, report_lines

    results = install_plugins(dry_run=dry_run)
    for line in report_lines(results):
        click.echo(line)
    raise click.exceptions.Exit(exit_code(results))


@cli.command("doctor")
def doctor_command() -> None:
    raise click.exceptions.Exit(doctor.run_doctor())


@cli.group("runtime")
def runtime_group() -> None:
    """Install execution dependencies, authenticate, or inspect available models."""


@runtime_group.command("install")
@click.argument("component", required=False, default="all",
                type=click.Choice(["all", "pi", "claude-code", "codex"]))
def runtime_install_command(component: str) -> None:
    """Install the exact execution dependencies pinned by this Bello version.

    `pi` installs the pinned Pi worker (needs Node.js). `claude-code` installs the
    pinned claude-agent-sdk into Bello's environment when it is missing (a run that
    uses Claude Code does too) and prepares the official Claude Code CLI: the SDK
    bundle, or Bello's verified download of the same official build. `all` (default)
    does both, preparing Claude Code only when its SDK is installed. `codex` installs
    Bello's pinned Codex helper, which a run with Smart Execution, No Need For
    Context or the log distiller otherwise installs first.
    """
    if component == "codex":
        _install_codex_helper()
        return
    if component == "claude-code":
        try:
            _ensure_claude_sdk()
        except RuntimeError as exc:
            raise click.ClickException(str(exc)) from exc
    failures: list[str] = []
    if component in {"all", "claude-code"}:
        from supervisor.update_check import _claude_is_installed
        if component == "claude-code" or _claude_is_installed():
            try:
                click.echo(_prepare_claude_cli_message(), nl=False)
                cli = _prepare_claude_cli()
            except Exception as exc:
                click.echo("")
                if component == "claude-code":
                    raise click.ClickException(str(exc)) from exc
                failures.append(f"Claude Code: {exc}")
            else:
                click.echo(f" ready.\nClaude Code: {cli.describe()}: {cli.path}")
    if component in {"all", "pi"}:
        from supervisor.runtime.install import install_worker
        try:
            destination = install_worker()
        except Exception as exc:
            if component == "pi":
                raise click.ClickException(str(exc)) from exc
            failures.append(f"Pi: {exc}")
        else:
            click.echo(f"Pi runtime installed: {destination}")
    if failures:
        raise click.ClickException("\n".join(failures))


def _install_codex_helper() -> None:
    """`bello runtime install codex`."""
    try:
        executables = _prepare_codex_helpers()
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc
    if not executables:
        click.echo("Bello pins no Codex helper for this platform: runs start BELLO_CODEX_BINARY or the codex on PATH.")
        return
    for executable in executables:
        click.echo(f"Codex: {executable}")


def _prepare_codex_helpers() -> list[str]:
    """The pinned helpers a run installs before its first Codex start, through the same installer."""
    from supervisor.runtime.native_codex_archives import megabytes, pinned_helper_download
    from supervisor.runtime.native_codex_install import install_pinned_helpers
    download = pinned_helper_download()
    size = f", ~{megabytes(download[0])} as {download[1]}" if download else ""
    click.echo(f"Preparing Bello's pinned Codex helper (downloaded once if needed{size})...", nl=False)
    try:
        executables = install_pinned_helpers()
    except Exception:
        click.echo("")
        raise
    click.echo(" ready." if executables else "")
    return executables


def _codex_for_login() -> str:
    """The Codex whose own sign-in `bello runtime login openai-codex` opens.

    BELLO_CODEX_BINARY, else the codex on PATH, else Bello's pinned helper, prepared as a run prepares it.
    The login runs with the person's environment unchanged, so it lands in their usual Codex home.
    """
    override = os.environ.get("BELLO_CODEX_BINARY", "").strip()
    if override:
        return override
    from supervisor.runtime.subscriptions import _which, codex_helper_pinned
    found = _which("codex")
    if found is not None:
        return found
    executables = _prepare_codex_helpers() if codex_helper_pinned() else []
    if not executables:
        raise RuntimeError("No Codex CLI was found and Bello pins no Codex helper for this platform: install the "
                           "Codex CLI, then sign in with: bello runtime login openai-codex")
    return executables[0]


def _prepare_claude_cli_message() -> str:
    from supervisor.runtime.claude_cli import download_size, managed_release
    release = managed_release()
    if release is None:
        return "Checking the official Claude Code CLI bundled with claude-agent-sdk..."
    return (f"Preparing the official Claude Code CLI {release.cli_version} "
            f"(downloaded once from Anthropic if needed, ~{download_size(release) // 1_000_000} MB)...")


def _prepare_claude_cli():
    """Download only through the shared official-CLI readiness contract."""
    from supervisor.runtime.claude import ClaudeBackend
    return ClaudeBackend._official_cli(prepare=True)


@runtime_group.command("clean")
@click.option("--now", "at_once", is_flag=True,
              help="Also remove at once the versions no Bello has recorded a use of (left by older Bello "
                   "releases), instead of 7 days after they were first seen; never while a running program "
                   "uses one, or while a Bello that may start one runs (a task, bello config, bello describe).")
def runtime_clean_command(at_once: bool) -> None:
    """Remove old Codex helper, Claude Code and Pi versions that no Bello can be using.

    A version stays while a Bello process uses it, while it is being installed, and
    for 7 days after its last use; this Bello's own versions always stay. Bello also
    does this by itself after it installs a new version.
    """
    from supervisor.runtime.runtime_versions import megabytes, remove_unused_versions
    outcomes = remove_unused_versions(at_once=at_once)
    freed = sum(outcome.size for outcome in outcomes if outcome.removed)
    if not outcomes:
        click.echo("Nothing to remove; freed 0.0 MB.")
        return
    for outcome in outcomes:
        verb = "Removed" if outcome.removed else "Kept"
        click.echo(f"{verb} {outcome.component} {outcome.label} ({megabytes(outcome.size)})"
                   + (f": {outcome.reason}" if outcome.reason else ""))
    click.echo(f"Freed {megabytes(freed)}.")


def _ensure_claude_sdk() -> None:
    """Install the pinned claude-agent-sdk into Bello's environment when it is missing."""
    from supervisor.runtime.dependency_install import ensure_claude_sdk
    ensure_claude_sdk(click.echo)


@runtime_group.group("windows-sandbox")
def runtime_windows_sandbox_group() -> None:
    """Inspect or explicitly prepare fixed Windows sandbox host permissions."""


@runtime_windows_sandbox_group.command("status")
@click.option("--drive", help="Check only this fixed local drive root, for example D:.")
@click.option("--null-device", is_flag=True, help="Check only access to the fixed NUL device.")
@click.option("--network", is_flag=True, help="Check the fixed offline-network isolation service.")
def runtime_windows_sandbox_status(drive: str | None, null_device: bool, network: bool) -> None:
    """Check the host permission without changing it or requesting elevation."""
    from supervisor.runtime.windows_sandbox import WindowsSandboxError, host_preparation
    try:
        result = host_preparation("status", drive=drive, null_device=null_device, **({"network": True} if network else {}))
    except WindowsSandboxError as exc:
        raise click.ClickException(str(exc)) from exc
    if network:
        click.echo("Windows offline network isolation is prepared." if result["prepared"]
                   else "Windows offline network isolation needs administrator setup.")
        click.echo(f"Service: {result['serviceName']}; active runs: {result['activeLeases']}; retained leases: {result['retainedLeases']}.")
        if not result["prepared"]:
            click.echo("In an administrator terminal, run: bello runtime windows-sandbox prepare --network")
        return
    if null_device:
        click.echo("Windows sandbox NUL access is prepared." if result["prepared"]
                   else "Windows sandbox NUL access needs administrator setup.")
        if not result["prepared"]:
            click.echo("In an administrator terminal, run: bello runtime windows-sandbox prepare --null-device")
        click.echo("Windows resets this device permission on reboot; check it again after restarting Windows.")
        click.echo("This checks host preparation only, not every workspace or sandbox operation.")
        return
    targets = ", ".join(target["path"] for target in result["targets"])
    if result["prepared"]:
        click.echo(f"Windows sandbox metadata access is prepared for {targets}")
    else:
        click.echo("Windows sandbox metadata access needs one-time administrator setup.")
        suffix = f" --drive {drive.upper()}" if drive else ""
        click.echo(f"In an administrator terminal, run: bello runtime windows-sandbox prepare{suffix}")
    click.echo("This checks host preparation only, not every workspace or sandbox operation.")


def _windows_sandbox_change(operation: str, *, yes: bool, drive: str | None = None,
                            null_device: bool = False, network: bool = False) -> None:
    from supervisor.runtime.windows_sandbox import WindowsSandboxError, host_preparation
    if network:
        if drive is not None or null_device:
            raise click.ClickException("Select only one of --network, --null-device, or --drive.")
        _windows_network_change(operation, yes=yes)
        return
    # Perform a read-only check first, including platform/helper validation.
    try:
        current = host_preparation("status", drive=drive, null_device=null_device)
    except WindowsSandboxError as exc:
        raise click.ClickException(str(exc)) from exc
    removing = operation == "remove"
    present = current["prepared"] if null_device else any(target["prepared"] for target in current["targets"])
    if (not removing and current["prepared"]) or (removing and not present):
        click.echo("Permission already prepared." if not removing else "Permission already absent.")
        return
    verb = "Remove" if removing else "Add"
    targets = current["path"] if null_device else ", ".join(target["path"] for target in current["targets"])
    if null_device:
        click.echo(
            f"{verb} the Bello-named read/write permission on the fixed device {targets} only. "
            "NUL returns empty input and discards writes. This does not grant access to files or other devices."
        )
        click.echo("Windows resets this permission on reboot; preparation may be needed again afterwards.")
    else:
        click.echo(
            f"{verb} the persistent Bello-named metadata permission on these fixed directories only: {targets}. "
            "It does not grant directory listing, file contents, writes, or inherited access."
        )
    if removing:
        click.echo("Stop Bello runs first; removing this permission can interrupt their tools.")
    click.echo("Run this setup command in an administrator terminal; run tasks normally afterwards.")
    if not yes:
        click.confirm(f"{verb} this permission?", abort=True)
    try:
        result = host_preparation("remove" if removing else "prepare", drive=drive, null_device=null_device)
    except WindowsSandboxError as exc:
        raise click.ClickException(str(exc)) from exc
    if (
        result["capabilitySid"] != current["capabilitySid"]
        or (null_device and result["path"] != current["path"])
        or (not null_device and (
            result["systemRoot"] != current["systemRoot"]
            or {target["kind"]: target["path"] for target in result["targets"]}
            != {target["kind"]: target["path"] for target in current["targets"]}
        ))
    ):
        raise click.ClickException("The helper reported a different setup target; verify host preparation before continuing.")
    click.echo(
        f"Windows sandbox {'NUL' if null_device else 'metadata'} permission {'removed' if removing else 'prepared'} "
        f"for {targets}."
    )


def _windows_network_change(operation: str, *, yes: bool) -> None:
    from supervisor.runtime.windows_sandbox import WindowsSandboxError, host_preparation
    try:
        current = host_preparation("status", network=True)
    except WindowsSandboxError as exc:
        raise click.ClickException(str(exc)) from exc
    removing = operation == "remove"
    if (removing and not current["installed"]) or (not removing and current["prepared"]):
        click.echo("Offline network service already absent." if removing else "Offline network service already prepared.")
        return
    if current["activeLeases"] or current["retainedLeases"]:
        raise click.ClickException("Finish active Bello runs and resolve retained sandbox leases before changing the network service.")
    verb = "Remove" if removing else "Install or update"
    click.echo(f"{verb} the fixed BelloOfflineNetwork service at {current['installPath']}.")
    click.echo("This Windows service runs as LocalSystem and only manages fixed blocking rules for Bello sandboxes. Agent commands still run without administrator rights.")
    click.echo("It starts with Windows. No API keys or model calls are involved. Other applications' firewall rules are preserved.")
    click.echo("Run this command in an administrator terminal; run tasks normally afterwards.")
    if not yes:
        click.confirm(f"{verb} this service?", abort=True)
    try:
        result = host_preparation(operation, network=True)
    except WindowsSandboxError as exc:
        raise click.ClickException(str(exc)) from exc
    if result["installPath"] != current["installPath"] or result["serviceName"] != current["serviceName"]:
        raise click.ClickException("The helper reported a different network service target; inspect setup before continuing.")
    click.echo("Offline network service removed." if removing else "Offline network service prepared.")


@runtime_windows_sandbox_group.command("prepare")
@click.option("--yes", is_flag=True, help="Confirm the selected fixed permission change without prompting.")
@click.option("--drive", help="Prepare only this fixed local drive root, for example D:.")
@click.option("--null-device", is_flag=True, help="Prepare only read/write access to the fixed NUL device.")
@click.option("--network", is_flag=True, help="Install the fixed offline-network service (administrator only).")
def runtime_windows_sandbox_prepare(yes: bool, drive: str | None, null_device: bool, network: bool) -> None:
    """Fixed permission setup. Requires an administrator terminal."""
    _windows_sandbox_change("prepare", yes=yes, drive=drive, null_device=null_device, network=network)


@runtime_windows_sandbox_group.command("remove")
@click.option("--yes", is_flag=True, help="Confirm removal of the selected fixed permission without prompting.")
@click.option("--drive", help="Remove preparation only from this fixed local drive root, for example D:.")
@click.option("--null-device", is_flag=True, help="Remove only Bello's fixed NUL device permission.")
@click.option("--network", is_flag=True, help="Remove the fixed offline-network service after all runs finish.")
def runtime_windows_sandbox_remove(yes: bool, drive: str | None, null_device: bool, network: bool) -> None:
    """Remove the setup permission. Stop runs first; requires an administrator terminal."""
    _windows_sandbox_change("remove", yes=yes, drive=drive, null_device=null_device, network=network)


@runtime_group.command("models")
@click.option("--engine", type=click.Choice(["all", "codex", "pi", "claude-code", "acp"]), default="all",
              show_default=True)
@click.option("--refresh", is_flag=True, help="Reload local Pi catalog/auth metadata (requires --engine pi; no network or login).")
def runtime_models_command(engine: str, refresh: bool = False) -> None:
    """List the configured provider/model catalog without making a model request.

    Codex is the one a run in this folder starts with its saved settings; a pinned
    helper that is not installed yet is reported, never downloaded.
    """
    import tempfile
    from supervisor.runtime.client import RuntimeClient
    if refresh and engine != "pi":
        raise click.UsageError("--refresh requires --engine pi (local catalog refresh only)")
    try:
        settings = load_project_config(Path.cwd(), create=False) if engine in {"all", "codex"} else None
    except ProjectConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    async def read_models(directory: Path) -> dict[str, Any]:
        client = RuntimeClient(cwd=directory)
        if settings is not None:
            client.configure_discovery(settings)
        try:
            await client.start()
            return await client.request("model/list", {
                "engines": ["codex", "pi", "claude-code", "acp"] if engine == "all" else [engine],
                "optionalEngines": engine == "all",
                **({"refresh": True} if refresh else {}),
            })
        finally:
            await client.stop()
    try:
        with tempfile.TemporaryDirectory(prefix="bello-models-") as temporary:
            result = asyncio.run(read_models(Path(temporary)))
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(result, indent=2, ensure_ascii=False))


@runtime_group.command("login")
@click.argument("provider")
def runtime_login_command(provider: str) -> None:
    """Authenticate with a provider's normal login flow; does not run an agent."""
    import contextlib
    import subprocess
    from supervisor.runtime.install import worker_command
    folder: contextlib.AbstractContextManager[str | None] = contextlib.nullcontext()
    try:
        if provider == "openai-codex":
            command = [_codex_for_login(), "login"]
        elif provider == "claude-code":
            # Login uses the same verified official CLI as every Bello run.
            from supervisor.runtime.claude_cli import managed_release
            _ensure_claude_sdk()
            if managed_release() is not None:
                click.echo(_prepare_claude_cli_message())
            command = [str(_prepare_claude_cli().path), "auth", "login"]
        elif provider.startswith("acp-"):
            # The harness's own sign-in flow; Bello never reads or stores its credentials.
            from supervisor.runtime.acp_harness import harness_for_provider, outside_repositories
            try:
                spec = harness_for_provider(provider)
            except KeyError as exc:
                raise RuntimeError(str(exc.args[0])) from exc
            command = spec.login_command()
            if command is None:
                raise RuntimeError(f"{spec.label} is not installed ({spec.executable} not found). "
                                   f"Install it: {spec.install_hint}")
            # OpenCode's sign-in opens its project for the current directory, which writes into a repository there.
            folder = outside_repositories(spec)
        else:
            command = worker_command()
            auth = Path(command[1]).with_name("auth.mjs")
            if not auth.is_file():
                raise RuntimeError("the Pi authentication entrypoint is missing from this installation")
            command = [command[0], str(auth), provider]
        with folder as cwd:
            completed = subprocess.run(command, check=False, cwd=cwd)
        if completed.returncode:
            raise RuntimeError(f"provider login exited with code {completed.returncode}")
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc


@cli.command("config")
@click.option("--apply", "apply_path", type=click.Path(exists=True, dir_okay=False, allow_dash=True),
              help="Save the settings in this JSON file ('-' reads stdin) without the editor: a full or partial "
                   "object with the keys bello config saves. start_over and protected_path keep their saved values.")
@click.option("--check", is_flag=True, help="With --apply: validate against the live model catalog; save nothing.")
def config_command(apply_path: str | None, check: bool) -> None:
    """Edit this folder's saved settings; --apply saves them from JSON without a terminal."""
    if check and apply_path is None:
        raise click.UsageError("--check requires --apply")
    if apply_path is not None:
        _apply_config(Path.cwd(), apply_path, check=check)
        return
    try:
        # Only read here: the editor creates a missing scaffold itself, after its terminal check.
        before = load_project_config(Path.cwd(), create=False)
        config = run_config_editor(Path.cwd())
    except (ProjectConfigError, RuntimeError) as exc:
        raise click.ClickException(str(exc)) from exc
    # Each change was saved when it was made; say whether anything changed.
    heading = "Saved Bello config" if config != before else "Bello config unchanged"
    click.echo(f"{heading}: {project_config_path(Path.cwd())}")
    _echo_config_summary(config)


def _apply_config(project_root: Path, apply_path: str, *, check: bool) -> None:
    from supervisor import config_apply

    try:
        # A byte order mark (Windows PowerShell writes one) is not part of the JSON.
        with click.open_file(apply_path, encoding="utf-8-sig") as stream:
            text = stream.read()
        outcome = config_apply.apply_project_config(
            project_root, config_apply.read_input(text), check=check,
            source="<stdin>" if apply_path == "-" else apply_path)
    except (config_apply.ConfigInputError, UnicodeDecodeError) as exc:
        raise click.BadParameter(str(exc), param_hint="'--apply'") from exc
    except (ProjectConfigError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    path = project_config_path(project_root)
    if outcome.errors or outcome.config is None:
        click.echo(f"Bello config not saved: {path}")
    else:
        heading = ("Bello config is valid (not saved)" if check
                   else "Saved Bello config" if outcome.saved else "Bello config unchanged")
        click.echo(f"{heading}: {path}")
        _echo_config_summary(outcome.config)
    if outcome.notice:
        click.echo(f"- note: {outcome.notice}")
    for issue in outcome.issues:
        click.echo(f"- {issue.level} [{issue.category}] {issue.title}: {issue.message}")
    if outcome.errors:
        raise click.exceptions.Exit(1)


def _echo_config_summary(config: ProjectConfig) -> None:
    click.echo(f"goal: {str(config.goal).lower()}")
    click.echo(f"coder-mod: {config.coder_mod}")
    click.echo(f"coder-intelligence: {config.coder_intelligence}")
    click.echo(f"revision-coder: {'on' if config.revision_coder_enabled else 'off'}")
    if config.revision_coder_enabled:
        click.echo(f"revision-coder-mod: {config.revision_coder_mod}")
        click.echo(f"revision-coder-intelligence: {config.revision_coder_intelligence}")
    # While Goal is on, completion review is mandatory and goal_runtime decides runtime supervision.
    required = " (required by goal)" if config.goal else ""
    if config.goal:
        click.echo(f"goal-runtime: {str(config.goal_runtime).lower()}")
    runtime_note = (required if config.goal_runtime and not config.runtime_enabled else
                    " (goal-runtime off)" if not config.goal_runtime else "") if config.goal else ""
    click.echo(f"runtime: {str(config.effective_runtime_enabled).lower()}{runtime_note}")
    click.echo(f"async-tools: {str(config.async_tools).lower()}")
    click.echo(f"no-need-for-context: {str(config.no_need_for_context.enabled).lower()}")
    if config.no_need_for_context.enabled:
        click.echo(f"context-threshold-tokens: {config.no_need_for_context.threshold_tokens}")
        if config.no_need_for_context.retain_tokens is not None:
            click.echo(f"context-retain-tokens: {config.no_need_for_context.retain_tokens}")
        else:
            click.echo(f"context-retain-percent: {config.no_need_for_context.retain_percent}")
    if config.effective_runtime_enabled:
        click.echo(f"runtime-mod: {config.runtime_mod}")
        click.echo(f"runtime-intelligence: {config.runtime_intelligence}")
        click.echo(f"cheap-runtime: {str(config.effective_cheap_runtime).lower()}")
    click.echo(
        f"completion-review: {str(config.effective_completion_review).lower()}"
        f"{required if not config.completion_review else ''}"
    )
    if config.effective_completion_review:
        click.echo(f"completion-mod: {config.completion_mod}")
        click.echo(f"completion-intelligence: {config.completion_intelligence}")
        if config.goal:
            click.echo("completion-returns: unlimited (goal)")
    if config.goal_adversary_after_returns:
        active = config.goal and config.adversary and config.adversary_runs > 0
        suffix = "" if active else " (inactive: requires goal and adversary)"
        click.echo(f"goal-adversary-after-returns: {config.goal_adversary_after_returns}{suffix}")
    click.echo(f"adversary: {str(config.adversary).lower()}")
    if config.adversary:
        click.echo(f"adversary-mod: {config.adversary_mod}")
        click.echo(f"adversary-intelligence: {config.adversary_intelligence}")
    click.echo(f"speed: {config.speed}" + (" (Bello Fast: OpenAI/Codex priority service tier)" if config.fast else ""))
    click.echo(f"log-distiller: {str(config.log_distiller.enabled).lower()}")
    if config.log_distiller.enabled:
        click.echo(f"distiller-model: {config.log_distiller.model_path or 'published model (automatic cache)'}")
    click.echo(f"describer: {str(config.describer.enabled).lower()} (runs with the run map)")
    click.echo(f"run-map: {config.run_map}")
    if config.describer.enabled:
        default = 'default (' + config.describer.effective_model(config.runtime_mod) + ')'
        click.echo(f"describer-mod: {config.describer.model or default}")
        click.echo(f"describer-intelligence: {config.describer.effort}")


def _version_callback(ctx: click.Context, value: bool) -> None:
    if not value or ctx.resilient_parsing:
        return
    click.echo(_format_version_report())
    ctx.exit(0)


def _format_version_report() -> str:
    status = update_check.check_for_update()
    info = status.install_info
    lines = [f"Bello {info.version}"]
    if status.state == update_check.UpdateState.CURRENT:
        lines.append(f"latest: {status.latest_version or info.version}")
        lines.append("status: up to date")
    elif status.state == update_check.UpdateState.OUTDATED:
        lines.append(f"installed: {info.version}")
        lines.append(f"latest:    {status.latest_version}")
        lines.append("status: update available")
        lines.extend(["", "Run:", "  bello update"])
    else:
        lines.append("status: unknown")
        lines.append(f"warning: Could not check for Bello updates: {status.warning or 'unknown error'}")
    return "\n".join(lines)


def _startup_update_gate() -> None:
    if update_check.skip_update_check_enabled():
        return
    status = update_check.check_for_update()
    if status.state == update_check.UpdateState.UNKNOWN:
        click.echo(
            f"Warning: Could not check for Bello updates: {status.warning or 'unknown error'}",
            err=True,
        )
        return
    if status.state == update_check.UpdateState.CURRENT:
        return

    if not sys.stdin.isatty():
        click.echo(_format_update_available_message(status), err=True)
        click.echo(
            f"Bello is not running from a TTY; continuing without prompting. "
            f"Set {update_check.SKIP_UPDATE_CHECK_ENV}=1 to bypass this check.",
            err=True,
        )
        return

    click.echo(_format_update_available_message(status))
    while True:
        selection = input("Selection [u/c/q]: ").strip().lower()
        if selection == "u":
            _update_and_reexec(status)
            return
        if selection == "c":
            return
        if selection == "q":
            raise click.exceptions.Exit(0)
        click.echo("Please choose u, c, or q.")


def _format_update_available_message(status: update_check.UpdateStatus) -> str:
    info = status.install_info
    return "\n".join(
        [
            "A newer Bello version is available.",
            "",
            f"Installed: {info.version}",
            f"Latest:    {status.latest_version}",
            "",
            "Choose:",
            "  [u] update now and rerun this command",
            "  [c] continue with the installed version",
            "  [q] quit",
            "",
        ]
    )


def _update_and_reexec(status: update_check.UpdateStatus) -> None:
    click.echo("Updating Bello and preparing its execution dependencies...")
    try:
        update_check.run_update(status.install_info)
    except update_check.UpdateCheckError as exc:
        raise click.ClickException(str(exc)) from exc
    os.execvp(sys.argv[0], sys.argv)


def _run_async_cleanly(coro: Coroutine[Any, Any, Any]) -> None:
    loop = asyncio.new_event_loop()
    exit_code = 0
    try:
        asyncio.set_event_loop(loop)
        result = loop.run_until_complete(coro)
        if isinstance(result, int):
            exit_code = result
    finally:
        pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.run_until_complete(loop.shutdown_default_executor())
        asyncio.set_event_loop(None)
        loop.close()
    sys.exit(exit_code)


async def _run_bello(settings: RunSettings) -> int:
    controller = BelloController(
        Path.cwd(),
        task_path=settings.task_path,
        plan_path=settings.plan_path,
        coder_model=settings.coder_model,
        runtime_model=settings.runtime_model,
        completion_model=settings.completion_model,
        adversary_model=settings.adversary_model,
        coder_intelligence=settings.coder_intelligence,
        runtime_intelligence=settings.runtime_intelligence,
        completion_intelligence=settings.completion_intelligence,
        adversary_intelligence=settings.adversary_intelligence,
        fast=settings.fast,
        overwrite_state=settings.start_over,
        declared_grading_roots=settings.protected_paths,
        clean_workspace=settings.clean,
        goal=settings.goal,
        goal_adversary_after_returns=settings.goal_adversary_after_returns,
        goal_runtime=settings.goal_runtime,
        # Goal is passed separately; the controller applies goal_runtime itself.
        runtime_enabled=settings.runtime_enabled if settings.runtime_choice is None else settings.runtime_choice,
        async_tools=settings.async_tools,
        no_need_for_context=settings.no_need_for_context,
        log_distiller=settings.log_distiller,
        describer=settings.describer,
        adversary_enabled=settings.adversary,
        adversary_runs=settings.adversary_runs,
        completion_review=settings.completion_review,
        project_config=(settings.project_config if settings.project_config is not None
                        else load_project_config(Path.cwd(), create=False)),
        recovery_enabled=settings.recovery_enabled,
    )
    await controller.run()
    status = controller.store.get_bello_config().status
    if status == BelloStatus.PROVIDER_FAILURE:
        return 2
    return 0


@dataclass(frozen=True)
class RunSettings:
    task_path: Path | None
    plan_path: Path | None
    coder_model: str
    runtime_model: str
    completion_model: str
    adversary_model: str
    coder_intelligence: str
    runtime_intelligence: str
    completion_intelligence: str
    adversary_intelligence: str
    fast: bool
    start_over: bool
    protected_paths: tuple[Path, ...]
    clean: bool
    completion_review: bool
    adversary: bool
    adversary_runs: int
    goal: bool = False
    goal_adversary_after_returns: int = 0
    # Goal's own runtime switch; inert unless goal is true.
    goal_runtime: bool = True
    # Effective runtime supervision for this run (Goal applies goal_runtime).
    runtime_enabled: bool = True
    # Runtime switch before Goal applies goal_runtime (None: same as runtime_enabled).
    runtime_choice: bool | None = None
    async_tools: bool = True
    no_need_for_context: NoNeedForContextConfig = field(default_factory=NoNeedForContextConfig)
    log_distiller: LogDistillerConfig = field(default_factory=LogDistillerConfig)
    # One-run describer switch (None: the saved describer setting decides; never saved).
    describer: bool | None = None
    recovery_enabled: bool = True
    # Messages for explicit choices that Goal overrides (shown once at startup).
    goal_notices: tuple[str, ...] = ()
    # The configuration these settings were resolved from (None: read it again).
    project_config: ProjectConfig | None = field(default=None, compare=False, repr=False)


def _resolve_run_settings(
    *,
    project_config: ProjectConfig,
    task_path: Path | None = None,
    plan_path: Path | None = None,
    coder_model: str | None = None,
    runtime_model: str | None = None,
    completion_model: str | None = None,
    adversary_model: str | None = None,
    legacy_supervisor_model: str | None = None,
    coder_intelligence: str | None = None,
    runtime_intelligence: str | None = None,
    completion_intelligence: str | None = None,
    adversary_intelligence: str | None = None,
    legacy_supervisor_intelligence: str | None = None,
    fast: bool | None = None,
    start_over: bool | None = None,
    protected_paths: tuple[Path, ...] = (),
    clean: bool | None = None,
    goal: bool | None = None,
    goal_adversary_after_returns: int | None = None,
    goal_runtime: bool | None = None,
    runtime_enabled: bool | None = None,
    async_tools: bool | None = None,
    no_need_for_context_enabled: bool | None = None,
    no_need_for_context_threshold_tokens: int | None = None,
    no_need_for_context_retain_percent: float | None = None,
    no_need_for_context_retain_tokens: int | None = None,
    log_distiller_enabled: bool | None = None,
    distiller_model_path: Path | None = None,
    describer_enabled: bool | None = None,
    completion_review: bool | None = None,
    adversary: bool | None = None,
    adversary_runs: int | None = None,
) -> RunSettings:
    if legacy_supervisor_model is not None:
        if runtime_model is not None or completion_model is not None:
            raise RuntimeError("--super-mod cannot be combined with --runtime-mod or --completion-mod")
        runtime_model = legacy_supervisor_model
        completion_model = legacy_supervisor_model
    if legacy_supervisor_intelligence is not None:
        if runtime_intelligence is not None or completion_intelligence is not None:
            raise RuntimeError(
                "--super-intelligence cannot be combined with --runtime-intelligence or --completion-intelligence"
            )
        runtime_intelligence = legacy_supervisor_intelligence
        completion_intelligence = legacy_supervisor_intelligence

    selected_coder_model = coder_model or project_config.coder_mod
    selected_runtime_model = runtime_model or project_config.runtime_mod
    selected_completion_model = completion_model or project_config.completion_mod
    selected_adversary_model = adversary_model or project_config.adversary_mod
    selected_coder_intelligence = coder_intelligence or project_config.coder_intelligence
    selected_runtime_intelligence = runtime_intelligence or project_config.runtime_intelligence
    selected_completion_intelligence = completion_intelligence or project_config.completion_intelligence
    selected_adversary_intelligence = adversary_intelligence or project_config.adversary_intelligence
    selected_goal = project_config.goal if goal is None else goal
    selected_goal_checkpoint = (project_config.goal_adversary_after_returns
                                if goal_adversary_after_returns is None else goal_adversary_after_returns)
    if (not isinstance(selected_goal_checkpoint, int) or isinstance(selected_goal_checkpoint, bool)
            or selected_goal_checkpoint < 0):
        raise RuntimeError("goal_adversary_after_returns must be a non-negative integer")
    selected_goal_runtime = project_config.goal_runtime if goal_runtime is None else goal_runtime
    if not isinstance(selected_goal_runtime, bool):
        raise RuntimeError("goal_runtime must be true or false")
    selected_runtime_enabled = project_config.runtime_enabled if runtime_enabled is None else runtime_enabled
    # The run's own switch. The controller applies Goal itself and records this
    # choice, so a Goal run never rewrites the saved runtime preference.
    runtime_choice = selected_runtime_enabled
    selected_completion_review = project_config.completion_review if completion_review is None else completion_review
    goal_notices: list[str] = []
    if selected_goal:
        # Goal makes completion review mandatory and its own goal_runtime switch decides runtime
        # supervision (default on). Smart Execution is deliberately not touched: it keeps its own
        # default and any explicit choice.
        if selected_goal_runtime and not selected_runtime_enabled:
            goal_notices.append(
                "Goal mode requires runtime supervision; "
                + ("ignoring --no-runtime." if runtime_enabled is False
                   else "the saved runtime=false is overridden for this run.")
            )
        if not selected_goal_runtime and runtime_enabled is True:
            goal_notices.append("Goal runtime supervision is off (goal_runtime=false); ignoring --runtime.")
        elif not selected_goal_runtime and goal_runtime is None:
            # A dormant saved choice (possibly recorded by a non-Goal run) must not
            # silently reduce a Goal run's protection.
            goal_notices.append(
                "Goal runs without runtime supervision (saved goal_runtime=false): network is enabled inside "
                "the filesystem sandbox and outside-sandbox escalation is unavailable; --goal-runtime turns it "
                "on for this run."
            )
        if completion_review is False:
            goal_notices.append("Goal mode requires completion review; ignoring --completion-review false.")
        selected_runtime_enabled = selected_goal_runtime
        selected_completion_review = True
    selected_adversary = (
        adversary if adversary is not None
        else (adversary_runs > 0 if adversary_runs is not None else project_config.adversary)
    )
    selected_distiller = replace(
        project_config.log_distiller,
        enabled=project_config.log_distiller.enabled if log_distiller_enabled is None else log_distiller_enabled,
        model_path=project_config.log_distiller.model_path if distiller_model_path is None else str(distiller_model_path),
    )
    if no_need_for_context_retain_percent is not None and no_need_for_context_retain_tokens is not None:
        raise ProjectConfigError("--context-retain-tokens and --context-retain-percent are mutually exclusive")
    context_retention = {}
    if no_need_for_context_retain_tokens is not None:
        context_retention = {"retain_tokens": no_need_for_context_retain_tokens, "retain_percent": None}
    elif no_need_for_context_retain_percent is not None:
        context_retention = {"retain_percent": no_need_for_context_retain_percent, "retain_tokens": None}
    selected_context = replace(
        project_config.no_need_for_context,
        enabled=(project_config.no_need_for_context.enabled if no_need_for_context_enabled is None
                 else no_need_for_context_enabled),
        threshold_tokens=(project_config.no_need_for_context.threshold_tokens
                          if no_need_for_context_threshold_tokens is None else no_need_for_context_threshold_tokens),
        **context_retention,
    )
    selected_adversary_runs = project_config.adversary_runs if adversary_runs is None else adversary_runs
    _validate_context_threshold(
        selected_context, project_config, coder_model=selected_coder_model, completion_model=selected_completion_model,
        adversary_model=selected_adversary_model, completion_review=selected_completion_review,
        adversary=selected_adversary and selected_adversary_runs > 0,
    )
    _validate_model_intelligence("coder", selected_coder_model, selected_coder_intelligence)
    if project_config.revision_coder_enabled and (selected_completion_review or selected_adversary):
        _validate_model_intelligence(
            "revision coder",
            project_config.revision_coder_mod,
            project_config.revision_coder_intelligence,
        )
    if selected_runtime_enabled:
        _validate_model_intelligence("runtime", selected_runtime_model, selected_runtime_intelligence)
    if selected_completion_review:
        _validate_model_intelligence("completion", selected_completion_model, selected_completion_intelligence)
    if selected_adversary:
        _validate_model_intelligence("adversary", selected_adversary_model, selected_adversary_intelligence)
    selected_task = task_path if task_path is not None else Path(project_config.task) if project_config.task else None
    selected_protected_paths = protected_paths or tuple(Path(path) for path in project_config.protected_path)
    return RunSettings(
        task_path=selected_task,
        plan_path=plan_path,
        coder_model=selected_coder_model,
        runtime_model=selected_runtime_model,
        completion_model=selected_completion_model,
        adversary_model=selected_adversary_model,
        coder_intelligence=selected_coder_intelligence,
        runtime_intelligence=selected_runtime_intelligence,
        completion_intelligence=selected_completion_intelligence,
        adversary_intelligence=selected_adversary_intelligence,
        fast=project_config.fast if fast is None else fast,
        start_over=project_config.start_over if start_over is None else start_over,
        protected_paths=selected_protected_paths,
        clean=project_config.clean if clean is None else clean,
        goal=selected_goal,
        goal_adversary_after_returns=selected_goal_checkpoint,
        goal_runtime=selected_goal_runtime,
        goal_notices=tuple(goal_notices),
        runtime_enabled=selected_runtime_enabled,
        runtime_choice=runtime_choice,
        async_tools=project_config.async_tools if async_tools is None else async_tools,
        no_need_for_context=selected_context,
        log_distiller=selected_distiller,
        describer=describer_enabled,
        completion_review=selected_completion_review,
        # An explicit --adversary wins; otherwise an explicit --adversary-runs implies on/off (0 = off).
        adversary=selected_adversary,
        adversary_runs=project_config.adversary_runs if adversary_runs is None else adversary_runs,
        project_config=project_config,
    )


def _validate_context_threshold(context: NoNeedForContextConfig, project_config: ProjectConfig, *, coder_model: str,
                                completion_model: str, adversary_model: str, completion_review: bool,
                                adversary: bool) -> None:
    """Refuse a No Need For Context threshold below the minimum of an active role's engine (config validation)."""
    from supervisor.config_validation import context_threshold_issues, preflight_profiles

    policies = [("multi_agent", project_config.multi_agent)]
    if completion_review:
        policies.append(("completion_multi_agent", project_config.completion_multi_agent))
    if adversary:
        policies.append(("adversary_multi_agent", project_config.adversary_multi_agent))
    uses = preflight_profiles(
        coder=(coder_model, ""),
        completion=(completion_model, "") if completion_review else None,
        revision_coder=((project_config.revision_coder_mod, "")
                        if project_config.revision_coder_enabled and (completion_review or adversary) else None),
        adversary=(adversary_model, "") if adversary else None,
        policies=policies,
    )
    for issue in context_threshold_issues(context, uses):
        raise RuntimeError(issue.message)


def _validate_model_intelligence(role: str, model: str, intelligence: str) -> None:
    if removed := removed_model_message(model):
        raise RuntimeError(f"{role} model {removed}")
    supported = intelligence_choices_for_model(model)
    if intelligence in supported:
        return
    choices = ", ".join(supported)
    raise RuntimeError(f"{role} model {model} does not support reasoning effort {intelligence}; choose one of: {choices}")


def _normalize_optional_bool_args(args: list[str]) -> list[str]:
    normalized: list[str] = []
    for index, arg in enumerate(args):
        if arg in OPTIONAL_BOOL_FLAGS:
            next_arg = args[index + 1] if index + 1 < len(args) else None
            normalized.append(arg)
            if next_arg is None or next_arg.startswith("-") or next_arg.strip().lower() not in BOOL_WORDS:
                normalized.append("true")
            continue
        normalized.append(arg)
    return normalized


def _is_file(name: str) -> bool:
    # Before Python 3.14 a long text (one name over 255 bytes) or a NUL raises instead of answering False.
    try:
        return Path(name).is_file()
    except (OSError, ValueError):
        return False


def _task_argument(group: click.Group, ctx: click.Context, args: list[str]) -> list[str]:
    """`bello "fix the login"` and `bello TASK.md`: the task named in the command, as an option.

    The first word that is neither an option nor an option's value decides. A Bello
    command (ui, config, ...) stays a command. The name of an existing file is the task
    file, as with --task FILE. Text with a space in it is the task itself: Bello keeps
    it in its state folder (supervisor/task_text.py). Any other single word stays what
    it was: an unknown command.
    """

    takes_value = {name for param in group.get_params(ctx) if isinstance(param, click.Option)
                   and not param.is_flag and not param.count for name in param.opts}
    positions: list[int] = []
    task_options: list[str] = []
    index = 0
    while index < len(args):
        token = args[index]
        if token == "--":
            positions.extend(range(index + 1, len(args)))
            break
        if token.startswith("-") and token != "-":
            name, equals, value = token.partition("=")
            if name == "--task":
                if equals:
                    task_options.append(value)
                elif index + 1 < len(args):
                    task_options.append(args[index + 1])
            index += 2 if token in takes_value else 1
            continue
        if not positions and group.get_command(ctx, token) is not None:
            return args
        positions.append(index)
        index += 1
    if not positions:
        return args
    if len(positions) > 1:
        raise click.UsageError('Give the task as one argument: put the text in quotes, for example '
                               'bello "fix the login".', ctx=ctx)
    token = args[positions[0]]
    rest = args[:positions[0]] + args[positions[0] + 1:]
    if not token.strip():
        raise click.UsageError("the task text is empty", ctx=ctx)
    if _is_file(token):
        given = Path(token).resolve()
        if any(Path(value).resolve() != given for value in task_options):
            raise click.UsageError("Give the task once: as a file name or with --task, not both.", ctx=ctx)
        return ["--task", token, *rest]
    if not any(character.isspace() for character in token.strip()):
        return args
    from supervisor.task_text import TaskTextError, task_text_path
    try:
        stored = task_text_path(Path.cwd(), token).resolve()
    except TaskTextError as exc:
        raise click.UsageError(str(exc), ctx=ctx) from exc
    # A restart after a crash names the task text's own file with --task: that is the same task.
    if any(Path(value).resolve() != stored for value in task_options):
        raise click.UsageError("Give the task either as text or with --task, not both.", ctx=ctx)
    return ["--task-text", token, *rest]


if __name__ == "__main__":
    cli()
