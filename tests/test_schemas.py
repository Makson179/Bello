from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
import pytest

from supervisor.prompts import (
    PROMPTS_ENV_VAR,
    build_cheap_runtime_prompt,
    build_completion_review_prompt,
    build_coder_prompt,
    build_restart_prompt,
    build_revision_prompt,
    build_stateless_supervisor_prompt,
)
from supervisor.schemas.models import (
    ApprovalWakeContext,
    BelloConfig,
    HumanMessage,
    MultiAgentSettings,
    CompletionDecisionArtifact,
    CompletionReviewDecision,
    RestartHandoff,
    SubagentActivity,
    SubagentSummary,
    SupervisorDecision,
    SupervisorWakePacket,
    TriggeringAction,
    fill_omitted_nullable,
    nullable_properties_optional,
    openai_strict_json_schema_for_adv_report_controller_decision,
    openai_strict_json_schema_for_cheap_runtime_decision,
    openai_strict_json_schema_for_completion_review_decision,
    openai_strict_json_schema_for_supervisor_decision,
)


def test_bello_config_defaults_independent_reviewer_multi_agent_runtime_mirrors() -> None:
    config = BelloConfig.model_validate(
        {"project_root": "/workspace", "task_path": "TASK.md"}
    )
    expected = MultiAgentSettings().model_dump(mode="json")

    assert config.multi_agent == expected
    assert config.completion_multi_agent == expected
    assert config.adversary_multi_agent == expected
    assert config.completion_multi_agent is not config.multi_agent
    assert config.adversary_multi_agent is not config.completion_multi_agent


def test_bello_config_preserves_explicit_reviewer_multi_agent_runtime_mirrors() -> None:
    completion = {
        "enabled": True,
        "max_concurrent": 2,
        "default": {"model": "gpt-5.6-luna", "intelligence": "xhigh"},
        "allowed": {"gpt-5.6-luna": ["high", "xhigh"]},
    }
    adversary = {
        "enabled": True,
        "max_concurrent": 5,
        "default": {"model": "gpt-6.1-terra", "intelligence": "medium"},
        "allowed": {"gpt-6.1-terra": ["medium", "high"]},
    }

    config = BelloConfig.model_validate(
        {
            "project_root": "/workspace",
            "task_path": "TASK.md",
            "completion_multi_agent": completion,
            "adversary_multi_agent": adversary,
        }
    )

    assert config.completion_multi_agent == completion
    assert config.adversary_multi_agent == adversary


def _walk_schema(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk_schema(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_schema(item)


def test_supervisor_decision_schema_is_strict() -> None:
    schema = openai_strict_json_schema_for_supervisor_decision()

    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])
    assert "handoff" in schema["properties"]
    handoff_schema = schema["$defs"]["RestartHandoff"]
    assert set(handoff_schema["required"]) == set(handoff_schema["properties"])
    assert "complete" not in schema["$defs"]["SupervisorDecisionKind"]["enum"]


def test_completion_review_decision_schema_is_strict() -> None:
    schema = openai_strict_json_schema_for_completion_review_decision()

    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])
    assert schema["$defs"]["CompletionReviewDecisionKind"]["enum"] == ["accept", "return", "restart"]
    assert "ReviewedFile" in schema["$defs"]
    assert "BehaviorEvidence" in schema["$defs"]
    assert "EvidenceItem" in schema["$defs"]
    assert "CompletionDecisionArtifact" in schema["$defs"]
    assert "decision_artifact" in schema["properties"]
    assert "basis_event_seq" not in schema["properties"]
    assert "last_relevant_edit_seq" not in schema["properties"]
    assert "last_validation_seq" not in schema["properties"]
    assert "validation_id" in schema["$defs"]["EvidenceItem"]["properties"]


STRICT_SCHEMAS = [
    openai_strict_json_schema_for_supervisor_decision,
    openai_strict_json_schema_for_completion_review_decision,
    openai_strict_json_schema_for_adv_report_controller_decision,
    openai_strict_json_schema_for_cheap_runtime_decision,
]


