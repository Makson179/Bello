from __future__ import annotations

import json
import os
import tomllib
from importlib.resources import files
from pathlib import Path
from typing import Any

from supervisor.schemas import SupervisorWakePacket


PROMPTS_ENV_VAR = "BELLO_PROMPTS_FILE"
PROMPTS_RESOURCE = "prompts.toml"
_PLAN_GUIDANCE_TEMPLATE = (
    "Read the advisory plan at `{plan_path}` before working. Treat it as a working hypothesis, "
    "not a binding specification: verify its assumptions against the workspace, and deviate when "
    "implementation reveals new facts or nuances. Do not copy or summarize the plan into workspace "
    "files, Bello runtime state, or your final message."
)
# Only when Bello rewrote the copy's Git history; deliberately silent about why.
_HISTORY_NOTE = (
    "Git note: commit ids in this workspace differ from the original repository; the message of each "
    "commit copied from it ends with `Bello-original-commit: <original id>` naming the original commit."
)
# Goal mode only. The file is the coder's own optional working memory: there is no parser, score
# gate or controller-side memory behind it, and the file need not exist.
GOAL_MAP_FILENAME = "GOAL_MAP.md"
GOAL_CODER_GUIDANCE = (
    f"Goal mode: maintain a concise {GOAL_MAP_FILENAME} in the workspace root with the approaches you "
    "tried, what each one observed (results and where the evidence is), and promising untried ideas. "
    "Consult it before choosing an approach and after any loss of context. Repeat an approach that "
    "failed only when something relevant has changed, and record what changed. Update it after each "
    "meaningful experiment using incremental edits, not a whole-map rewrite. Compact only when the map "
    "grows unwieldy: preserve history, results, and evidence in an append-only archive with attempt/version "
    "pointers in the working map. Never erase past outcomes."
)
GOAL_RUNTIME_GUIDANCE = (
    "Goal mode: GOAL_MAP.md is the coder's working memory, not proof of its claims. When "
    "goal_progress_review is true, make a bounded progress review: read the relevant map entries and "
    "compare them with current work and available results, keeping attempt/version identities clear. "
    "Otherwise consult relevant map history only when the current trigger needs it, not on every wake. "
    "Distinguish a meaningfully changed hypothesis, a relevant implementation change, or new diagnostic "
    "evidence from repeating the same approach unchanged. A flat score alone does not establish a loop; "
    "different hypotheses can legitimately produce the same result. If current evidence establishes "
    "a single failed check, unfinished work, several coherent attempts, or an unchanged retest used to "
    "confirm a baseline, those facts alone do not justify intervention or restart during Goal exploration. "
    "Changed hypotheses and meaningful diagnostics count as progress even before measured results improve. "
    "If current evidence establishes "
    "actual repetition or a sustained plateau, you may return decision=noop with a brief, optional "
    "advisory_to_coder offering up to 2-3 short strategic ideas worth considering. Ground the ideas in "
    "the relevant attempts/versions and available evidence, not a detailed implementation plan. The "
    "coder may ignore the ideas and continue its approach without having to justify that choice. "
    "Never require a pivot solely because the score has plateaued. "
    "A short supportive phrase is fine. This is not an intervention, restart reason, standing constraint, "
    "or requirement to follow the suggestion; keep message_to_coder and persistent_decision null. "
    "Do not launch a new evaluation merely to justify an advisory. If the map is absent or evidence is "
    "insufficient, say so without inventing a loop or making map existence/format a new requirement."
)
GOAL_COMPLETION_GUIDANCE = (
    "Goal mode: verify the task's original objectives against current evidence. Return the work only "
    "for a concrete unmet requirement, for example a measured 65/100 where the task requires 70/100; "
    "apply the same rule to non-numeric requirements. When the stated objectives and constraints are "
    "met, accept. Do not invent requirements, raise the targets, or block on optional polish. Tie "
    "every return to the unmet requirement and its evidence."
)


def with_goal_guidance(prompt: str, *, goal: bool = False) -> str:
    """Prefix the brief Goal coder guidance; the prompt is unchanged unless Goal is on."""
    return f"{GOAL_CODER_GUIDANCE}\n\n{prompt}" if goal else prompt


def build_coder_prompt(
    task_path: Path, *, plan_path: Path | None = None, goal: bool = False, history_rewritten: bool = False
) -> str:
    return _build_coder_prompt(
        "coder_initial", task_path=task_path, plan_path=plan_path, goal=goal, history_rewritten=history_rewritten
    )


def build_restart_prompt(
    task_path: Path, *, plan_path: Path | None = None, goal: bool = False, history_rewritten: bool = False
) -> str:
    return _build_coder_prompt(
        "coder_restart", task_path=task_path, plan_path=plan_path, goal=goal, history_rewritten=history_rewritten
    )


