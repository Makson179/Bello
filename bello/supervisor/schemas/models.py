from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from copy import deepcopy
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from supervisor.markdown_fences import advance_markdown_fence
from supervisor.review_limits import (
    EXPLICIT_REVIEW_LIMIT_FORMAT,
    REVIEW_LIMIT_FIELDS,
    ReviewLimit,
    normalize_review_limit,
)


class PolicyDecisionKind(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    ROUTE_LLM = "route_llm"


class BelloStatus(str, Enum):
    STARTING = "starting"
    RUNNING = "running"
    PAUSED = "paused"
    RESTARTING = "restarting"
    COMPLETE = "complete"
    ESCALATED = "escalated"
    STUCK = "stuck"
    PROVIDER_FAILURE = "provider_failure"
    EXITED = "exited"


class AppEventSource(str, Enum):
    SYSTEM = "system"
    APP_SERVER = "app_server"
    CODER = "coder"
    SUPERVISOR = "supervisor"
    APPROVAL = "approval"
    USER = "user"
    TOOL = "tool"


class ApprovalRequestType(str, Enum):
    COMMAND = "command"
    FILE_CHANGE = "file_change"
    PERMISSIONS = "permissions"
    TOOL_USER_INPUT = "tool_user_input"
    DYNAMIC_TOOL_CALL = "dynamic_tool_call"
    MCP_ELICITATION = "mcp_elicitation"
    UNKNOWN = "unknown"


class SupervisorDecisionKind(str, Enum):
    NOOP = "noop"
    APPROVE = "approve"
    DENY = "deny"
    INTERVENE = "intervene"
    RESTART = "restart"
    PAUSE = "pause"


class CompletionReviewDecisionKind(str, Enum):
    ACCEPT = "accept"
    RETURN = "return"
    RESTART = "restart"


class ApprovalDecisionKind(str, Enum):
    ACCEPT = "accept"
    ACCEPT_FOR_SESSION = "acceptForSession"
    DECLINE = "decline"
    CANCEL = "cancel"


class CheapRuntimeDecision(BaseModel):
    """Cheap-model triage of a runtime supervisor wake: route to full supervisor or skip."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["noop", "escalate"]
    reason_code: Literal[
        "routine_progress",
        "benign_diff",
        "expected_test_iteration",
        "needs_supervisor_judgment",
        "failed_validation",
        "drift_or_risk",
        "uncertain",
    ]

    _NOOP_CODES = {"routine_progress", "benign_diff", "expected_test_iteration"}

    @model_validator(mode="after")
    def validate_reason_code(self) -> "CheapRuntimeDecision":
        if self.decision == "noop" and self.reason_code not in self._NOOP_CODES:
            raise ValueError("noop requires a benign reason_code")
        if self.decision == "escalate" and self.reason_code in self._NOOP_CODES:
            raise ValueError("escalate requires an escalation reason_code")
        return self


class PolicyDecision(BaseModel):
    kind: PolicyDecisionKind
    reason: str
    payload: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def allow(cls, reason: str, **payload: Any) -> "PolicyDecision":
        return cls(kind=PolicyDecisionKind.ALLOW, reason=reason, payload=payload)

    @classmethod
    def deny(cls, reason: str, **payload: Any) -> "PolicyDecision":
        return cls(kind=PolicyDecisionKind.DENY, reason=reason, payload=payload)

    @classmethod
    def route_llm(cls, reason: str, **payload: Any) -> "PolicyDecision":
        return cls(kind=PolicyDecisionKind.ROUTE_LLM, reason=reason, payload=payload)


class SubagentDefaultSettings(BaseModel):
    model: str = "gpt-6-luna"
    intelligence: str = "high"


class MultiAgentSettings(BaseModel):
    enabled: bool = False
    max_concurrent: int = Field(default=4, ge=1)
    default: SubagentDefaultSettings = Field(default_factory=SubagentDefaultSettings)
    allowed: dict[str, list[str]] = Field(
        default_factory=lambda: {
            "gpt-6-luna": ["medium", "high", "xhigh"],
            "gpt-6.1-terra": ["medium", "high"],
        }
    )


class BelloConfig(BaseModel):
    project_root: str
    task: str | None = None
    task_path: str
    task_hash: str | None = None
    codex_version: str | None = None
    appserver_schema_hash: str | None = None
    runtime_name: str | None = None
    runtime_protocol_version: int | None = None
    coder_thread_id: str | None = None
    active_coder_turn_id: str | None = None
    generation: int = 0
    restart_count: int = 0
    max_restarts: int = 5
    last_event_sequence: int = 0
    last_applied_supervisor_sequence: int = 0
    pending_server_request_ids: list[int | str] = Field(default_factory=list)
    status: BelloStatus = BelloStatus.STARTING
    coder_mod: str | None = None
    revision_coder_enabled: bool = False
    revision_coder_mod: str | None = None
    revision_coder_intelligence: str | None = None
    revision_coder_active: bool = False
    super_mod: str | None = None
    runtime_mod: str | None = None
    completion_mod: str | None = None
    adversary_mod: str | None = None
    super_intelligence: str | None = None
    speed: str | None = None
    protected_path: list[str] | None = None
    model: str | None = None
    coder_model: str | None = None
    supervisor_model: str | None = None
    runtime_model: str | None = None
    completion_model: str | None = None
    adversary_model: str | None = None
    coder_intelligence: str | None = None
    supervisor_intelligence: str | None = None
    runtime_intelligence: str | None = None
    completion_intelligence: str | None = None
    adversary_intelligence: str | None = None
    fast: bool = False
    start_over: bool = False
    clean: bool = False
    protected_paths: list[str] = Field(default_factory=list)
    # Legacy run-state fallback. New projects persist the explicit ProjectConfig defaults.
    adversary: bool = True
    max_no_marker_idle_nudges: int = 2
    review_limit_format: Literal["explicit"] = EXPLICIT_REVIEW_LIMIT_FORMAT
    max_completion_returns_before_adversary: ReviewLimit = 1
    max_completion_returns_after_adversary: ReviewLimit = 0
    max_adversary_runs: int = 1
    completion_review_enabled: bool = True
    runtime_enabled: bool = True
    # Opt-in Goal mode (see ProjectConfig.goal). Completion review is mandatory while
    # it is on; goal_runtime (default on) decides runtime supervision. Nothing else is implied.
    goal: bool = Field(default=False, strict=True)
    goal_adversary_after_returns: int = Field(default=0, strict=True, ge=0)
    goal_runtime: bool = Field(default=True, strict=True)
    # Smart Execution defaults on; a saved explicit false is preserved.
    async_tools: bool = True
    no_need_for_context: dict[str, Any] = Field(
        default_factory=lambda: {"enabled": False, "threshold_tokens": 244800, "retain_tokens": 24800}
    )

    @field_validator("no_need_for_context", mode="before")
    @classmethod
    def validate_no_need_for_context(cls, value: Any) -> dict[str, Any]:
        from supervisor.project_config import NoNeedForContextConfig, ProjectConfigError
        if not isinstance(value, dict) or set(value) - {"enabled", "threshold_tokens", "retain_percent", "retain_tokens"}:
            raise ValueError("no_need_for_context must contain only enabled, threshold_tokens and one retention setting")
        if "retain_tokens" in value and ("retain_percent" in value or value["retain_tokens"] is None):
            raise ValueError("no_need_for_context must select only one valid retention setting")
        if "retain_percent" in value and value["retain_percent"] is None:
            raise ValueError("no_need_for_context.retain_percent must be a finite number greater than 0 and at most 50")
        try:
            return NoNeedForContextConfig(**value).to_json_data()
        except ProjectConfigError as exc:
            raise ValueError(str(exc)) from exc

    windows_native_root_read: bool = Field(default=False, strict=True)
    cheap_runtime: bool = True
    log_distiller: dict[str, Any] = Field(default_factory=lambda: {"enabled": False, "model_path": None})
    # The run map's describer (see ProjectConfig.describer); it never changes the run itself.
    describer: dict[str, Any] = Field(default_factory=lambda: {"enabled": True, "model": None, "effort": "low"})

    @field_validator("describer", mode="before")
    @classmethod
    def validate_describer(cls, value: Any) -> dict[str, Any]:
        # Never raises: reading the run's own state must not fail on the map's describer.
        # What cannot be used is read the way the project config reads it.
        from supervisor.project_config import describer_from_data
        return describer_from_data(value).to_json_data()

    # The saved run map setting (see ProjectConfig.run_map); never part of the run itself.
    run_map: str = "off"
    # Tells a chosen "open" from the one 0.9.0 wrote unasked (see normalize_review_limit_payload).
    run_map_default: str = "off"

    @field_validator("run_map", mode="before")
    @classmethod
    def validate_run_map(cls, value: Any) -> str:
        # Never raises: what cannot be used means the default, as when the map reads it.
        from supervisor.project_config import RUN_MAP_CHOICES
        text = value.strip().lower() if isinstance(value, str) else ""
        return text if text in RUN_MAP_CHOICES else "off"

    # Runtime-state mirror of the strictly validated ProjectConfig structure. Keep this
    # as JSON data because StateStore patches it with model_copy(update=...), which does
    # not revalidate nested model instances.
    multi_agent: dict[str, Any] = Field(
        default_factory=lambda: MultiAgentSettings().model_dump(mode="json")
    )
    completion_multi_agent: dict[str, Any] = Field(
        default_factory=lambda: MultiAgentSettings().model_dump(mode="json")
    )
    adversary_multi_agent: dict[str, Any] = Field(
        default_factory=lambda: MultiAgentSettings().model_dump(mode="json")
    )
    # Role -> explicit API provider/model used only if the role's ACP subscription route fails (see ProjectConfig).
    api_fallback: dict[str, str] = Field(default_factory=dict)
    adversary_run_count: int = 0
    completion_return_count: int = 0
    completion_returns_since_adversary: int = 0
    last_relevant_edit_sequence: int | None = None
    last_validation_sequence: int | None = None
    last_trusted_behavioral_validation_sequence: int | None = None
    last_trusted_passing_behavioral_validation_sequence: int | None = None

    @model_validator(mode="before")
    @classmethod
    def validate_review_limits(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        normalized = dict(value)
        for field in REVIEW_LIMIT_FIELDS:
            if field not in normalized:
                continue
            try:
                normalized[field] = normalize_review_limit(normalized[field])
            except ValueError as exc:
                raise ValueError(f"{field} {exc}") from exc
        return normalized


class AppEvent(BaseModel):
    sequence: int
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    generation: int = 0
    source: AppEventSource | str
    event_type: str
    thread_id: str | None = None
    turn_id: str | None = None
    item_id: str | None = None
    decision: str | dict[str, Any] | None = None
    reason: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class NetworkApprovalContext(BaseModel):
    host: str
    protocol: str
    port: int | None = None


class ApprovalContext(BaseModel):
    server_request_id: int | str
    server_request_method: str
    request_type: ApprovalRequestType = ApprovalRequestType.UNKNOWN
    thread_id: str | None = None
    turn_id: str | None = None
    item_id: str | None = None
    approval_id: str | None = None
    command: str | None = None
    cwd: str | None = None
    paths: list[str] = Field(default_factory=list)
    file_changes: list[dict[str, Any]] = Field(default_factory=list)
    diff: str | None = None
    grant_root: str | None = None
    network_approval_context: NetworkApprovalContext | None = None
    proposed_execpolicy_amendment: list[str] | None = None
    proposed_network_policy_amendments: list[Any] | None = None
    available_decisions: list[Any] | None = None
    raw_params: dict[str, Any] = Field(default_factory=dict)

    @property
    def available_decision_keys(self) -> set[str] | None:
        if self.available_decisions is None:
            return None
        keys: set[str] = set()
        for decision in self.available_decisions:
            if isinstance(decision, str):
                keys.add(decision)
            elif isinstance(decision, dict):
                keys.update(decision.keys())
        return keys


class ApprovalResolution(BaseModel):
    decision: str | dict[str, Any]
    reason: str
    persistent_decision: str | None = None
    from_supervisor: bool = False


class RestartHandoff(BaseModel):
    model_config = ConfigDict(extra="forbid")

    objective: str
    restart_reason: str
    bad_pattern: str
    known_evidence: str
    next_step: str
    recovery_signal: str


class SupervisorDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: SupervisorDecisionKind
    approval_decision: ApprovalDecisionKind | None = None
    execpolicy_amendment: list[str] | None = None
    reason: str = ""
    message_to_coder: str | None = None
    advisory_to_coder: str | None = Field(default=None, max_length=1600)
    advisory_key: str | None = Field(default=None, max_length=300)
    persistent_decision: str | None = None
    progress_update: str | None = None
    clear_handoff: bool = False
    display_message: str | None = None
    handoff: RestartHandoff | None = None
    wake_sequence: int | None = None
    generation: int | None = None

    @model_validator(mode="after")
    def advisory_is_nonbinding(self):
        if self.advisory_to_coder and (self.decision != SupervisorDecisionKind.NOOP
                or self.message_to_coder or self.persistent_decision or self.progress_update
                or self.clear_handoff or self.handoff):
            raise ValueError("runtime advisory must be a noop without correction or persistent metadata")
        return self


class ReviewedFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    reason: str
    kind: Literal["source", "test", "config", "docs", "other"]
    inspected: bool
    limitation: str | None = None


class EvidenceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    validation_id: str | None = None
    inspection_id: str | None = None
    command: str
    sequence: int | None = None
    validation_type: Literal["static", "behavioral", "behavior_demo", "inspection", "unknown"]
    outcome: Literal["pass", "fail", "unknown"]
    freshness: Literal["fresh", "stale", "unknown"]
    why_it_covers_behavior: str


class BehaviorEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    behavior: str
    task_basis: str
    files_considered: list[str] = Field(default_factory=list)
    evidence: list[EvidenceItem] = Field(default_factory=list)
    status: Literal["covered", "partial", "uncovered"]
    gap: str | None = None


class CompletionDecisionArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_state: str
    resolved_concerns: list[str] = Field(default_factory=list)
    stale_concerns: list[str] = Field(default_factory=list)
    uncovered_edge_candidates: list[str] = Field(default_factory=list)
    actionable_gap_or_none: str | None = None


class BehaviorSurfaceItem(BaseModel):
    """One accumulated behavior-surface entry carried across completion reviews of a run."""

    model_config = ConfigDict(extra="forbid")

    category: str
    status: Literal["required", "out_of_scope"] = "required"
    note: str | None = None


class CompletionReviewDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: CompletionReviewDecisionKind
    reason: str
    decision_artifact: CompletionDecisionArtifact | None = None
    files_reviewed: list[ReviewedFile] = Field(default_factory=list)
    behavior_evidence_matrix: list[BehaviorEvidence] = Field(default_factory=list)
    uncovered_behaviors: list[str] = Field(default_factory=list)
    validation_gaps: list[str] = Field(default_factory=list)
    claim_evidence_mismatches: list[str] = Field(default_factory=list)
    packet_or_access_limitations: list[str] = Field(default_factory=list)
    changed_test_risks: list[str] = Field(default_factory=list)
    behavior_surface: list[BehaviorSurfaceItem] = Field(default_factory=list)
    message_to_coder: str | None
    persistent_decision: str | None
    progress_update: str | None
    clear_handoff: bool
    display_message: str | None
    handoff: RestartHandoff | None
    wake_sequence: int
    generation: int

    @model_validator(mode="after")
    def validate_decision_shape(self) -> "CompletionReviewDecision":
        if self.decision == CompletionReviewDecisionKind.ACCEPT:
            if self.message_to_coder is not None:
                raise ValueError("accept must not set message_to_coder")
            if self.handoff is not None:
                raise ValueError("accept must not set handoff")
        elif self.decision == CompletionReviewDecisionKind.RETURN:
            if not self.message_to_coder or not self.message_to_coder.strip():
                raise ValueError("return requires message_to_coder")
            if self.handoff is not None:
                raise ValueError("return must not set handoff")
            if not _completion_review_has_return_issue(self):
                raise ValueError("return requires an uncovered behavior, validation gap, mismatch, risk, or access limitation")
        elif self.decision == CompletionReviewDecisionKind.RESTART:
            if self.handoff is None:
                raise ValueError("restart requires handoff")
            if self.message_to_coder is not None:
                raise ValueError("restart must not set message_to_coder")
        return self


class AdvReportControllerDecision(BaseModel):
    """A normalized adversary report whose factual content is safe to route."""

    model_config = ConfigDict(extra="forbid")

    forward_to_coder: bool
    reason: str
    report_to_coder: str | None = None

    @model_validator(mode="after")
    def validate_forward_shape(self) -> "AdvReportControllerDecision":
        if self.forward_to_coder:
            if not self.report_to_coder or not self.report_to_coder.strip():
                raise ValueError("forward_to_coder=true requires report_to_coder")
            _validate_adv_report_to_coder(self.report_to_coder)
        elif self.report_to_coder is not None:
            raise ValueError("forward_to_coder=false requires report_to_coder=null")
        return self


_ADV_CODER_REPORT_SECTIONS = {
    "findings requiring correction",
    "observations requiring investigation",
}
_ADV_CODER_REPORT_FORBIDDEN_LABELS = {
    "candidate_finding",
    "attacked",
    "previous_findings_checked",
    "held",
    "not_reached",
    "overall",
    "rejected_findings",
    "adjudication_mechanics",
    "patch_suggestions",
}


def _validate_adv_report_to_coder(report: str) -> None:
    """Allow only the two routed sections outside quoted adversary evidence."""

    seen_sections: set[str] = set()
    current_section: str | None = None
    fence_state = None
    for raw_line in report.splitlines():
        line = raw_line.strip()
        before_fence = fence_state
        fence_state, is_fence_marker = advance_markdown_fence(raw_line, fence_state)
        if is_fence_marker or before_fence is not None or not line:
            continue

        is_top_level = raw_line == raw_line.lstrip()
        heading = (
            re.fullmatch(r"(#{1,6})\s+(.+?)(?:\s+#+)?", line)
            if is_top_level
            else None
        )
        if heading is not None:
            level = len(heading.group(1))
            title = heading.group(2).strip().lower()
            canonical_title = re.sub(r"[\s-]+", "_", title)
            if canonical_title in _ADV_CODER_REPORT_FORBIDDEN_LABELS:
                raise ValueError(
                    f"report_to_coder contains forbidden section {title!r}"
                )
            if level <= 2 and title not in _ADV_CODER_REPORT_SECTIONS:
                raise ValueError(
                    f"report_to_coder contains unsupported top-level section {title!r}"
                )
            if title in _ADV_CODER_REPORT_SECTIONS:
                if level != 2:
                    raise ValueError(
                        f"report_to_coder section {title!r} must use a level-2 heading"
                    )
                if title in seen_sections:
                    raise ValueError(f"report_to_coder repeats section {title!r}")
                seen_sections.add(title)
                current_section = title
            continue

        if current_section is None:
            raise ValueError("report_to_coder must begin with an allowed section")
        if not is_top_level:
            continue
        label = re.match(r"^([a-z][a-z0-9_ -]*):", line, flags=re.IGNORECASE)
        if label is not None:
            canonical_label = re.sub(r"[\s-]+", "_", label.group(1).strip().lower())
            if canonical_label in _ADV_CODER_REPORT_FORBIDDEN_LABELS:
                raise ValueError(
                    f"report_to_coder contains forbidden label {label.group(1)!r}"
                )

    if not seen_sections:
        raise ValueError(
            "report_to_coder requires a Findings requiring correction or "
            "Observations requiring investigation section"
        )


def _completion_review_has_return_issue(decision: CompletionReviewDecision) -> bool:
    if (
        decision.uncovered_behaviors
        or decision.validation_gaps
        or decision.claim_evidence_mismatches
        or decision.packet_or_access_limitations
        or decision.changed_test_risks
    ):
        return True
    return False


class ApprovalWakeContext(BaseModel):
    request_type: str
    server_request_id: int | str
    method: str
    available_decisions: list[Any] | None = None
    command: str | None = None
    file_changes: list[dict[str, Any]] = Field(default_factory=list)
    paths: list[str] = Field(default_factory=list)
    cwd: str | None = None
    grant_root: str | None = None
    network_approval_context: NetworkApprovalContext | None = None
    proposed_execpolicy_amendment: list[str] | None = None
    proposed_network_policy_amendments: list[Any] | None = None
    reason: str | None = None
    # Which agent raised the approval: the coder working in the canonical workspace, or
    # the adversarial tester escalating out of its disposable snapshot. Selects the
    # approval framing section in the supervisor prompt.
    origin: Literal["coder", "adversary_snapshot"] = "coder"


class TriggeringAction(BaseModel):
    item_id: str | None = None
    kind: str
    command: str | None = None
    cwd: str | None = None
    paths: list[str] = Field(default_factory=list)
    exit_code: int | None = None
    status: str | None = None
    # Only an explicit app-server field/status may set this. Command or output text is not
    # evidence that the execution itself timed out.
    timed_out: bool = False
    summary: str


class CoderMessage(BaseModel):
    text: str
    sequence: int


class ValidationRun(BaseModel):
    validation_id: str
    command: str
    raw_command: str | None = None
    normalized_command: str | None = None
    cwd: str | None = None
    exit_code: int | None = None
    shell_exit_code: int | None = None
    type: Literal["static", "behavioral", "behavior_demo"] = "behavioral"
    outcome: Literal["pass", "fail"] = "fail"
    passed: bool
    trusted_validation_outcome: Literal["passed", "failed", "masked_or_unknown"] = "failed"
    masking_reason: str | None = None
    summary: str
    captured_output: str = ""
    captured_output_truncated: bool = False
    sequence: int
    was_filtered: bool = False
    raw_selector: str | None = None
    executed_test_names: list[str] = Field(default_factory=list)
    executed_test_files: list[str] = Field(default_factory=list)
    passed_count: int | None = None
    failed_count: int | None = None
    target_files_or_test_files: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def fill_legacy_validation_fields(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        data = dict(value)
        if "outcome" not in data:
            if "passed" in data:
                data["outcome"] = "pass" if data["passed"] else "fail"
            elif data.get("exit_code") == 0:
                data["outcome"] = "pass"
            else:
                data["outcome"] = "fail"
        if "passed" not in data:
            data["passed"] = data.get("outcome") == "pass"
        if "type" not in data:
            data["type"] = "behavioral"
        command = data.get("command")
        if "raw_command" not in data and isinstance(command, str):
            data["raw_command"] = command
        if "normalized_command" not in data and isinstance(command, str):
            data["normalized_command"] = " ".join(command.strip().split())
        if "shell_exit_code" not in data:
            data["shell_exit_code"] = data.get("exit_code")
        if "trusted_validation_outcome" not in data:
            data["trusted_validation_outcome"] = "passed" if data.get("outcome") == "pass" and data.get("passed") else "failed"
        if "validation_id" not in data:
            sequence = data.get("sequence")
            if isinstance(sequence, int) and isinstance(command, str):
                data["validation_id"] = f"validation-{sequence}"
        return data


class InspectionRun(BaseModel):
    inspection_id: str
    command: str
    raw_command: str | None = None
    normalized_command: str | None = None
    cwd: str | None = None
    exit_code: int | None = None
    shell_exit_code: int | None = None
    outcome: Literal["pass", "fail"] = "fail"
    passed: bool
    summary: str
    captured_output: str = ""
    captured_output_truncated: bool = False
    sequence: int
    inspected_paths: list[str] = Field(default_factory=list)
    runtime_freshness: Literal["historical", "stale", "unknown"] = "unknown"

    @model_validator(mode="before")
    @classmethod
    def fill_legacy_inspection_fields(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        data = dict(value)
        if "outcome" not in data:
            if "passed" in data:
                data["outcome"] = "pass" if data["passed"] else "fail"
            elif data.get("exit_code") == 0:
                data["outcome"] = "pass"
            else:
                data["outcome"] = "fail"
        if "passed" not in data:
            data["passed"] = data.get("outcome") == "pass"
        command = data.get("command")
        if "raw_command" not in data and isinstance(command, str):
            data["raw_command"] = command
        if "normalized_command" not in data and isinstance(command, str):
            data["normalized_command"] = " ".join(command.strip().split())
        if "shell_exit_code" not in data:
            data["shell_exit_code"] = data.get("exit_code")
        if "inspection_id" not in data:
            sequence = data.get("sequence")
            if isinstance(sequence, int) and isinstance(command, str):
                data["inspection_id"] = f"inspection-{sequence}"
        return data


class HumanMessage(BaseModel):
    text: str
    sequence: int


class PriorIntervention(BaseModel):
    reason: str
    message_to_coder: str
    sequence: int
    authority: Literal["runtime_observation", "legacy_unspecified"] = "legacy_unspecified"
    status: Literal["historical_not_binding"] = "historical_not_binding"


class CompletionReturnRecord(BaseModel):
    source: Literal["completion_review", "adversary_report_controller"] = "completion_review"
    reason: str
    uncovered_behaviors: list[str] = Field(default_factory=list)
    validation_gaps: list[str] = Field(default_factory=list)
    claim_evidence_mismatches: list[str] = Field(default_factory=list)
    packet_or_access_limitations: list[str] = Field(default_factory=list)
    message_to_coder: str | None = None
    sequence: int
    generation: int


class ChangedFile(BaseModel):
    path: str
    status: str
    additions: int | None = None
    deletions: int | None = None
    sequence: int | None = None


class ChangedFileDiff(BaseModel):
    path: str
    file_kind: Literal["source", "test", "config", "docs", "unknown"]
    change_kind: Literal["modified", "added", "deleted", "renamed", "unknown"]
    diff: str
    diff_truncated: bool = False
    omitted_reason: str | None = None


class ChangedFileContext(BaseModel):
    path: str
    final_snippets_around_changed_hunks: str
    context_truncated: bool = False


class ChangedTestsSummary(BaseModel):
    path: str
    added_or_modified_test_names: list[str] = Field(default_factory=list)
    changed_assertion_snippets: list[str] = Field(default_factory=list)
    grep_or_test_selection_relevant_to_validations: list[str] = Field(default_factory=list)
    summary_truncated: bool = False


class ValidationOutput(BaseModel):
    validation_id: str
    command: str
    raw_command: str | None = None
    normalized_command: str | None = None
    cwd: str | None = None
    exit_code: int | None = None
    shell_exit_code: int | None = None
    type: Literal["static", "behavioral", "behavior_demo"]
    outcome: Literal["pass", "fail"]
    passed: bool
    trusted_validation_outcome: Literal["passed", "failed", "masked_or_unknown"] = "failed"
    masking_reason: str | None = None
    sequence: int
    stdout_or_summary: str
    stderr_or_summary: str | None = None
    captured_output: str = ""
    output_truncated: bool = False
    detected_test_names: list[str] = Field(default_factory=list)
    target_files_or_test_files: list[str] = Field(default_factory=list)
    was_filtered: bool = False
    raw_selector: str | None = None
    executed_test_names: list[str] = Field(default_factory=list)
    executed_test_files: list[str] = Field(default_factory=list)
    passed_count: int | None = None
    failed_count: int | None = None


class InspectionOutput(BaseModel):
    inspection_id: str
    command: str
    raw_command: str | None = None
    normalized_command: str | None = None
    cwd: str | None = None
    exit_code: int | None = None
    shell_exit_code: int | None = None
    outcome: Literal["pass", "fail"]
    passed: bool
    sequence: int
    stdout_or_summary: str
    captured_output: str = ""
    output_truncated: bool = False
    inspected_paths: list[str] = Field(default_factory=list)


class ValidationProvenance(BaseModel):
    validation_id: str
    command: str
    type: Literal["static", "behavioral", "behavior_demo"]
    passed: bool
    trusted_validation_outcome: Literal["passed", "failed", "masked_or_unknown"] = "failed"
    sequence: int
    fresh_after_latest_relevant_change: bool | None = None
    captured_output_present: bool = False
    output_identifies_test_files: bool = False
    executed_test_files: list[str] = Field(default_factory=list)
    coder_authored_test_files: list[str] = Field(default_factory=list)
    untouched_executed_test_files: list[str] = Field(default_factory=list)
    target_files_or_test_files: list[str] = Field(default_factory=list)
    output_kind: Literal[
        "not_applicable",
        "missing",
        "factual_observation_candidate",
        "self_verdict_only",
        "test_runner_output",
        "unknown",
    ] = "unknown"
    independence_class: Literal[
        "independent",
        "independent_candidate",
        "self_confirming",
        "not_independent",
        "stale",
        "failed",
        "masked_or_unknown",
        "unknown",
    ] = "unknown"
    risk_reasons: list[str] = Field(default_factory=list)


class EvidenceProvenanceSummary(BaseModel):
    latest_relevant_change_sequence: int | None = None
    changed_test_files: list[str] = Field(default_factory=list)
    validations: list[ValidationProvenance] = Field(default_factory=list)
    capture_inconsistencies: list[str] = Field(default_factory=list)


class DiffPacketLimits(BaseModel):
    total_diff_chars: int = 0
    total_context_chars: int = 0
    omitted_changed_files: list[str] = Field(default_factory=list)
    materially_truncated: bool = False
    truncation_reason: str | None = None


class BreadthRiskSummary(BaseModel):
    flags: list[str] = Field(default_factory=list)
    task_line_count: int = 0
    requirement_hint_count: int = 0
    task_feature_terms: list[str] = Field(default_factory=list)
    changed_source_files_count: int = 0
    changed_lines: int = 0
    suggested_min_behavior_rows: int = 0


class AdversaryReport(BaseModel):
    enabled: bool = True
    status: Literal["completed", "error"] = "completed"
    candidate_finding: bool = True
    report_text: str
    thread_id: str | None = None
    turn_id: str | None = None
    generation: int
    completion_wake_sequence: int
    latest_relevant_change_sequence: int | None = None
    validation_sequence: int | None = None
    workspace_state_id: str | None = None
    created_at: str


class SubagentActivity(BaseModel):
    """One bounded, factual child-agent event exposed to runtime oversight."""

    sequence: int
    kind: str
    summary: str = Field(max_length=800)
    item_id: str | None = None


class SubagentSummary(BaseModel):
    """Bounded state for one coder descendant in a runtime wake packet."""

    thread_id: str
    parent_thread_id: str
    depth: int = Field(default=1, ge=1)
    status: str
    active_turn_id: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None
    profile_allowed: bool | None = None
    nickname: str | None = None
    role: str | None = None
    prompt: str | None = Field(default=None, max_length=800)
    last_message: str | None = Field(default=None, max_length=800)
    recent_actions: list[SubagentActivity] = Field(default_factory=list, max_length=5)
    validation_ids: list[str] = Field(default_factory=list, max_length=8)
    last_event_sequence: int | None = None


class SupervisorWakePacket(BaseModel):
    wake_sequence: int
    latest_event_sequence: int
    generation: int
    restart_count: int
    task_path: str
    task_contents: str
    goal: bool = False
    goal_progress_review: bool = False
    # Host timing only: never prompt/model output or evidence for delivery.
    runtime_review_started_monotonic: float | None = Field(default=None, exclude=True)
    progress: str = ""
    progress_path: str | None = None
    progress_total_entries: int = 0
    progress_omitted_entries: int = 0
    decisions: str = ""
    decisions_path: str | None = None
    decisions_total_entries: int = 0
    decisions_omitted_entries: int = 0
    last_actions: list[str] = Field(default_factory=list)
    health: dict[str, Any] = Field(default_factory=dict)
    handoff: RestartHandoff | None = None
    recent_events: list[dict[str, Any]] = Field(default_factory=list)
    current_summary: str = ""
    diff_summary: str | None = None
    coder_thread_id: str | None = None
    active_coder_turn_id: str | None = None
    triggering_item_id: str | None = None
    triggering_server_request_id: int | str | None = None
    approval_context: ApprovalWakeContext | None = None
    pending_approvals: list[ApprovalWakeContext] = Field(default_factory=list)
    triggering_action: TriggeringAction | None = None
    runtime_triggering_actions: list[TriggeringAction] = Field(default_factory=list)
    subagents: list[SubagentSummary] = Field(default_factory=list, max_length=12)
    last_coder_message: CoderMessage | None = None
    validations: list[ValidationRun] = Field(default_factory=list)
    inspections: list[InspectionRun] = Field(default_factory=list)
    human_message: HumanMessage | None = None
    prior_interventions: list[PriorIntervention] = Field(default_factory=list)
    changed_files: list[ChangedFile] = Field(default_factory=list)
    patch_summary: str | None = None
    completion_attempt_count: int = 0
    completion_returns_this_generation: int = 0
    previous_completion_returns: list[CompletionReturnRecord] = Field(default_factory=list)
    last_readiness_marker_sequence: int | None = None
    no_marker_idle_nudge_count: int = 0
    latest_relevant_change_sequence: int | None = None
    validation_freshness_summary: str | None = None
    changed_file_diffs: list[ChangedFileDiff] = Field(default_factory=list)
    changed_file_contexts: list[ChangedFileContext] = Field(default_factory=list)
    changed_tests_summary: list[ChangedTestsSummary] = Field(default_factory=list)
    validation_outputs: list[ValidationOutput] = Field(default_factory=list)
    inspection_outputs: list[InspectionOutput] = Field(default_factory=list)
    completion_delta_evidence_summary: list[str] = Field(default_factory=list)
    evidence_provenance_summary: EvidenceProvenanceSummary | None = None
    diff_packet_limits: DiffPacketLimits = Field(default_factory=DiffPacketLimits)
    breadth_risk_summary: BreadthRiskSummary | None = None
    completion_payload_mode: Literal["full", "delta", "full_fallback"] | None = None
    completion_payload_since_sequence: int | None = None
    completion_review_thread_id: str | None = None
    adversary_report: AdversaryReport | None = None
    behavior_surface: list[BehaviorSurfaceItem] = Field(default_factory=list)
    prior_uncovered_edge_candidates: list[str] = Field(default_factory=list)


class FinalReport(BaseModel):
    task_path: str
    status: BelloStatus | str
    result: str
    files_changed: list[str] = Field(default_factory=list)
    validations: list[str] = Field(default_factory=list)
    denied_actions: list[str] = Field(default_factory=list)
    interventions: int = 0
    restarts: int = 0
    completion_review_accepted: bool | None = False
    completion_returns: int = 0
    completion_restarts: int = 0
    no_marker_idle_nudges: int = 0
    remaining_risks: list[str] = Field(default_factory=list)
    behavior_evidence_summary: list[str] = Field(default_factory=list)
    files_reviewed_summary: list[str] = Field(default_factory=list)
    packet_or_access_limitations: list[str] = Field(default_factory=list)
    adversary_reports: list[str] = Field(default_factory=list)
    diff_summary: str | None = None


class RestartIssueState(BaseModel):
    interventions: int = 0
    last_sequence: int = 0
    validation_id: str | None = None


class HealthState(BaseModel):
    generation: int = 0
    restart_count: int = 0
    denied_requests: int = 0
    consecutive_failed_tests: int = 0
    repeated_command_count: int = 0
    interventions: int = 0
    minutes_without_progress: int = 0
    risk_signals: list[str] = Field(default_factory=list)
    last_progress_sequence: int = 0
    last_denial: str | None = None
    timeout_fallback_count: int = 0
    parse_failure_count: int = 0
    restart_issue_key: str | None = None
    restart_issue_interventions: int = 0
    restart_issue_last_sequence: int = 0
    restart_issue_validation_id: str | None = None
    restart_issues: dict[str, RestartIssueState] = Field(default_factory=dict)


class HealthDelta(BaseModel):
    generation: int
    denied_requests: int = 0
    consecutive_failed_tests: int = 0
    repeated_command_count: int = 0
    interventions: int = 0
    minutes_without_progress: int = 0
    timeout_fallback_count: int = 0
    parse_failure_count: int = 0
    restart_count: int = 0
    last_denial: str | None = None
    last_progress_sequence: int | None = None
    add_risk_signals: list[str] = Field(default_factory=list)
    clear_risk_signals: bool = False
    reset_generation_scoped: bool = False
    new_generation: int | None = None


def json_schema_for_supervisor_decision() -> dict[str, Any]:
    return SupervisorDecision.model_json_schema()


def openai_strict_json_schema_for_supervisor_decision() -> dict[str, Any]:
    return openai_strict_json_schema(json_schema_for_supervisor_decision())


def json_schema_for_completion_review_decision() -> dict[str, Any]:
    return CompletionReviewDecision.model_json_schema()


def openai_strict_json_schema_for_completion_review_decision() -> dict[str, Any]:
    return openai_strict_json_schema(json_schema_for_completion_review_decision())


def json_schema_for_adv_report_controller_decision() -> dict[str, Any]:
    return AdvReportControllerDecision.model_json_schema()


def openai_strict_json_schema_for_adv_report_controller_decision() -> dict[str, Any]:
    return openai_strict_json_schema(json_schema_for_adv_report_controller_decision())


def json_schema_for_cheap_runtime_decision() -> dict[str, Any]:
    return CheapRuntimeDecision.model_json_schema()


def openai_strict_json_schema_for_cheap_runtime_decision() -> dict[str, Any]:
    return openai_strict_json_schema(json_schema_for_cheap_runtime_decision())


def openai_strict_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    strict_schema = deepcopy(schema)
    _apply_openai_strict_json_schema(strict_schema)
    return strict_schema


def _apply_openai_strict_json_schema(node: Any) -> None:
    if isinstance(node, dict):
        node.pop("default", None)
        properties = node.get("properties")
        if node.get("type") == "object" or isinstance(properties, dict):
            node["additionalProperties"] = False
            if isinstance(properties, dict):
                node["required"] = list(properties)
        for value in node.values():
            _apply_openai_strict_json_schema(value)
    elif isinstance(node, list):
        for item in node:
            _apply_openai_strict_json_schema(item)


# Keywords whose values are maps of subschemas (keyed by any name) or plain data.
_SCHEMA_MAPS = frozenset({"properties", "patternProperties", "dependentSchemas", "$defs", "definitions"})
_SCHEMA_DATA = frozenset({"const", "default", "enum", "examples"})


def nullable_properties_optional(schema: dict[str, Any]) -> dict[str, Any]:
    """A copy of ``schema`` whose objects ($defs included) do not require nullable properties.

    For engines that check an answer against the schema they are given (Claude
    Code's --json-schema, ACP's prompt): a model may then leave out a field whose
    value would be null, and ``fill_omitted_nullable`` restores it. Every other
    required property and ``additionalProperties`` stay as they are. Native Codex
    and Pi keep the strict schema (OpenAI strict mode needs every key).
    """
    relaxed = deepcopy(schema)
    _relax_nullable_required(relaxed, relaxed)
    return relaxed


def fill_omitted_nullable(value: Any, schema: dict[str, Any]) -> Any:
    """A copy of ``value`` with each omitted property whose schema admits null set to None.

    Follows ``schema`` through properties, array items, local $refs and the one
    object or array branch of an anyOf/oneOf (pydantic's ``X | None``). A missing
    non-nullable property stays missing, so validation still rejects it.
    """
    return _fill_nullable(deepcopy(value), schema, schema, 0)


def _relax_nullable_required(node: Any, root: dict[str, Any]) -> None:
    if isinstance(node, list):
        for item in node:
            _relax_nullable_required(item, root)
        return
    if not isinstance(node, dict):
        return
    properties, required = node.get("properties"), node.get("required")
    if isinstance(properties, dict) and isinstance(required, list):
        node["required"] = [name for name in required
                            if not (name in properties and _admits_null(properties[name], root))]
    for key, value in node.items():
        if key in _SCHEMA_MAPS and isinstance(value, dict):
            for subschema in value.values():
                _relax_nullable_required(subschema, root)
        elif key not in _SCHEMA_DATA:
            _relax_nullable_required(value, root)


def _resolve_local_ref(node: Any, root: dict[str, Any]) -> Any:
    """Follow ``#``/``#/...`` references; an unknown, remote or circular one gives None."""
    seen: set[str] = set()
    while isinstance(node, dict) and isinstance(node.get("$ref"), str):
        ref = node["$ref"]
        if ref in seen or not (ref == "#" or ref.startswith("#/")):
            return None
        seen.add(ref)
        node = root
        for part in ref[2:].split("/") if ref != "#" else ():
            part = part.replace("~1", "/").replace("~0", "~")
            if isinstance(node, dict) and part in node:
                node = node[part]
            elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
                node = node[int(part)]
            else:
                return None
    return node


def _admits_null(node: Any, root: dict[str, Any], seen: frozenset[int] = frozenset()) -> bool:
    """Type "null" (alone or in a list), an enum/const null, or an anyOf/oneOf branch that is."""
    node = _resolve_local_ref(node, root)
    if not isinstance(node, dict) or id(node) in seen:
        return False
    kind = node.get("type")
    if kind == "null" or (isinstance(kind, list) and "null" in kind):
        return True
    if (isinstance(node.get("enum"), list) and None in node["enum"]) or ("const" in node and node["const"] is None):
        return True
    return any(_admits_null(branch, root, seen | {id(node)})
               for key in ("anyOf", "oneOf") if isinstance(node.get(key), list) for branch in node[key])


def _schema_kind(node: Any) -> str | None:
    if not isinstance(node, dict):
        return None
    if node.get("type") == "object" or isinstance(node.get("properties"), dict):
        return "object"
    return "array" if node.get("type") == "array" or "items" in node else None


def _fill_nullable(value: Any, node: Any, root: dict[str, Any], depth: int) -> Any:
    node = _resolve_local_ref(node, root)
    kind = "object" if isinstance(value, dict) else "array" if isinstance(value, list) else None
    if not isinstance(node, dict) or kind is None or depth > 100:
        return value
    for key in ("anyOf", "oneOf"):
        branches = node.get(key) if isinstance(node.get(key), list) else []
        matching = [branch for branch in (_resolve_local_ref(item, root) for item in branches)
                    if _schema_kind(branch) == kind]
        if len(matching) == 1:
            value = _fill_nullable(value, matching[0], root, depth + 1)
    properties = node.get("properties")
    if kind == "object" and isinstance(properties, dict):
        for name, subschema in properties.items():
            if name in value:
                value[name] = _fill_nullable(value[name], subschema, root, depth + 1)
            elif _admits_null(subschema, root):
                value[name] = None
    elif kind == "array" and isinstance(node.get("items"), dict):
        value[:] = [_fill_nullable(item, node["items"], root, depth + 1) for item in value]
    return value


def ensure_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False