@pytest.mark.parametrize("strict_schema", STRICT_SCHEMAS)
def test_strict_schemas_for_codex_and_pi_require_every_property(strict_schema) -> None:
    objects = [node for node in _walk_schema(strict_schema()) if isinstance(node.get("properties"), dict)]
    assert objects
    for node in objects:
        assert node["required"] == list(node["properties"])
        assert node["additionalProperties"] is False


@pytest.mark.parametrize("strict_schema", STRICT_SCHEMAS)
def test_relaxed_schema_only_drops_nullable_properties_from_required(strict_schema) -> None:
    strict = strict_schema()
    relaxed = nullable_properties_optional(strict)
    Draft202012Validator.check_schema(relaxed)
    assert strict == strict_schema(), "the strict schema is not changed"
    for before, after in zip(_walk_schema(strict), _walk_schema(relaxed)):
        assert set(before) == set(after)
        if isinstance(before.get("properties"), dict):
            assert after["properties"] == before["properties"]
            assert after["additionalProperties"] is False
            nullable = {name for name, value in before["properties"].items()
                        if {"type": "null"} in value.get("anyOf", [])}
            assert after["required"] == [name for name in before["required"] if name not in nullable]


def test_completion_review_relaxed_schema_keeps_non_nullable_fields_required() -> None:
    relaxed = nullable_properties_optional(openai_strict_json_schema_for_completion_review_decision())
    assert relaxed["required"] == [
        "decision", "reason", "files_reviewed", "behavior_evidence_matrix", "uncovered_behaviors",
        "validation_gaps", "claim_evidence_mismatches", "packet_or_access_limitations", "changed_test_risks",
        "behavior_surface", "clear_handoff", "wake_sequence", "generation",
    ]
    assert relaxed["$defs"]["CompletionDecisionArtifact"]["required"] == [
        "current_state", "resolved_concerns", "stale_concerns", "uncovered_edge_candidates"]


def test_every_form_of_null_makes_a_property_optional() -> None:
    schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "null": {"type": "null"}, "listed": {"type": ["string", "null"]},
            "any": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "one": {"oneOf": [{"type": "integer"}, {"type": "null"}]},
            "enum": {"enum": ["a", None]}, "const": {"const": None},
            "ref": {"$ref": "#/$defs/Maybe"}, "chain": {"$ref": "#/$defs/Alias"},
            "text": {"type": "string"}, "choice": {"enum": ["a", "b"]},
            "either": {"anyOf": [{"type": "string"}, {"type": "integer"}]}, "def": {"$ref": "#/$defs/Item"},
            "default": {"type": "object", "properties": {"x": {"type": ["integer", "null"]}}, "required": ["x"]},
            "data": {"const": {"properties": {"x": {"type": "null"}}, "required": ["x"]}},
        },
        "required": ["null", "listed", "any", "one", "enum", "const", "ref", "chain",
                     "text", "choice", "either", "def", "default", "data"],
        "$defs": {
            "Maybe": {"anyOf": [{"$ref": "#/$defs/Item"}, {"type": "null"}]},
            "Alias": {"$ref": "#/$defs/Maybe"},
            "Item": {"type": "object", "properties": {"a": {"type": "string"}, "b": {"type": "null"}},
                     "required": ["a", "b"], "additionalProperties": False},
        },
    }
    relaxed = nullable_properties_optional(schema)
    Draft202012Validator.check_schema(relaxed)
    assert relaxed["required"] == ["text", "choice", "either", "def", "default", "data"]
    assert relaxed["$defs"]["Item"]["required"] == ["a"]
    assert relaxed["properties"]["default"]["required"] == []
    # Data is not a schema: a const value keeps its own keys.
    assert relaxed["properties"]["data"] == schema["properties"]["data"]
    assert schema["required"][0] == "null", "the input is not changed"