def build_revision_prompt(
    task_path: Path, reviewer_feedback: str, *, goal: bool = False, history_rewritten: bool = False
) -> str:
    template = _insert_guidance(_template("coder_revision"), "{history_note}", _history_note(history_rewritten))
    return with_goal_guidance(
        template
        .replace("{task_path}", str(task_path.resolve()))
        .replace("{reviewer_feedback}", reviewer_feedback),
        goal=goal,
    )


def _build_coder_prompt(
    template_name: str,
    *,
    task_path: Path,
    plan_path: Path | None,
    goal: bool = False,
    history_rewritten: bool = False,
) -> str:
    template = _insert_guidance(_template(template_name), "{history_note}", _history_note(history_rewritten))
    template = _insert_guidance(template, "{plan_guidance}", _plan_guidance(plan_path))
    return with_goal_guidance(template.replace("{task_path}", str(task_path.resolve())), goal=goal)


def _insert_guidance(template: str, placeholder: str, guidance: str) -> str:
    if placeholder in template:
        return template.replace(placeholder, guidance)
    if guidance:
        # Preserve support for older BELLO_PROMPTS_FILE overrides without
        # silently dropping the guidance. Prepending keeps their completion marker
        # and any other terminal instruction at the end of the custom prompt.
        return f"{guidance.lstrip()}\n\n{template}"
    return template


def _plan_guidance(plan_path: Path | None) -> str:
    if plan_path is None:
        return ""
    # The plan is exposed as a guarded copy inside Bello's disposable coder
    # workspace. Keep that local path instead of resolving the private source.
    guidance = _PLAN_GUIDANCE_TEMPLATE.replace("{plan_path}", str(plan_path.absolute()))
    return f"\n\n{guidance}"


def _history_note(history_rewritten: bool) -> str:
    return f"\n\n{_HISTORY_NOTE}" if history_rewritten else ""


def build_stateless_supervisor_prompt(packet: SupervisorWakePacket) -> str:
    raw_payload = packet.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
    section_names = _stateless_supervisor_section_names(packet)
    payload: dict[str, Any] = {
        "instructions": [_stateless_supervisor_section_text(name) for name in section_names],
        "prompt_sections": section_names,
    }
    if getattr(packet, "goal", False) is True:
        payload["instructions"].append(GOAL_RUNTIME_GUIDANCE)
        payload["prompt_sections"].append("goal_runtime")
    stable_fields = (
        "task_path",
        "task_contents",
        "progress_path",
        "decisions_path",
        "progress_total_entries",
        "progress_omitted_entries",
        "progress",
        "decisions_total_entries",
        "decisions_omitted_entries",
        "decisions",
    )
    for name in stable_fields:
        if name in raw_payload:
            payload[name] = raw_payload.pop(name)
    payload.update(raw_payload)
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"))


def build_completion_review_prompt(
    packet: SupervisorWakePacket,
    *,
    selective_context: dict[str, Any] | None = None,
    goal: bool = False,
) -> str:
    payload = dict(selective_context) if selective_context is not None else packet.model_dump(
        mode="json",
        exclude={
            "progress_path",
            "progress_total_entries",
            "progress_omitted_entries",
            "decisions_path",
            "decisions_total_entries",
            "decisions_omitted_entries",
            "adversary_report",
        },
    )
    section_names = _completion_review_section_names(packet)
    # Stable authored instructions and objective precede the changing evidence index.
    # The native engine's own system instructions remain untouched.
    result = {
        "instructions": [_stateless_supervisor_section_text(name) for name in section_names],
        "prompt_sections": section_names,
    }
    if goal:
        result["instructions"].append(GOAL_COMPLETION_GUIDANCE)
        result["prompt_sections"].append("goal")
    if "task_contents" in payload:
        result["task_contents"] = payload.pop("task_contents")
    result.update(payload)
    return json.dumps(result, indent=2)


def build_adv_report_controller_prompt(
    *,
    task_path: Path,
    raw_adversary_report_path: Path,
) -> str:
    payload = {
        "instructions": [_adv_report_controller_prompt_text()],
        "task_path": str(task_path.resolve()),
        "raw_adversary_report_path": str(raw_adversary_report_path.resolve()),
    }
    return json.dumps(payload, indent=2, sort_keys=True)