def test_fill_omitted_nullable_restores_nulls_and_nothing_else() -> None:
    strict = openai_strict_json_schema_for_completion_review_decision()
    answer = json.loads(CompletionReviewDecision.model_validate(
        {"decision": "accept", "reason": "done", "message_to_coder": None, "persistent_decision": None,
         "progress_update": None, "clear_handoff": False, "display_message": None, "handoff": None,
         "wake_sequence": 1, "generation": 0,
         "decision_artifact": {"current_state": "done", "resolved_concerns": [], "stale_concerns": [],
                               "uncovered_edge_candidates": []},
         "files_reviewed": [{"path": "app.py", "reason": "changed", "kind": "source", "inspected": True}]},
    ).model_dump_json())
    for name in ("message_to_coder", "handoff", "display_message"):
        del answer[name]
    del answer["decision_artifact"]["actionable_gap_or_none"]
    del answer["files_reviewed"][0]["limitation"]
    del answer["clear_handoff"]  # not nullable: stays missing
    filled = fill_omitted_nullable(answer, strict)
    assert "message_to_coder" not in answer, "the input is not changed"
    assert filled["message_to_coder"] is filled["handoff"] is filled["display_message"] is None
    assert filled["decision_artifact"]["actionable_gap_or_none"] is None
    assert filled["files_reviewed"][0]["limitation"] is None
    assert "clear_handoff" not in filled
    assert filled["decision_artifact"]["current_state"] == "done"
    errors = list(Draft202012Validator(strict).iter_errors(filled))
    assert [error.message for error in errors] == ["'clear_handoff' is a required property"]
    assert fill_omitted_nullable("not an object", strict) == "not an object"


def test_completion_review_decision_accepts_expected_shapes() -> None:
    accept = CompletionReviewDecision.model_validate(
        {
            "decision": "accept",
            "reason": "validated",
            "decision_artifact": {
                "current_state": "validated current workspace",
                "resolved_concerns": ["basic flow covered"],
                "stale_concerns": [],
                "uncovered_edge_candidates": [],
                "actionable_gap_or_none": None,
            },
            "files_reviewed": [
                {"path": "src/app.py", "reason": "changed source", "kind": "source", "inspected": True, "limitation": None}
            ],
            "behavior_evidence_matrix": [
                {
                    "behavior": "returns configured value",
                    "task_basis": "TASK.md",
                    "files_considered": ["src/app.py", "tests/test_app.py"],
                    "evidence": [
                        {
                            "validation_id": "validation-9",
                            "command": "pytest tests/test_app.py",
                            "sequence": 9,
                            "validation_type": "behavioral",
                            "outcome": "pass",
                            "freshness": "fresh",
                            "why_it_covers_behavior": "executes the changed code path",
                        }
                    ],
                    "status": "covered",
                    "gap": None,
                }
            ],
            "uncovered_behaviors": [],
            "validation_gaps": [],
            "claim_evidence_mismatches": [],
            "packet_or_access_limitations": [],
            "changed_test_risks": [],
            "message_to_coder": None,
            "persistent_decision": None,
            "progress_update": "Accepted by completion review.",
            "clear_handoff": False,
            "display_message": None,
            "handoff": None,
            "wake_sequence": 10,
            "generation": 0,
        }
    )

    assert accept.decision == "accept"
    assert accept.decision_artifact == CompletionDecisionArtifact(
        current_state="validated current workspace",
        resolved_concerns=["basic flow covered"],
        stale_concerns=[],
        uncovered_edge_candidates=[],
        actionable_gap_or_none=None,
    )


def test_completion_review_decision_accepts_minimal_return_without_full_review_artifact() -> None:
    decision = CompletionReviewDecision.model_validate(
        {
            "decision": "return",
            "reason": "one real gap blocks acceptance",
            "decision_artifact": {
                "current_state": "implementation needs one targeted regression",
                "resolved_concerns": [],
                "stale_concerns": [],
                "uncovered_edge_candidates": ["stack-passed call arguments"],
                "actionable_gap_or_none": "validate more than six call arguments",
            },
            "uncovered_behaviors": ["stack-passed call arguments"],
            "validation_gaps": ["no regression covers more than six call arguments"],
            "claim_evidence_mismatches": [],
            "packet_or_access_limitations": [],
            "changed_test_risks": [],
            "message_to_coder": "Add and pass a regression for calls with more than six integer arguments.",
            "persistent_decision": None,
            "progress_update": None,
            "clear_handoff": False,
            "display_message": None,
            "handoff": None,
            "wake_sequence": 12,
            "generation": 0,
        }
    )

    assert decision.decision == "return"
    assert decision.files_reviewed == []
    assert decision.behavior_evidence_matrix == []
    assert decision.decision_artifact is not None
    assert decision.decision_artifact.actionable_gap_or_none == "validate more than six call arguments"


def test_supervisor_decision_accepts_expected_shape() -> None:
    decision = SupervisorDecision.model_validate(
        {
            "decision": "approve",
            "approval_decision": "accept",
            "execpolicy_amendment": None,
            "reason": "ok",
            "message_to_coder": None,
            "persistent_decision": None,
            "progress_update": None,
            "clear_handoff": True,
            "display_message": None,
        }
    )

    assert decision.decision == "approve"
    assert decision.clear_handoff is True


def test_supervisor_decision_accepts_structured_restart_handoff() -> None:
    handoff = {
        "objective": "Fix parser tests",
        "restart_reason": "same loop after steering",
        "bad_pattern": "rerunning tests without reading assertion",
        "known_evidence": "failure is in test_parser",
        "next_step": "read the assertion",
        "recovery_signal": "coder opens the failing test first",
    }

    restart = SupervisorDecision.model_validate(
        {
            "decision": "restart",
            "approval_decision": None,
            "execpolicy_amendment": None,
            "reason": "loop",
            "message_to_coder": None,
            "persistent_decision": None,
            "progress_update": None,
            "clear_handoff": False,
            "display_message": None,
            "handoff": handoff,
            "wake_sequence": 7,
            "generation": 1,
        }
    )
    noop = SupervisorDecision.model_validate(
        {
            "decision": "noop",
            "approval_decision": None,
            "execpolicy_amendment": None,
            "reason": "ok",
            "message_to_coder": None,
            "persistent_decision": None,
            "progress_update": None,
            "clear_handoff": False,
            "display_message": None,
            "handoff": None,
            "wake_sequence": 8,
            "generation": 1,
        }
    )

    assert restart.handoff == RestartHandoff.model_validate(handoff)
    assert noop.handoff is None


def test_supervisor_wake_packet_accepts_decision_critical_fields(tmp_path: Path) -> None:
    packet = SupervisorWakePacket(
        wake_sequence=1,
        latest_event_sequence=1,
        generation=0,
        restart_count=0,
        task_path=str(tmp_path / "TASK.md"),
        task_contents="# Task",
        triggering_action=TriggeringAction(
            item_id="i",
            kind="commandExecution",
            command="pytest",
            exit_code=0,
            status="completed",
            summary="command completed: pytest exit=0",
        ),
        human_message=HumanMessage(text="discussion only", sequence=3),
        changed_files=[{"path": "a.py", "status": "M", "additions": 1, "deletions": 0}],
        validations=[{"command": "pytest", "exit_code": 0, "passed": True, "summary": "pytest passed", "sequence": 2}],
    )

    assert packet.triggering_action is not None
    assert packet.human_message is not None
    assert packet.changed_files[0].path == "a.py"
    assert packet.validations[0].passed is True