def build_adversary_prompt(
    packet: SupervisorWakePacket,
    *,
    previous_adversary_report: dict[str, Any] | None = None,
) -> str:
    payload = {
        "instructions": [
            _adversary_prompt_text(),
            (
                "Operational constraints for this run: start from this prompt only. If previous_adversary_report is "
                "present, use it only as regression context before searching for new issues. Actions that leave the "
                "sandbox (network access, host executables, anything outside the snapshot) go through the approval "
                "flow and are judged against the task: request one only when the task itself requires that access, "
                "never for independent research or convenience. Do not read hidden/private/id_private "
                "grading material or runtime history. You are running in a disposable snapshot of the submitted "
                "workspace, not the canonical workspace. You may create or edit disposable probe files inside this "
                "snapshot and /tmp, but do not request writes outside the snapshot. Return only the report requested "
                "by the report_format."
            ),
        ],
        "task_path": packet.task_path,
        "task_contents": packet.task_contents,
        "current_workspace_summary": packet.current_summary,
        "diff_summary": packet.diff_summary,
        "changed_files": [changed.model_dump(mode="json") for changed in packet.changed_files],
        "validation_freshness_summary": packet.validation_freshness_summary,
        # The adversary's job is to read the submitted solution and find bugs independently.
        # The validation ledger is intentionally NOT inlined: it is bloat the adversary's
        # instructions never use, and it would anchor its search to what was already tested.
        # It reads the code and runs its own probes in the snapshot.
        "previous_adversary_report": previous_adversary_report,
    }
    return json.dumps(payload, indent=2, sort_keys=True)


def build_cheap_runtime_prompt(packet: dict[str, Any]) -> str:
    payload = dict(packet)
    payload["instructions"] = [_cheap_runtime_prompt_text()]
    return json.dumps(payload, indent=2, sort_keys=True)


def _load_prompt_config() -> dict[str, Any]:
    override = os.environ.get(PROMPTS_ENV_VAR)
    if override:
        raw = Path(override).read_bytes()
    else:
        raw = files("supervisor.prompts").joinpath(PROMPTS_RESOURCE).read_bytes()
    data = tomllib.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError("prompt config must be a TOML table")
    return data


def _section(name: str) -> dict[str, Any]:
    value = _load_prompt_config().get(name)
    if not isinstance(value, dict):
        raise RuntimeError(f"missing prompt section [{name}] in {PROMPTS_RESOURCE}")
    return value


def _template(name: str) -> str:
    value = _section(name).get("template")
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError(f"prompt section [{name}] must define a non-empty template")
    return value


def _cheap_runtime_prompt_text() -> str:
    value = _section("cheap_runtime").get("text")
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError("[cheap_runtime] must define non-empty text")
    return value.strip()


def _adversary_prompt_text() -> str:
    value = _section("adversary").get("text")
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError("[adversary] must define non-empty text")
    return value.strip()


def _adv_report_controller_prompt_text() -> str:
    value = _section("adv_report_controller").get("text")
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError("[adv_report_controller] must define non-empty text")
    return value.strip()


def _stateless_supervisor_section_names(packet: SupervisorWakePacket) -> list[str]:
    root = _section("stateless_supervisor")
    body_sections = root.get("body_sections")
    if not isinstance(body_sections, list) or not body_sections:
        raise RuntimeError("[stateless_supervisor] must define body_sections")
    names = _section_name_list(body_sections, key="body_sections")
    if packet.handoff is not None:
        names.append("handoff")
    if packet.approval_context is not None or packet.triggering_server_request_id is not None:
        if packet.approval_context is not None and packet.approval_context.origin == "adversary_snapshot":
            names.append("adversary_approval")
        else:
            names.append("approval")
    if _include_action_review(packet):
        names.append("action_review")
    if packet.human_message is not None:
        names.append("human_message")
    return names


def _completion_review_section_names(packet: SupervisorWakePacket) -> list[str]:
    root = _section("stateless_supervisor")
    body_sections = root.get("completion_body_sections")
    if not isinstance(body_sections, list) or not body_sections:
        raise RuntimeError("[stateless_supervisor] must define completion_body_sections")
    return _section_name_list(body_sections, key="completion_body_sections")


def _section_name_list(value: list[Any], *, key: str) -> list[str]:
    names: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise RuntimeError(f"[stateless_supervisor] {key} must contain non-empty section names")
        names.append(item)
    return names


def _stateless_supervisor_section_text(name: str) -> str:
    root = _section("stateless_supervisor")
    sections = root.get("sections")
    if not isinstance(sections, dict):
        raise RuntimeError("[stateless_supervisor] must define [stateless_supervisor.sections.*] tables")
    section = sections.get(name)
    if not isinstance(section, dict):
        raise RuntimeError(f"missing stateless supervisor prompt block: {name}")
    text = section.get("text")
    if not isinstance(text, str) or not text.strip():
        raise RuntimeError(f"stateless supervisor prompt block {name} must define non-empty text")
    return text.strip()


def _include_action_review(packet: SupervisorWakePacket) -> bool:
    if getattr(packet, "goal", False) is True and getattr(packet, "goal_progress_review", False) is True:
        return True
    if packet.triggering_item_id is not None or packet.triggering_action is not None:
        return True
    summary = packet.current_summary.lower()
    return any(
        marker in summary
        for marker in (
            "progress check",
            "dirty",
            "reviewing latest state",
            "turn completed",
            "coder completed action",
            "supervisor check",
        )
    )