def test_stateless_prompt_assembles_blocks_from_packet() -> None:
    base = SupervisorWakePacket(
        wake_sequence=1,
        latest_event_sequence=1,
        generation=0,
        restart_count=0,
        task_path="TASK.md",
        task_contents="# Task",
    )
    payload = json.loads(build_stateless_supervisor_prompt(base))
    assert payload["prompt_sections"] == ["role", "output_contract", "decisions", "inputs", "state_writes", "invariants"]
    assert "completion_review" not in payload["prompt_sections"]
    assert "completion_output_contract" not in payload["prompt_sections"]

    approval_with_handoff = base.model_copy(
        update={
            "triggering_server_request_id": 10,
            "handoff": RestartHandoff(
                objective="task",
                restart_reason="loop",
                bad_pattern="repeat",
                known_evidence="evidence",
                next_step="step",
                recovery_signal="signal",
            ),
        }
    )
    payload = json.loads(build_stateless_supervisor_prompt(approval_with_handoff))
    assert "approval" in payload["prompt_sections"]
    assert "handoff" in payload["prompt_sections"]
    assert "action_review" not in payload["prompt_sections"]

    adversary_approval = base.model_copy(
        update={
            "triggering_server_request_id": 11,
            "approval_context": ApprovalWakeContext(
                request_type="command",
                server_request_id=11,
                method="item/commandExecution/requestApproval",
                command="curl https://example.com",
                origin="adversary_snapshot",
            ),
        }
    )
    payload = json.loads(build_stateless_supervisor_prompt(adversary_approval))
    assert "adversary_approval" in payload["prompt_sections"]
    assert "approval" not in payload["prompt_sections"]
    adversary_section = payload["instructions"][payload["prompt_sections"].index("adversary_approval")]
    assert "valid in one situation and invalid in another" in adversary_section

    action = base.model_copy(update={"triggering_item_id": "item-1"})
    assert "action_review" in json.loads(build_stateless_supervisor_prompt(action))["prompt_sections"]

    human = base.model_copy(update={"human_message": HumanMessage(text="stop", sequence=2)})
    assert "human_message" in json.loads(build_stateless_supervisor_prompt(human))["prompt_sections"]

    completion_payload = json.loads(build_completion_review_prompt(approval_with_handoff))
    assert completion_payload["prompt_sections"] == [
        "completion_role",
        "completion_output_contract",
        "completion_inputs",
        "completion_state_writes",
        "completion_review",
        "completion_invariants",
    ]
    assert "role" not in completion_payload["prompt_sections"]
    assert "inputs" not in completion_payload["prompt_sections"]
    assert "state_writes" not in completion_payload["prompt_sections"]
    assert "invariants" not in completion_payload["prompt_sections"]
    assert "handoff" not in completion_payload["prompt_sections"]
    assert "approval" not in completion_payload["prompt_sections"]
    assert "action_review" not in completion_payload["prompt_sections"]


def test_runtime_prompt_exposes_bounded_subagent_evidence_and_targets_root() -> None:
    summary = SubagentSummary(
        thread_id="child-1",
        parent_thread_id="coder-root",
        status="active",
        active_turn_id="child-turn",
        model="gpt-5.6-luna",
        reasoning_effort="high",
        prompt="Inspect the parser failure.",
        recent_actions=[
            SubagentActivity(
                sequence=7,
                kind="commandExecution",
                summary="pytest parser tests exit=1",
                item_id="child-command",
            )
        ],
        validation_ids=["validation-7"],
        last_event_sequence=7,
    )
    packet = SupervisorWakePacket(
        wake_sequence=8,
        latest_event_sequence=7,
        generation=0,
        restart_count=0,
        task_path="TASK.md",
        task_contents="# Task",
        current_summary="Coder turn completed",
        coder_thread_id="coder-root",
        subagents=[summary],
    )

    payload = json.loads(build_stateless_supervisor_prompt(packet))
    instructions = "\n".join(payload["instructions"])

    assert payload["subagents"][0]["thread_id"] == "child-1"
    assert payload["subagents"][0]["recent_actions"][0]["sequence"] == 7
    assert "address only the root coder" in instructions
    assert "Identify the child by thread_id" in instructions
    assert "Never attempt to steer a child directly" in instructions

    with pytest.raises(ValueError):
        SupervisorWakePacket.model_validate(
            {**packet.model_dump(mode="json"), "subagents": [summary.model_dump(mode="json")] * 13}
        )

    cheap_payload = json.loads(
        build_cheap_runtime_prompt({"subagents": [summary.model_dump(mode="json")]})
    )
    cheap_instructions = "\n".join(cheap_payload["instructions"])
    assert "child activity is evidence about the root coder's work" in cheap_instructions
    assert "A child merely being active" in cheap_instructions


def test_prompts_are_loaded_from_single_toml_file(monkeypatch, tmp_path: Path) -> None:
    prompt_file = tmp_path / "prompts.toml"
    prompt_file.write_text(
        """
[coder_initial]
template = '''initial {task_path}'''

[coder_restart]
template = '''restart {task_path}'''

[coder_revision]
template = '''revision {task_path}: {reviewer_feedback}'''

[stateless_supervisor]
body_sections = ["role"]
completion_body_sections = ["completion_role"]

[stateless_supervisor.sections.role]
text = '''stateless instruction'''

[stateless_supervisor.sections.completion_role]
text = '''completion instruction'''
""".strip()
        + "\n",
        encoding="utf-8",
    )
    task = tmp_path / "TASK.md"
    task.write_text("# Task\n", encoding="utf-8")
    plan = tmp_path / "PLAN.md"
    plan.write_text("SECRET PLAN CONTENTS\n", encoding="utf-8")

    monkeypatch.setenv(PROMPTS_ENV_VAR, str(prompt_file))
    try:
        assert build_coder_prompt(task) == f"initial {task.resolve()}"
        assert build_restart_prompt(task) == f"restart {task.resolve()}"
        assert build_revision_prompt(task, "fix the edge case") == (
            f"revision {task.resolve()}: fix the edge case"
        )

        initial_with_plan = build_coder_prompt(task, plan_path=plan)
        restart_with_plan = build_restart_prompt(task, plan_path=plan)
        for prompt, custom_text in (
            (initial_with_plan, f"initial {task.resolve()}"),
            (restart_with_plan, f"restart {task.resolve()}"),
        ):
            assert prompt.endswith(custom_text)
            assert str(plan.resolve()) in prompt
            assert "working hypothesis" in prompt
            assert "not a binding specification" in prompt
            assert "verify its assumptions" in prompt
            assert "new facts or nuances" in prompt
            assert "Do not copy or summarize the plan" in prompt
            assert "SECRET PLAN CONTENTS" not in prompt

        revision = build_revision_prompt(task, "fix the edge case")
        assert str(plan.resolve()) not in revision
        assert "working hypothesis" not in revision

        packet = SupervisorWakePacket(
            wake_sequence=1,
            latest_event_sequence=1,
            generation=0,
            restart_count=0,
            task_path=str(task),
            task_contents="# Task",
            last_actions=["command completed: pytest exit=1", "file change completed: 1 changes"],
        )
        supervisor_payload = json.loads(build_stateless_supervisor_prompt(packet))
        assert supervisor_payload["instructions"] == ["stateless instruction"]
        assert supervisor_payload["last_actions"] == ["command completed: pytest exit=1", "file change completed: 1 changes"]
        assert "last_action" not in supervisor_payload
        completion_payload = json.loads(build_completion_review_prompt(packet))
        assert completion_payload["instructions"] == ["completion instruction"]
    finally:
        monkeypatch.delenv(PROMPTS_ENV_VAR, raising=False)


def test_default_coder_prompts_include_task_path_and_only_path_based_plan_guidance(tmp_path: Path) -> None:
    task = tmp_path / "TASK.md"
    task.write_text("PRIVATE TASK CONTENTS MUST BE READ FROM THE FILE\n", encoding="utf-8")
    plan = tmp_path / "PLAN.md"
    plan.write_text("Do not leak this implementation sequence.\n", encoding="utf-8")

    initial_without_plan = build_coder_prompt(task)
    restart_without_plan = build_restart_prompt(task)
    initial_with_plan = build_coder_prompt(task, plan_path=plan)
    restart_with_plan = build_restart_prompt(task, plan_path=plan)
    revision = build_revision_prompt(task, "Check the edge case.")

    assert initial_without_plan == (
        f"Read the task at `{task.resolve()}` and complete it. Work autonomously.\n\n"
        "When complete, output BELLO_READY_FOR_REVIEW on its own line."
    )
    assert restart_without_plan == (
        f"Continue the task at `{task.resolve()}`. First read `.supervisor/HANDOFF.md`, "
        "`.supervisor/DECISIONS.md`, and `.supervisor/PROGRESS.md`,\n"
        "then work from the current workspace. Work autonomously.\n\n"
        "When complete, output BELLO_READY_FOR_REVIEW on its own line."
    )
    for prompt in (initial_without_plan, restart_without_plan, initial_with_plan, restart_with_plan, revision):
        assert str(task.resolve()) in prompt
        assert "PRIVATE TASK CONTENTS MUST BE READ FROM THE FILE" not in prompt
        assert "Do not leak this implementation sequence." not in prompt
    assert "Check the edge case." in revision
    assert str(plan.resolve()) not in revision
    for prompt in (initial_with_plan, restart_with_plan):
        assert str(plan.resolve()) in prompt
        assert "working hypothesis" in prompt
        assert "not a binding specification" in prompt
        assert "verify its assumptions" in prompt
        assert "new facts or nuances" in prompt
        assert "Do not copy or summarize the plan" in prompt
        assert "Do not leak this implementation sequence." not in prompt
        assert prompt.endswith(
            "When complete, output BELLO_READY_FOR_REVIEW on its own line."
        )


def test_coder_prompt_keeps_disposable_plan_mount_path(tmp_path: Path) -> None:
    task = tmp_path / "TASK.md"
    task.write_text("# Task\n", encoding="utf-8")
    source = tmp_path / "private-source.md"
    source.write_text("private plan\n", encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    mounted_plan = workspace / "PLAN.md"
    try:
        mounted_plan.symlink_to(source)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")

    prompt = build_coder_prompt(task, plan_path=mounted_plan)

    assert str(mounted_plan.absolute()) in prompt
    assert str(source.resolve()) not in prompt
    assert "private plan" not in prompt


def test_missing_stateless_prompt_block_fails_fast(monkeypatch, tmp_path: Path) -> None:
    prompt_file = tmp_path / "prompts.toml"
    prompt_file.write_text(
        """
[coder_initial]
template = '''initial {task_path}'''

[coder_restart]
template = '''restart {task_path}'''

[stateless_supervisor]
body_sections = ["role", "missing_runtime"]
completion_body_sections = ["completion_role"]

[stateless_supervisor.sections.role]
text = '''runtime'''

[stateless_supervisor.sections.completion_role]
text = '''completion'''
""".strip()
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(PROMPTS_ENV_VAR, str(prompt_file))
    packet = SupervisorWakePacket(
        wake_sequence=1,
        latest_event_sequence=1,
        generation=0,
        restart_count=0,
        task_path="TASK.md",
        task_contents="# Task",
    )

    with pytest.raises(RuntimeError, match="missing_runtime"):
        build_stateless_supervisor_prompt(packet)

    prompt_file.write_text(
        prompt_file.read_text(encoding="utf-8").replace(
            'completion_body_sections = ["completion_role"]',
            'completion_body_sections = ["missing_completion"]',
        ),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="missing_completion"):
        build_completion_review_prompt(packet)
