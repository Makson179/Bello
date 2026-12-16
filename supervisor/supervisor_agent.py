from __future__ import annotations

import asyncio
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

from pydantic import ValidationError

from supervisor.appserver import AppServerClient, AppServerError, last_agent_message_text, text_input
from supervisor.coder import (
    DEFAULT_INTELLIGENCE,
    apply_intelligence,
    apply_multi_agent_thread_start_params,
    codex_service_tier,
    task_runtime_workspace_roots,
)
from supervisor.completion_context import CompletionContextStore
from supervisor.project_config import MultiAgentConfig
from supervisor.runtime_context import RuntimeContextStore
from supervisor.runtime_errors import bounded_provider_error
from supervisor.prompts import (
    build_adv_report_controller_prompt,
    build_completion_review_prompt,
    build_stateless_supervisor_prompt,
)
from supervisor.schemas import (
    AdvReportControllerDecision,
    AdversaryReport,
    ApprovalContext,
    ApprovalWakeContext,
    BehaviorSurfaceItem,
    BreadthRiskSummary,
    ChangedFile,
    ChangedFileContext,
    ChangedFileDiff,
    ChangedTestsSummary,
    CoderMessage,
    CompletionReviewDecision,
    DiffPacketLimits,
    EvidenceProvenanceSummary,
    HumanMessage,
    InspectionOutput,
    InspectionRun,
    PriorIntervention,
    RestartHandoff,
    SubagentSummary,
    SupervisorDecision,
    SupervisorWakePacket,
    TriggeringAction,
    ValidationOutput,
    ValidationRun,
)
from supervisor.schemas.models import (
    fill_omitted_nullable,
    openai_strict_json_schema_for_adv_report_controller_decision,
    openai_strict_json_schema_for_completion_review_decision,
    openai_strict_json_schema_for_supervisor_decision,
)
from supervisor.state import DECISIONS, HANDOFF, PROGRESS, StateStore
from supervisor.workspace_snapshot import (
    VerificationWorkspaceSnapshot,
    WorkspaceSnapshot,
    WorkspaceSnapshotError,
    create_verification_workspace_snapshot,
)


DEFAULT_SUPERVISOR_TIMEOUT_SECONDS = 360.0
# Completion review reads the whole (growing) workspace at high effort; late-round reviews on
# large tasks were observed needing >900s (a 711k-token read died at the old cap and killed a
# 4.5h run). Keep this above the coder RPC budget, not below it.
DEFAULT_COMPLETION_REVIEW_TIMEOUT_SECONDS = 4800.0
# Runtime prompt-size budgets (characters). Completion now loads detailed evidence
# from separate files instead of compacting a large inlined wake packet.
COMPLETION_PROMPT_TARGET_CHARS = 500_000
RUNTIME_PROMPT_TARGET_CHARS = 120_000
RUNTIME_PROMPT_ULTRA_TARGET_CHARS = 80_000
RUNTIME_PROGRESS_ENTRY_LIMIT = 30
RUNTIME_PROGRESS_CHAR_LIMIT = 12_000
RUNTIME_DECISIONS_ENTRY_LIMIT = 20
RUNTIME_DECISIONS_CHAR_LIMIT = 10_000
RUNTIME_VALIDATION_LIMIT = 12
RUNTIME_INSPECTION_LIMIT = 8
RUNTIME_INTERVENTION_LIMIT = 10


class SupervisorAgentError(RuntimeError):
    pass


class SupervisorTurnError(SupervisorAgentError):
    """A terminal failed/interrupted turn is not a malformed model decision."""

    def __init__(self, turn: dict[str, Any]):
        self.turn_status = turn["status"]
        self.provider_error = bounded_provider_error(turn)
        detail = self.provider_error.get("error", {}).get("message")
        super().__init__(f"supervisor turn {self.turn_status}: {detail or 'no provider detail'}")


class StatelessSupervisorAgent:
    def __init__(
        self,
        client: AppServerClient,
        store: StateStore,
        task_path: Path,
        *,
        workspace_root: Path | None = None,
        task_contents: str | None = None,
        model: str | None = None,
        fast: bool = False,
        intelligence: str | None = DEFAULT_INTELLIGENCE,
        timeout_seconds: float = DEFAULT_SUPERVISOR_TIMEOUT_SECONDS,
        completion_timeout_seconds: float = DEFAULT_COMPLETION_REVIEW_TIMEOUT_SECONDS,
        completion_workspace_write: bool = False,
        completion_source_snapshot: WorkspaceSnapshot | None = None,
        completion_multi_agent: MultiAgentConfig | None = None,
        before_completion_thread_cleanup: Callable[[str, Path], Awaitable[None]] | None = None,
        on_thread_start: Callable[[str], None] | None = None,
        goal: bool = False,
    ):
        self.client = client
        self.store = store
        self.task_path = task_path.resolve()
        self.workspace_root = (workspace_root or store.workspace).resolve()
        self.task_contents = task_contents
        self.model = model
        self.fast = fast
        self.intelligence = intelligence
        self.timeout_seconds = timeout_seconds
        self.completion_timeout_seconds = completion_timeout_seconds
        self.completion_workspace_write = completion_workspace_write
        self.completion_source_snapshot = completion_source_snapshot
        self.completion_multi_agent = completion_multi_agent or MultiAgentConfig()
        self.before_completion_thread_cleanup = before_completion_thread_cleanup
        self.on_thread_start = on_thread_start
        # Goal mode only adds the brief completion guidance to completion-review prompts.
        self.goal = goal
        self.completion_thread_id: str | None = None
        self.completion_workspace_snapshot: VerificationWorkspaceSnapshot | None = None
        self.completion_context_store: CompletionContextStore | None = None

    async def decide(self, packet: SupervisorWakePacket) -> SupervisorDecision:
        prepared = _prepare_runtime_packet(packet)
        # Runtime tools cannot read the private supervisor state, so the complete
        # ledger text omitted from an excerpt is exported as exact read-only copies.
        context = RuntimeContextStore(
            progress=(packet.progress if prepared.progress.strip() != packet.progress.strip() else None),
            decisions=(packet.decisions if prepared.decisions.strip() != packet.decisions.strip() else None),
        )
        try:
            prepared = prepared.model_copy(update=context.paths)
            prompt_packet, prompt = _stateless_prompt_with_budget(prepared)
            context.assert_unchanged()
            decision = await self._decide(
                prompt_packet,
                prompt=prompt,
                schema=openai_strict_json_schema_for_supervisor_decision(),
                model_cls=SupervisorDecision,
                use_case="runtime_monitor",
                timeout_seconds=self.timeout_seconds,
                additional_runtime_roots=context.readable_roots,
            )
            context.assert_unchanged()
            return decision
        finally:
            # _decide closes the stateless reviewer before these copies vanish.
            context.cleanup()

    async def decide_completion(self, packet: SupervisorWakePacket) -> CompletionReviewDecision:
        try:
            return await self._decide_completion_with_retries(packet)
        except BaseException:
            # Preserve inputs between recoverable attempts, but not after a failed
            # review has been handed back to the controller (including cancellation).
            await self.close_completion_review()
            raise

    async def _decide_completion_with_retries(self, packet: SupervisorWakePacket) -> CompletionReviewDecision:
        try:
            return await self._decide_completion_with_prompt(
                packet,
                use_case="completion_review",
            )
        except SupervisorTurnError:
            raise
        except SupervisorAgentError as exc:
            if _is_input_too_large_error(exc):
                try:
                    return await self._decide_completion_with_prompt(
                        packet,
                        task_in_file=True,
                        use_case="completion_review_compact_retry",
                    )
                except SupervisorTurnError:
                    raise
                except SupervisorAgentError as compact_exc:
                    if not _is_invalid_supervisor_decision_error(compact_exc):
                        raise
                    return await self._decide_completion_with_prompt(
                        packet,
                        task_in_file=True,
                        retry_error=str(compact_exc),
                        use_case="completion_review_minimal_retry",
                    )
            if _is_no_message_error(exc):
                return await self._decide_completion_with_prompt(
                    packet,
                    retry_error=str(exc),
                    use_case="completion_review_no_message_minimal_retry",
                )
            if not _is_invalid_supervisor_decision_error(exc):
                raise
            return await self._decide_completion_with_prompt(
                packet,
                retry_error=str(exc),
                use_case="completion_review_minimal_retry",
            )

    async def decide_adv_report(
        self,
        packet: SupervisorWakePacket,
    ) -> AdvReportControllerDecision:
        report = packet.adversary_report
        if report is None or not report.report_text.strip():
            raise SupervisorAgentError(
                "adv_report_controller requires a non-empty adversary_report"
            )
        review_snapshot: VerificationWorkspaceSnapshot | None = None
        try:
            review_snapshot = await self._create_disposable_review_workspace_snapshot(
                prefix="bello-adv-report-review-"
            )
            task_contents = (
                self.task_contents
                if self.task_contents is not None
                else self.task_path.read_text(encoding="utf-8")
            )
            with tempfile.TemporaryDirectory(
                prefix="bello-adv-report-controller-"
            ) as raw_input_root:
                input_root = Path(raw_input_root)
                task_path = input_root / "TASK.md"
                report_path = input_root / "raw_adversary_report.md"
                task_path.write_text(task_contents, encoding="utf-8")
                report_path.write_text(report.report_text, encoding="utf-8")
                decision = await self._decide(
                    packet,
                    prompt=build_adv_report_controller_prompt(
                        task_path=task_path,
                        raw_adversary_report_path=report_path,
                    ),
                    schema=openai_strict_json_schema_for_adv_report_controller_decision(),
                    model_cls=AdvReportControllerDecision,
                    use_case="adv_report_controller",
                    timeout_seconds=self.completion_timeout_seconds,
                    workspace_root_override=review_snapshot.snapshot_root,
                    additional_runtime_roots=[input_root],
                )
        except (OSError, WorkspaceSnapshotError) as exc:
            raise SupervisorAgentError(
                "failed to prepare isolated adv_report_controller inputs"
            ) from exc
        finally:
            if review_snapshot is not None:
                try:
                    await asyncio.to_thread(review_snapshot.cleanup)
                except WorkspaceSnapshotError as exc:
                    raise SupervisorAgentError(
                        "failed to remove isolated adv_report_controller workspace"
                    ) from exc
        if not isinstance(decision, AdvReportControllerDecision):
            raise SupervisorAgentError(
                "adversary report controller returned a different decision type"
            )
        return decision

    async def _decide_completion_with_prompt(
        self,
        packet: SupervisorWakePacket,
        *,
        use_case: str,
        task_in_file: bool = False,
        retry_error: str | None = None,
    ) -> CompletionReviewDecision:
        try:
            if self.completion_context_store is None:
                self.completion_context_store = CompletionContextStore()
            selective_context = self.completion_context_store.write_packet(
                packet, task_in_file=task_in_file,
            )
            prompt = build_completion_review_prompt(packet, selective_context=selective_context, goal=self.goal)
            if retry_error is not None:
                prompt = _minimal_completion_review_retry_prompt(
                    context_prompt=prompt, error=retry_error, packet=packet,
                )
        except OSError as exc:
            await self.close_completion_review()
            raise SupervisorAgentError("failed to prepare protected completion evidence") from exc
        decision = await self._decide(
            packet,
            prompt=prompt,
            schema=openai_strict_json_schema_for_completion_review_decision(),
            model_cls=CompletionReviewDecision,
            use_case=use_case,
            timeout_seconds=self.completion_timeout_seconds,
            persistent_completion_thread=True,
            additional_runtime_roots=[self.completion_context_store.root],
        )
        if not isinstance(decision, CompletionReviewDecision):
            raise SupervisorAgentError("completion review returned non-completion decision")
        return decision

    async def _decide(
        self,
        packet: SupervisorWakePacket,
        *,
        prompt: str,
        schema: dict[str, Any],
        model_cls: type[SupervisorDecision]
        | type[CompletionReviewDecision]
        | type[AdvReportControllerDecision],
        use_case: str,
        timeout_seconds: float,
        persistent_completion_thread: bool = False,
        additional_runtime_roots: list[Path] | None = None,
        workspace_root_override: Path | None = None,
    ) -> SupervisorDecision | CompletionReviewDecision | AdvReportControllerDecision:
        thread_id: str | None = None
        turn_id: str | None = None
        raw_text: str | None = None
        decision: (
            SupervisorDecision | CompletionReviewDecision | AdvReportControllerDecision | None
        ) = None
        audit_error: str | None = None
        decision_workspace_root = (
            workspace_root_override.resolve()
            if workspace_root_override is not None
            else self.workspace_root
        )
        try:
            if persistent_completion_thread and self.completion_workspace_write:
                if self.completion_workspace_snapshot is None:
                    self.completion_workspace_snapshot = (
                        await self._create_completion_workspace_snapshot()
                    )
                decision_workspace_root = self.completion_workspace_snapshot.snapshot_root
            runtime_workspace_roots = task_runtime_workspace_roots(
                decision_workspace_root, self.task_path,
                readonly_roots=(self.completion_source_snapshot.readonly_dependency_roots
                                if self.completion_source_snapshot is not None else ()),
            )
            for root in additional_runtime_roots or []:
                resolved = root.resolve()
                if resolved not in runtime_workspace_roots:
                    runtime_workspace_roots.append(resolved)
            if persistent_completion_thread and self.completion_thread_id:
                thread_id = self.completion_thread_id
                if self.on_thread_start is not None:
                    self.on_thread_start(thread_id)
            else:
                thread_response = await self._await_rpc(
                    "supervisor thread/start response",
                    self.client.thread_start(
                        self._thread_params(
                            role=("completion_review" if persistent_completion_thread
                                  or use_case.startswith("adv_report_controller") else "runtime"),
                            workspace_root=decision_workspace_root,
                            writable=persistent_completion_thread
                            and self.completion_workspace_write,
                            runtime_workspace_roots=runtime_workspace_roots,
                            scratch_root=(self.completion_workspace_snapshot.scratch_root
                                          if persistent_completion_thread and self.completion_workspace_snapshot
                                          else None),
                            multi_agent=(
                                self.completion_multi_agent
                                if persistent_completion_thread
                                else None
                            ),
                        ),
                        timeout=timeout_seconds,
                    ),
                    timeout=timeout_seconds,
                )
                thread = thread_response.get("thread", {})
                thread_id = thread.get("id") if isinstance(thread, dict) else None
                if not isinstance(thread_id, str):
                    raise SupervisorAgentError("supervisor thread/start did not return thread id")
                if self.on_thread_start is not None:
                    self.on_thread_start(thread_id)
                if persistent_completion_thread:
                    self.completion_thread_id = thread_id
            turn_prompt = prompt
            repairing_claude_schema = False
            for attempt in range(2):
                turn_response = await self._await_rpc(
                    "supervisor turn/start response",
                    self.client.turn_start(
                        apply_intelligence(
                            {
                                "threadId": thread_id,
                                "input": [text_input(turn_prompt)],
                                "cwd": str(decision_workspace_root),
                                "runtimeWorkspaceRoots": [
                                    str(root) for root in runtime_workspace_roots
                                ],
                                "approvalPolicy": "never",
                                "sandboxPolicy": (
                                    {
                                        "type": "workspaceWrite",
                                        "writableRoots": [str(decision_workspace_root)],
                                        "networkAccess": False,
                                    }
                                    if persistent_completion_thread
                                    and self.completion_workspace_write
                                    else {"type": "readOnly", "networkAccess": False}
                                ),
                                "outputSchema": schema,
                                "serviceTier": codex_service_tier(fast=self.fast),
                                **({"model": self.model} if self.model else {}),
                            },
                            self.intelligence,
                        ),
                        timeout=timeout_seconds,
                    ),
                    thread_id=thread_id,
                    timeout=timeout_seconds,
                )
                turn = turn_response.get("turn", {})
                turn_id_value = turn.get("id")
                if not isinstance(turn_id_value, str):
                    raise SupervisorAgentError("supervisor turn/start did not return turn id")
                turn_id = turn_id_value
                if turn.get("status") not in {"completed", "failed", "interrupted"}:
                    try:
                        completed = await self.client.wait_for_notification(
                            lambda message: message.method == "turn/completed"
                            and message.params.get("threadId") == thread_id
                            and isinstance(message.params.get("turn"), dict)
                            and message.params["turn"].get("id") == turn_id,
                            timeout=timeout_seconds,
                        )
                    except (asyncio.TimeoutError, AppServerError) as exc:
                        raise SupervisorAgentError(
                            self._stage_error(
                                "supervisor turn/completed notification",
                                thread_id=thread_id,
                                turn_id=turn_id,
                                timeout=timeout_seconds,
                            )
                        ) from exc
                    turn = completed.params.get("turn", {})
                if turn.get("status") in {"failed", "interrupted"}:
                    if persistent_completion_thread and self.completion_workspace_snapshot is not None:
                        await asyncio.to_thread(
                            self.completion_workspace_snapshot.assert_submission_unchanged
                        )
                    if persistent_completion_thread and self.completion_context_store is not None:
                        self.completion_context_store.assert_unchanged()
                    if (
                        attempt == 0
                        and turn.get("status") == "failed"
                        and isinstance(self.model, str)
                        and self.model.startswith("claude-code/")
                        and isinstance(turn.get("error"), dict)
                        and turn["error"].get("belloFailureKind") == "output_schema_validation"
                    ):
                        # Only Claude's own successful-result schema validator can
                        # authorize the existing one-shot malformed-output repair.
                        # A failed answer is a hint, never a candidate decision;
                        # do not consult history, even if this text looks valid.
                        raw_text = last_agent_message_text(turn) or ""
                        audit_error = "Claude adapter rejected the output schema"
                        self._append_wake_audit(
                            packet, thread_id=thread_id, turn_id=turn_id,
                            decision=None, raw_text=raw_text, error=audit_error,
                            use_case=f"{use_case}_parse_retry",
                        )
                        turn_prompt = _repair_json_prompt(
                            raw_text=raw_text, error=audit_error,
                            packet=packet, model_cls=model_cls,
                        )
                        repairing_claude_schema = True
                        continue
                    raise SupervisorTurnError(turn)
                if repairing_claude_schema and turn.get("status") != "completed":
                    raise SupervisorAgentError("Claude schema repair did not complete")
                text = last_agent_message_text(turn)
                if text is None:
                    turns = await self._await_rpc(
                        "supervisor thread/turns/list response",
                        self.client.thread_turns_list(
                            thread_id,
                            limit=5,
                            items_view="full",
                            timeout=timeout_seconds,
                        ),
                        thread_id=thread_id,
                        turn_id=turn_id,
                        timeout=timeout_seconds,
                    )
                    data = turns.get("data", [])
                    if repairing_claude_schema and isinstance(data, list):
                        # The failed-schema answer must not reappear through the
                        # ordinary legacy fallback to another historical turn.
                        data = [value for value in data if isinstance(value, dict)
                                and value.get("id") == turn_id
                                and value.get("status") == "completed"]
                    text = _agent_message_text_from_turns(data, turn_id=turn_id)
                if persistent_completion_thread and self.completion_workspace_snapshot is not None:
                    await asyncio.to_thread(
                        self.completion_workspace_snapshot.assert_submission_unchanged
                    )
                if persistent_completion_thread and self.completion_context_store is not None:
                    self.completion_context_store.assert_unchanged()
                if text is None:
                    if repairing_claude_schema:
                        raise SupervisorAgentError("Claude schema repair did not return current-turn output")
                    audit_error = "supervisor did not produce an agent message"
                    if attempt == 0:
                        self._append_wake_audit(
                            packet,
                            thread_id=thread_id,
                            turn_id=turn_id,
                            decision=None,
                            raw_text=raw_text,
                            error=audit_error,
                            use_case=f"{use_case}_no_message_retry",
                        )
                        continue
                    raise SupervisorAgentError(audit_error)
                raw_text = text
                try:
                    # An omitted field that admits null is null (as on Claude Code and ACP).
                    decision = model_cls.model_validate(fill_omitted_nullable(_parse_json_object(text), schema))
                except (ValidationError, json.JSONDecodeError) as exc:
                    audit_error = f"invalid supervisor decision: {exc}"
                    if attempt == 0:
                        self._append_wake_audit(
                            packet,
                            thread_id=thread_id,
                            turn_id=turn_id,
                            decision=None,
                            raw_text=raw_text,
                            error=audit_error,
                            use_case=f"{use_case}_parse_retry",
                        )
                        turn_prompt = _repair_json_prompt(
                            raw_text=raw_text,
                            error=audit_error,
                            packet=packet,
                            model_cls=model_cls,
                        )
                        continue
                    raise SupervisorAgentError(audit_error) from exc
                if isinstance(decision, (SupervisorDecision, CompletionReviewDecision)):
                    decision.wake_sequence = packet.wake_sequence
                    decision.generation = packet.generation
                audit_error = None
                return decision
            raise SupervisorAgentError("supervisor decision repair loop exhausted")
        except SupervisorAgentError as exc:
            audit_error = str(exc)
            raise
        except Exception as exc:
            audit_error = f"{exc.__class__.__name__}: {exc}"
            raise SupervisorAgentError(audit_error) from exc
        except BaseException as exc:
            audit_error = f"{exc.__class__.__name__}: {exc}"
            raise
        finally:
            self._append_wake_audit(
                packet,
                thread_id=thread_id,
                turn_id=turn_id,
                decision=decision,
                raw_text=raw_text,
                error=audit_error,
                use_case=use_case,
            )
            if thread_id:
                if persistent_completion_thread:
                    if audit_error is not None:
                        await self._cleanup_completion_descendants(thread_id)
                        await self._cleanup_thread(thread_id, turn_id, timeout_seconds)
                        if self.completion_thread_id == thread_id:
                            self.completion_thread_id = None
                        await self._cleanup_completion_workspace_snapshot(preserve_context=True)
                else:
                    await self._cleanup_thread(thread_id, turn_id, timeout_seconds)
            elif persistent_completion_thread and audit_error is not None:
                await self._cleanup_completion_workspace_snapshot(preserve_context=True)

    async def _create_completion_workspace_snapshot(self) -> VerificationWorkspaceSnapshot:
        creation = asyncio.create_task(
            asyncio.to_thread(
                create_verification_workspace_snapshot,
                self.workspace_root,
                source_snapshot=self.completion_source_snapshot,
            )
        )
        try:
            return await asyncio.shield(creation)
        except asyncio.CancelledError:
            # A worker thread cannot be cancelled once copytree has started. Wait for its
            # result and remove it before propagating cancellation so no ownerless temp tree
            # is left behind during pause/shutdown.
            try:
                abandoned = await creation
            except Exception:
                pass
            else:
                await asyncio.to_thread(abandoned.cleanup)
            raise

    async def _create_disposable_review_workspace_snapshot(
        self,
        *,
        prefix: str,
    ) -> VerificationWorkspaceSnapshot:
        creation = asyncio.create_task(
            asyncio.to_thread(
                create_verification_workspace_snapshot,
                self.workspace_root,
                source_snapshot=self.completion_source_snapshot,
                prefix=prefix,
            )
        )
        try:
            return await asyncio.shield(creation)
        except asyncio.CancelledError:
            try:
                abandoned = await creation
            except Exception:
                pass
            else:
                await asyncio.to_thread(abandoned.cleanup)
            raise

    async def close_completion_review(self) -> None:
        thread_id = self.completion_thread_id
        self.completion_thread_id = None
        try:
            if thread_id:
                await self._cleanup_completion_descendants(thread_id)
                await self._cleanup_thread(thread_id, None, self.completion_timeout_seconds)
        finally:
            await self._cleanup_completion_workspace_snapshot()

    async def abandon_completion_review_after_transport_loss(self) -> None:
        """Drop dead app-server ownership without issuing cleanup RPCs.

        A transport loss has already terminated the reviewer process tree. The
        disposable verification workspace is local state and still must be
        removed, but attempting archive/interrupt RPCs against the dead server
        only turns recovery into another provider failure.
        """

        self.completion_thread_id = None
        await self._cleanup_completion_workspace_snapshot()

    async def _cleanup_completion_descendants(self, thread_id: str) -> None:
        callback = self.before_completion_thread_cleanup
        if callback is None:
            return
        snapshot = self.completion_workspace_snapshot
        workspace_root = snapshot.snapshot_root if snapshot is not None else self.workspace_root
        await callback(thread_id, workspace_root)

    async def _cleanup_completion_workspace_snapshot(self, *, preserve_context: bool = False) -> None:
        try:
            snapshot = self.completion_workspace_snapshot
            if snapshot is not None:
                await asyncio.to_thread(snapshot.cleanup)
                if self.completion_workspace_snapshot is snapshot:
                    self.completion_workspace_snapshot = None
        finally:
            context_store = self.completion_context_store
            if context_store is not None and not preserve_context:
                context_store.cleanup()
                if self.completion_context_store is context_store:
                    self.completion_context_store = None

    async def _await_rpc(
        self,
        stage: str,
        awaitable: Any,
        *,
        thread_id: str | None = None,
        turn_id: str | None = None,
        timeout: float,
    ) -> Any:
        try:
            return await asyncio.wait_for(awaitable, timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise SupervisorAgentError(
                self._stage_error(stage, thread_id=thread_id, turn_id=turn_id, timeout=timeout)
            ) from exc
        except SupervisorAgentError:
            raise
        except Exception as exc:
            raise SupervisorAgentError(
                self._stage_error(
                    stage,
                    thread_id=thread_id,
                    turn_id=turn_id,
                    timeout=timeout,
                    detail=f"failed with {exc.__class__.__name__}: {exc}",
                )
            ) from exc

    async def _cleanup_thread(self, thread_id: str, turn_id: str | None, timeout_seconds: float) -> None:
        cleanup_timeout = min(timeout_seconds, 10.0)
        try:
            await self._await_rpc(
                "supervisor thread/archive cleanup",
                self.client.thread_archive(thread_id, timeout=cleanup_timeout),
                thread_id=thread_id,
                turn_id=turn_id,
                timeout=cleanup_timeout,
            )
        except Exception as archive_exc:
            try:
                await self._await_rpc(
                    "supervisor thread/unsubscribe cleanup",
                    self.client.thread_unsubscribe(thread_id, timeout=cleanup_timeout),
                    thread_id=thread_id,
                    turn_id=turn_id,
                    timeout=cleanup_timeout,
                )
            except Exception as unsubscribe_exc:
                self._append_cleanup_error(thread_id, turn_id, archive_exc, unsubscribe_exc)
                return
            self._append_cleanup_error(thread_id, turn_id, archive_exc, None)
            return

    def _append_cleanup_error(
        self,
        thread_id: str,
        turn_id: str | None,
        archive_error: BaseException,
        unsubscribe_error: BaseException | None,
    ) -> None:
        entry: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "type": "supervisor_cleanup_error",
            "thread_id": thread_id,
            "turn_id": turn_id,
            "archive_error": str(archive_error),
        }
        if unsubscribe_error is not None:
            entry["unsubscribe_error"] = str(unsubscribe_error)
        self.store.append_raw_log(entry)

    @staticmethod
    def _stage_error(
        stage: str,
        *,
        thread_id: str | None = None,
        turn_id: str | None = None,
        timeout: float,
        detail: str | None = None,
    ) -> str:
        parts = [stage]
        parts.append(f"timed out after {timeout:g}s")
        if detail:
            parts.append(detail)
        parts.append(f"thread_id={thread_id or 'unknown'}")
        parts.append(f"turn_id={turn_id or 'unknown'}")
        return " ".join(parts)

    async def decide_approval(self, context: ApprovalContext, reason: str) -> SupervisorDecision:
        packet = self.build_packet(
            wake_sequence=self.store.get_bello_config().last_event_sequence + 1,
            current_summary=f"Approval request needs judgment: {reason}",
            triggering_server_request_id=context.server_request_id,
            approval_context=_approval_wake_context(context, reason),
            pending_approvals=[_approval_wake_context(context, reason)],
        )
        return await self.decide(packet)

    def build_packet(
        self,
        *,
        wake_sequence: int,
        current_summary: str,
        diff_summary: str | None = None,
        triggering_item_id: str | None = None,
        triggering_server_request_id: int | str | None = None,
        approval_context: ApprovalWakeContext | None = None,
        pending_approvals: list[ApprovalWakeContext] | None = None,
        triggering_action: TriggeringAction | None = None,
        runtime_triggering_actions: list[TriggeringAction] | None = None,
        subagents: list[SubagentSummary] | None = None,
        last_coder_message: CoderMessage | None = None,
        validations: list[ValidationRun] | None = None,
        inspections: list[InspectionRun] | None = None,
        human_message: HumanMessage | None = None,
        prior_interventions: list[PriorIntervention] | None = None,
        changed_files: list[ChangedFile] | None = None,
        patch_summary: str | None = None,
        completion_attempt_count: int = 0,
        completion_returns_this_generation: int = 0,
        previous_completion_returns: list[Any] | None = None,
        last_readiness_marker_sequence: int | None = None,
        no_marker_idle_nudge_count: int = 0,
        latest_relevant_change_sequence: int | None = None,
        validation_freshness_summary: str | None = None,
        changed_file_diffs: list[ChangedFileDiff] | None = None,
        changed_file_contexts: list[ChangedFileContext] | None = None,
        changed_tests_summary: list[ChangedTestsSummary] | None = None,
        validation_outputs: list[ValidationOutput] | None = None,
        inspection_outputs: list[InspectionOutput] | None = None,
        completion_delta_evidence_summary: list[str] | None = None,
        evidence_provenance_summary: EvidenceProvenanceSummary | None = None,
        diff_packet_limits: DiffPacketLimits | None = None,
        breadth_risk_summary: BreadthRiskSummary | None = None,
        completion_payload_mode: Literal["full", "delta", "full_fallback"] | None = None,
        completion_payload_since_sequence: int | None = None,
        completion_review_thread_id: str | None = None,
        adversary_report: AdversaryReport | None = None,
        behavior_surface: list[BehaviorSurfaceItem] | None = None,
        prior_uncovered_edge_candidates: list[str] | None = None,
    ) -> SupervisorWakePacket:
        cfg = self.store.get_bello_config()
        health = self.store.get_health()
        prior_interventions = prior_interventions or []
        health_payload = health.model_dump(mode="json")
        return SupervisorWakePacket(
            wake_sequence=wake_sequence,
            latest_event_sequence=cfg.last_event_sequence,
            generation=cfg.generation,
            restart_count=cfg.restart_count,
            task_path=str(self.task_path),
            task_contents=(
                self.task_contents
                if self.task_contents is not None
                else self.task_path.read_text(encoding="utf-8") if self.task_path.exists() else ""
            ),
            progress=self.store.read_text(PROGRESS, ""),
            decisions=self.store.read_text(DECISIONS, ""),
            last_actions=self.store.read_recent_actions(10),
            health=health_payload,
            handoff=_read_handoff(self.store),
            recent_events=self.store.read_recent_events(40),
            current_summary=current_summary,
            diff_summary=diff_summary,
            coder_thread_id=cfg.coder_thread_id,
            active_coder_turn_id=cfg.active_coder_turn_id,
            triggering_item_id=triggering_item_id,
            triggering_server_request_id=triggering_server_request_id,
            approval_context=approval_context,
            pending_approvals=pending_approvals or [],
            triggering_action=triggering_action,
            runtime_triggering_actions=runtime_triggering_actions or [],
            subagents=subagents or [],
            last_coder_message=last_coder_message,
            validations=validations or [],
            inspections=inspections or [],
            human_message=human_message,
            prior_interventions=prior_interventions,
            changed_files=changed_files or [],
            patch_summary=patch_summary,
            completion_attempt_count=completion_attempt_count,
            completion_returns_this_generation=completion_returns_this_generation,
            previous_completion_returns=previous_completion_returns or [],
            last_readiness_marker_sequence=last_readiness_marker_sequence,
            no_marker_idle_nudge_count=no_marker_idle_nudge_count,
            latest_relevant_change_sequence=latest_relevant_change_sequence,
            validation_freshness_summary=validation_freshness_summary,
            changed_file_diffs=changed_file_diffs or [],
            changed_file_contexts=changed_file_contexts or [],
            changed_tests_summary=changed_tests_summary or [],
            validation_outputs=validation_outputs or [],
            inspection_outputs=inspection_outputs or [],
            completion_delta_evidence_summary=completion_delta_evidence_summary or [],
            evidence_provenance_summary=evidence_provenance_summary,
            diff_packet_limits=diff_packet_limits or DiffPacketLimits(),
            breadth_risk_summary=breadth_risk_summary,
            completion_payload_mode=completion_payload_mode,
            completion_payload_since_sequence=completion_payload_since_sequence,
            completion_review_thread_id=completion_review_thread_id,
            adversary_report=adversary_report,
            behavior_surface=behavior_surface or [],
            prior_uncovered_edge_candidates=prior_uncovered_edge_candidates or [],
        )

    def _thread_params(
        self,
        *,
        role: Literal["runtime", "completion_review"] = "runtime",
        workspace_root: Path | None = None,
        writable: bool = False,
        runtime_workspace_roots: list[Path] | None = None,
        multi_agent: MultiAgentConfig | None = None,
        scratch_root: Path | None = None,
    ) -> dict[str, Any]:
        active_root = (workspace_root or self.workspace_root).resolve()
        active_runtime_roots = runtime_workspace_roots or [active_root]
        params: dict[str, Any] = {
            "cwd": str(active_root),
            "runtimeWorkspaceRoots": [str(root.resolve()) for root in active_runtime_roots],
            "approvalPolicy": "never",
            "approvalsReviewer": "user",
            "sandbox": "workspace-write" if writable else "read-only",
            "serviceTier": codex_service_tier(fast=self.fast),
            "ephemeral": False,
            "experimentalRawEvents": False,
            "persistExtendedHistory": False,
            "config": {},
        }
        if role == "completion_review":
            apply_multi_agent_thread_start_params(
                params,
                multi_agent or MultiAgentConfig(),
                role="completion_review",
            )
        else:
            params["belloRole"] = "runtime"
            params["config"]["agents"] = {"enabled": False}
        if scratch_root is not None:
            params["runtimeScratchRoot"] = str(scratch_root)
            temp_guidance = "TMPDIR points here. " if os.name != "nt" else "Use this explicit path for temporary files. "
            scratch_instruction = (
                f"Review scratch directory: {scratch_root}. {temp_guidance}"
                "Keep temporary test inputs, outputs, and probe files only here; "
                "they persist between commands in this review and are deleted when it ends. "
                "Do not change submitted source or tests. Give this path to any reviewer subagents."
            )
            params["developerInstructions"] = (
                params.get("developerInstructions", "") + "\n" + scratch_instruction
            ).strip()
        if self.model:
            params["model"] = self.model
        return apply_intelligence(params, self.intelligence)

    def _append_wake_audit(
        self,
        packet: SupervisorWakePacket,
        *,
        thread_id: str | None,
        turn_id: str | None,
        decision: (
            SupervisorDecision | CompletionReviewDecision | AdvReportControllerDecision | None
        ),
        raw_text: str | None,
        error: str | None,
        use_case: str = "runtime_monitor",
    ) -> None:
        if use_case.startswith("adv_report_controller"):
            audit_packet: dict[str, Any] = {
                "task_path": packet.task_path,
                "latest_event_sequence": packet.latest_event_sequence,
            }
        else:
            audit_packet = packet.model_dump(mode="json", exclude={"adversary_report"})
        entry: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "use_case": use_case,
            "wake_sequence": packet.wake_sequence,
            "generation": packet.generation,
            "restart_count": packet.restart_count,
            "thread_id": thread_id,
            "turn_id": turn_id,
            # Controller inputs live only in isolated temporary files. Its audit keeps
            # routing identity, not the raw report or the unrelated accumulated ledger.
            "packet": audit_packet,
        }
        if decision is not None:
            entry["status"] = "decision"
            entry["decision"] = decision.model_dump(mode="json")
        elif error is not None:
            entry["status"] = "error"
            entry["error"] = (
                "adv_report_controller decision failed"
                if use_case.startswith("adv_report_controller")
                else error
            )
        else:
            entry["status"] = "aborted"
        if raw_text is not None and not use_case.startswith("adv_report_controller"):
            entry["raw_text"] = raw_text
        self.store.append_supervisor_wake(entry)

def _parse_json_object(text: str) -> dict[str, Any]:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        candidate = _extract_first_json_object(stripped)
        if candidate and candidate != stripped:
            return json.loads(candidate, strict=False)
        return json.loads(stripped, strict=False)


def _extract_first_json_object(text: str) -> str | None:
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_string = False
    escape = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def _repair_json_prompt(
    *,
    raw_text: str,
    error: str,
    packet: SupervisorWakePacket,
    model_cls: type[SupervisorDecision]
    | type[CompletionReviewDecision]
    | type[AdvReportControllerDecision],
) -> str:
    decision_name = (
        "completion-review"
        if model_cls is CompletionReviewDecision
        else "adversary-report controller"
        if model_cls is AdvReportControllerDecision
        else "runtime supervisor"
    )
    if model_cls is CompletionReviewDecision:
        return _completion_review_repair_json_prompt(raw_text=raw_text, error=error, packet=packet)
    excerpt = raw_text
    if len(excerpt) > 12000:
        excerpt = excerpt[:12000] + "\n...<truncated>"
    return (
        f"Your previous {decision_name} response was not valid structured JSON: {error}\n\n"
        "Return exactly one JSON object matching the required output schema. Do not include markdown, prose, "
        "comments, or extra keys. Keep string fields concise so the JSON is not truncated. Preserve the same "
        f"reviewed packet identity: wake_sequence={packet.wake_sequence}, generation={packet.generation}.\n\n"
        "Previous invalid response excerpt:\n"
        "```text\n"
        f"{excerpt}\n"
        "```"
    )


def _completion_review_repair_json_prompt(
    *,
    raw_text: str,
    error: str,
    packet: SupervisorWakePacket,
) -> str:
    excerpt = raw_text
    if len(excerpt) > 1500:
        excerpt = excerpt[:1500] + "\n...<truncated>"
    return (
        f"Your previous completion-review response was not valid structured JSON: {error}\n\n"
        "Return exactly one compact completion-review JSON object matching the required output schema. "
        "Do not include markdown, prose, comments, or extra keys. Keep the whole JSON under 3000 characters. "
        "Preserve wake_sequence and generation exactly: "
        f"wake_sequence={packet.wake_sequence}, generation={packet.generation}.\n\n"
        "For decision=\"return\" or decision=\"restart\", do not rebuild the full review artifact: set "
        "files_reviewed=[] and behavior_evidence_matrix=[]. For return, include one concrete blocking issue in "
        "uncovered_behaviors, validation_gaps, claim_evidence_mismatches, packet_or_access_limitations, "
        "or changed_test_risks, plus the minimal message_to_coder needed to get that issue fixed. "
        "For restart, include a valid handoff and set message_to_coder=null. "
        "For decision=\"accept\", include only the concise evidence needed by the completion output contract.\n\n"
        "Previous invalid response excerpt, for context only:\n"
        "```text\n"
        f"{excerpt}\n"
        "```"
    )


def _minimal_completion_review_retry_prompt(
    *,
    context_prompt: str,
    error: str,
    packet: SupervisorWakePacket,
) -> str:
    return (
        f"{context_prompt}\n\n"
        "# Emergency compact JSON retry\n"
        f"The previous completion-review attempt failed before a usable decision was parsed: {error}\n"
        "Run the same completion review, but output exactly one compact JSON object matching the required schema. "
        "Do not include markdown, prose, comments, or extra keys. Keep the whole JSON under 3000 characters. "
        "Include all top-level schema fields; use [] or null for empty fields. Preserve "
        f"wake_sequence={packet.wake_sequence} and generation={packet.generation}.\n"
        "If the decision is return or restart, avoid the full evidence matrix: use files_reviewed=[] and "
        "behavior_evidence_matrix=[]. For return, include only the concrete blocker and the minimal message_to_coder "
        "needed to resolve it. For restart, include a valid handoff and set message_to_coder=null. "
        "If the decision is accept, include only concise evidence required by the completion output contract."
    )


def _agent_message_text_from_turns(data: Any, *, turn_id: str | None) -> str | None:
    if not isinstance(data, list):
        return None
    turns = [item for item in data if isinstance(item, dict)]
    if turn_id:
        for turn in turns:
            if turn.get("id") == turn_id:
                text = last_agent_message_text(turn)
                if text is not None:
                    return text
    for turn in turns:
        text = last_agent_message_text(turn)
        if text is not None:
            return text
    return None


def _prompt_with_budget(
    packet: SupervisorWakePacket,
    *,
    builder: Callable[[SupervisorWakePacket], str],
    target: int,
    ultra_target: int,
    ultra: bool = False,
) -> tuple[SupervisorWakePacket, str]:
    prompt = builder(packet)
    effective_target = ultra_target if ultra else target
    if len(prompt) <= effective_target and not ultra:
        return packet, prompt

    levels = _PROMPT_COMPACTION_LEVELS
    selected = levels[-1] if ultra else levels[0]
    compact_packet = _compact_completion_packet(packet, level=selected, original_prompt_chars=len(prompt))
    compact_prompt = builder(compact_packet)
    if ultra:
        return compact_packet, _hard_cap_prompt(compact_prompt)
    for level in levels[1:]:
        if len(compact_prompt) <= effective_target:
            return compact_packet, compact_prompt
        selected = level
        compact_packet = _compact_completion_packet(packet, level=selected, original_prompt_chars=len(prompt))
        compact_prompt = builder(compact_packet)
    return compact_packet, _hard_cap_prompt(compact_prompt)


def _stateless_prompt_with_budget(
    packet: SupervisorWakePacket,
    *,
    ultra: bool = False,
) -> tuple[SupervisorWakePacket, str]:
    return _prompt_with_budget(
        packet,
        builder=build_stateless_supervisor_prompt,
        target=RUNTIME_PROMPT_TARGET_CHARS,
        ultra_target=RUNTIME_PROMPT_ULTRA_TARGET_CHARS,
        ultra=ultra,
    )


# Hard ceiling for any supervisor prompt: the Codex app-server rejects a single
# turn input above 1,048,576 chars (input_too_large). Stay strictly below it.
PROMPT_HARD_CAP_CHARS = 1_000_000


def _hard_cap_prompt(prompt: str) -> str:
    if len(prompt) <= PROMPT_HARD_CAP_CHARS:
        return prompt
    keep = PROMPT_HARD_CAP_CHARS - 200
    return (
        prompt[:keep]
        + "\n…<PROMPT HARD-TRUNCATED to fit the app-server input cap; "
        "read source files and re-run commands yourself to recover any missing detail>"
    )


def _slim_command(text: str | None, *, limit: int = 200) -> str:
    if not text:
        return text or ""
    return text if len(text) <= limit else text[:limit] + " …<truncated; run it yourself>"


def _prepare_runtime_packet(packet: SupervisorWakePacket) -> SupervisorWakePacket:
    progress, progress_total, progress_included = _markdown_tail_excerpt(
        packet.progress,
        entry_limit=RUNTIME_PROGRESS_ENTRY_LIMIT,
        char_limit=RUNTIME_PROGRESS_CHAR_LIMIT,
    )
    decisions, decisions_total, decisions_included = _markdown_tail_excerpt(
        packet.decisions,
        entry_limit=RUNTIME_DECISIONS_ENTRY_LIMIT,
        char_limit=RUNTIME_DECISIONS_CHAR_LIMIT,
    )
    return packet.model_copy(
        update={
            "progress": progress,
            "progress_path": None,
            "progress_total_entries": progress_total,
            "progress_omitted_entries": max(0, progress_total - progress_included),
            "decisions": decisions,
            "decisions_path": None,
            "decisions_total_entries": decisions_total,
            "decisions_omitted_entries": max(0, decisions_total - decisions_included),
            "validations": _select_runtime_validations(
                packet.validations,
                triggering_action=packet.triggering_action,
                triggering_actions=packet.runtime_triggering_actions,
            ),
            "inspections": _select_runtime_inspections(
                packet.inspections,
                triggering_action=packet.triggering_action,
                triggering_actions=packet.runtime_triggering_actions,
            ),
            "prior_interventions": [
                _compact_runtime_intervention(value)
                for value in packet.prior_interventions[-RUNTIME_INTERVENTION_LIMIT:]
            ],
        }
    )


def _markdown_tail_excerpt(
    text: str,
    *,
    entry_limit: int,
    char_limit: int,
) -> tuple[str, int, int]:
    lines = text.splitlines()
    heading = next((line for line in lines if line.startswith("#")), "")
    entries: list[str] = []
    current: list[str] = []
    for line in lines:
        if line.startswith("- "):
            if current:
                entries.append("\n".join(current))
            current = [line]
        elif current:
            current.append(line)
    if current:
        entries.append("\n".join(current))
    if not entries:
        return _bounded_text(text, limit=char_limit), 0, 0

    selected = entries[-entry_limit:]

    def render(values: list[str]) -> str:
        body = "\n".join(values)
        return f"{heading}\n\n{body}".strip() if heading else body

    while len(selected) > 1 and len(render(selected)) > char_limit:
        selected.pop(0)
    excerpt = render(selected)
    if len(excerpt) > char_limit:
        excerpt = _bounded_text(excerpt, limit=char_limit)
    return excerpt, len(entries), len(selected)


def _select_runtime_validations(
    validations: list[ValidationRun],
    *,
    triggering_action: TriggeringAction | None,
    triggering_actions: list[TriggeringAction],
) -> list[ValidationRun]:
    if not validations:
        return []
    selected: list[ValidationRun] = []
    selected_keys: set[tuple[str, int]] = set()

    def add(value: ValidationRun) -> None:
        key = (value.validation_id, value.sequence)
        if key in selected_keys or len(selected) >= RUNTIME_VALIDATION_LIMIT:
            return
        selected_keys.add(key)
        selected.append(value)

    command_keys = list(
        dict.fromkeys(
            key
            for action in ([triggering_action] if triggering_action is not None else [])
            + list(triggering_actions)
            if (key := _normalized_command_key(action.command))
        )
    )
    for command_key in command_keys:
        matching = [
            value
            for value in reversed(validations)
            if _normalized_command_key(value.normalized_command or value.command) == command_key
        ]
        for value in matching[:4]:
            add(value)

    for predicate in (
        lambda value: value.trusted_validation_outcome == "masked_or_unknown",
        lambda value: value.trusted_validation_outcome == "failed",
        lambda value: value.type in {"behavioral", "behavior_demo"}
        and value.trusted_validation_outcome == "passed",
    ):
        match = next((value for value in reversed(validations) if predicate(value)), None)
        if match is not None:
            add(match)

    for value in reversed(validations[-5:]):
        add(value)
    for value in reversed(validations):
        add(value)
        if len(selected) >= RUNTIME_VALIDATION_LIMIT:
            break
    return [
        _compact_runtime_validation(value)
        for value in sorted(selected, key=lambda item: item.sequence)
    ]


def _select_runtime_inspections(
    inspections: list[InspectionRun],
    *,
    triggering_action: TriggeringAction | None,
    triggering_actions: list[TriggeringAction],
) -> list[InspectionRun]:
    if not inspections:
        return []
    selected: list[InspectionRun] = []
    selected_keys: set[tuple[str, int]] = set()

    def add(value: InspectionRun) -> None:
        key = (value.inspection_id, value.sequence)
        if key in selected_keys or len(selected) >= RUNTIME_INSPECTION_LIMIT:
            return
        selected_keys.add(key)
        selected.append(value)

    command_keys = list(
        dict.fromkeys(
            key
            for action in ([triggering_action] if triggering_action is not None else [])
            + list(triggering_actions)
            if (key := _normalized_command_key(action.command))
        )
    )
    for command_key in command_keys:
        matching = [
            value
            for value in reversed(inspections)
            if _normalized_command_key(value.normalized_command or value.command) == command_key
        ]
        for value in matching[:3]:
            add(value)

    seen_commands: set[str] = set()
    for value in reversed(inspections):
        key = _normalized_command_key(value.normalized_command or value.command)
        if key in seen_commands:
            continue
        seen_commands.add(key)
        add(value)
        if len(selected) >= RUNTIME_INSPECTION_LIMIT:
            break
    return [
        _compact_runtime_inspection(value)
        for value in sorted(selected, key=lambda item: item.sequence)
    ]


def _compact_runtime_validation(value: ValidationRun) -> ValidationRun:
    had_output = bool(value.captured_output.strip())
    return value.model_copy(
        update={
            "command": _slim_command(value.command, limit=300),
            "raw_command": None,
            "normalized_command": None,
            "cwd": None,
            "summary": _bounded_text(value.summary, limit=800),
            "captured_output": "",
            "captured_output_truncated": value.captured_output_truncated or had_output,
            "raw_selector": _bounded_text(value.raw_selector, limit=300) if value.raw_selector else None,
            "executed_test_names": _bounded_string_list(value.executed_test_names),
            "executed_test_files": _bounded_string_list(value.executed_test_files),
            "target_files_or_test_files": _bounded_string_list(value.target_files_or_test_files),
        }
    )


def _compact_runtime_inspection(value: InspectionRun) -> InspectionRun:
    had_output = bool(value.captured_output.strip())
    return value.model_copy(
        update={
            "command": _slim_command(value.command, limit=300),
            "raw_command": None,
            "normalized_command": None,
            "cwd": None,
            "summary": _bounded_text(value.summary, limit=600),
            "captured_output": "",
            "captured_output_truncated": value.captured_output_truncated or had_output,
            "inspected_paths": _bounded_string_list(value.inspected_paths),
        }
    )


def _compact_runtime_intervention(value: PriorIntervention) -> PriorIntervention:
    return value.model_copy(
        update={
            "reason": _bounded_text(value.reason, limit=400),
            "message_to_coder": _bounded_text(value.message_to_coder, limit=1000),
        }
    )


def _bounded_string_list(values: list[str], *, limit: int = 20, item_limit: int = 240) -> list[str]:
    bounded = [_bounded_text(value, limit=item_limit) for value in values[:limit]]
    omitted = len(values) - len(bounded)
    if omitted > 0:
        bounded.append(f"...<{omitted} more>")
    return bounded


def _normalized_command_key(command: str | None) -> str:
    return " ".join((command or "").strip().split())


class _PromptCompactionLevel:
    def __init__(
        self,
        *,
        name: str,
        ledger_summary_limit: int,
        output_summary_limit: int | None,
        output_capture_limit: int | None,
        diff_limit: int | None,
        context_limit: int | None,
        recent_events_limit: int | None,
        output_item_limit: int | None,
    ) -> None:
        self.name = name
        self.ledger_summary_limit = ledger_summary_limit
        self.output_summary_limit = output_summary_limit
        self.output_capture_limit = output_capture_limit
        self.diff_limit = diff_limit
        self.context_limit = context_limit
        self.recent_events_limit = recent_events_limit
        self.output_item_limit = output_item_limit


# Progressive compaction levels, shared by runtime and completion prompt budgets.
# Each level strips more aggressively: first the raw captured_output of the ledger
# runs, then bounds output/diff/context text, then caps item counts and event count.
_PROMPT_COMPACTION_LEVELS = (
    _PromptCompactionLevel(
        name="metadata_ledger",
        ledger_summary_limit=1000,
        output_summary_limit=None,
        output_capture_limit=None,
        diff_limit=None,
        context_limit=None,
        recent_events_limit=None,
        output_item_limit=None,
    ),
    _PromptCompactionLevel(
        name="bounded_outputs",
        ledger_summary_limit=800,
        output_summary_limit=2200,
        output_capture_limit=8000,
        diff_limit=None,
        context_limit=None,
        recent_events_limit=None,
        output_item_limit=None,
    ),
    _PromptCompactionLevel(
        name="compact_outputs",
        ledger_summary_limit=600,
        output_summary_limit=1400,
        output_capture_limit=4000,
        diff_limit=10000,
        context_limit=6500,
        recent_events_limit=30,
        output_item_limit=100,
    ),
    _PromptCompactionLevel(
        name="ultra_compact_outputs",
        ledger_summary_limit=450,
        output_summary_limit=900,
        output_capture_limit=1800,
        diff_limit=7000,
        context_limit=4000,
        recent_events_limit=20,
        output_item_limit=60,
    ),
)


def _compact_completion_packet(
    packet: SupervisorWakePacket,
    *,
    level: _PromptCompactionLevel,
    original_prompt_chars: int,
) -> SupervisorWakePacket:
    diff_limits = packet.diff_packet_limits
    reasons = [
        reason
        for reason in (diff_limits.truncation_reason or "").split("; ")
        if reason
    ]
    reasons.append(
        f"completion prompt compacted for app-server budget: level={level.name}, "
        f"original_prompt_chars={original_prompt_chars}, target_chars={COMPLETION_PROMPT_TARGET_CHARS}"
    )
    if level.output_item_limit is not None:
        validation_outputs = _most_recent_by_sequence(packet.validation_outputs, limit=level.output_item_limit)
        inspection_outputs = _most_recent_by_sequence(packet.inspection_outputs, limit=level.output_item_limit)
    else:
        validation_outputs = packet.validation_outputs
        inspection_outputs = packet.inspection_outputs
    return packet.model_copy(
        update={
            "validations": [_compact_validation_run(value, level=level) for value in packet.validations],
            "inspections": [_compact_inspection_run(value, level=level) for value in packet.inspections],
            "validation_outputs": [
                _compact_validation_output(value, level=level) for value in validation_outputs
            ],
            "inspection_outputs": [
                _compact_inspection_output(value, level=level) for value in inspection_outputs
            ],
            "changed_file_diffs": [
                _compact_changed_file_diff(value, level=level) for value in packet.changed_file_diffs
            ],
            "changed_file_contexts": [
                _compact_changed_file_context(value, level=level) for value in packet.changed_file_contexts
            ],
            "recent_events": (
                packet.recent_events[-level.recent_events_limit :]
                if level.recent_events_limit is not None
                else packet.recent_events
            ),
            "diff_packet_limits": diff_limits.model_copy(
                update={
                    "materially_truncated": True,
                    "truncation_reason": "; ".join(reasons),
                }
            ),
        }
    )


def _most_recent_by_sequence(items: list[Any], *, limit: int) -> list[Any]:
    if len(items) <= limit:
        return items
    return sorted(items, key=lambda item: getattr(item, "sequence", 0))[-limit:]


def _compact_validation_run(validation: ValidationRun, *, level: _PromptCompactionLevel) -> ValidationRun:
    had_output = bool(validation.captured_output.strip())
    return validation.model_copy(
        update={
            "command": _slim_command(validation.command, limit=200),
            "raw_command": "",
            "normalized_command": "",
            "cwd": "",
            "summary": _bounded_text(validation.summary, limit=level.ledger_summary_limit),
            "captured_output": "",
            "captured_output_truncated": validation.captured_output_truncated or had_output,
        }
    )


def _compact_inspection_run(inspection: InspectionRun, *, level: _PromptCompactionLevel) -> InspectionRun:
    had_output = bool(inspection.captured_output.strip())
    return inspection.model_copy(
        update={
            "command": _slim_command(inspection.command, limit=200),
            "raw_command": "",
            "normalized_command": "",
            "cwd": "",
            "summary": _bounded_text(inspection.summary, limit=level.ledger_summary_limit),
            "captured_output": "",
            "captured_output_truncated": inspection.captured_output_truncated or had_output,
        }
    )


def _compact_validation_output(output: ValidationOutput, *, level: _PromptCompactionLevel) -> ValidationOutput:
    summary = output.stdout_or_summary
    captured = output.captured_output
    if level.output_summary_limit is not None:
        summary = _bounded_text(summary, limit=level.output_summary_limit)
    if level.output_capture_limit is not None:
        captured = _bounded_text(captured, limit=level.output_capture_limit)
    return output.model_copy(
        update={
            "stdout_or_summary": summary,
            "captured_output": captured,
            "output_truncated": output.output_truncated
            or len(summary) < len(output.stdout_or_summary)
            or len(captured) < len(output.captured_output),
        }
    )


def _compact_inspection_output(output: InspectionOutput, *, level: _PromptCompactionLevel) -> InspectionOutput:
    summary = output.stdout_or_summary
    captured = output.captured_output
    if level.output_summary_limit is not None:
        summary = _bounded_text(summary, limit=level.output_summary_limit)
    if level.output_capture_limit is not None:
        captured = _bounded_text(captured, limit=level.output_capture_limit)
    return output.model_copy(
        update={
            "stdout_or_summary": summary,
            "captured_output": captured,
            "output_truncated": output.output_truncated
            or len(summary) < len(output.stdout_or_summary)
            or len(captured) < len(output.captured_output),
        }
    )


def _compact_changed_file_diff(changed: ChangedFileDiff, *, level: _PromptCompactionLevel) -> ChangedFileDiff:
    if level.diff_limit is None:
        return changed
    bounded = _bounded_text(changed.diff, limit=level.diff_limit)
    return changed.model_copy(
        update={
            "diff": bounded,
            "diff_truncated": changed.diff_truncated or len(bounded) < len(changed.diff),
        }
    )


def _compact_changed_file_context(
    context: ChangedFileContext,
    *,
    level: _PromptCompactionLevel,
) -> ChangedFileContext:
    if level.context_limit is None:
        return context
    bounded = _bounded_text(context.final_snippets_around_changed_hunks, limit=level.context_limit)
    return context.model_copy(
        update={
            "final_snippets_around_changed_hunks": bounded,
            "context_truncated": context.context_truncated
            or len(bounded) < len(context.final_snippets_around_changed_hunks),
        }
    )


def _bounded_text(text: str, *, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 20:
        return text[:limit]
    return text[: limit - 15] + "\n...<truncated>"


def _is_input_too_large_error(exc: BaseException) -> bool:
    text = str(exc)
    return "input_too_large" in text or "Input exceeds the maximum length" in text


def _is_invalid_supervisor_decision_error(exc: BaseException) -> bool:
    return "invalid supervisor decision:" in str(exc)


def _is_no_message_error(exc: BaseException) -> bool:
    return "did not produce an agent message" in str(exc)


def _approval_wake_context(context: ApprovalContext, reason: str | None = None) -> ApprovalWakeContext:
    return ApprovalWakeContext(
        request_type=context.request_type.value,
        server_request_id=context.server_request_id,
        method=context.server_request_method,
        available_decisions=context.available_decisions,
        command=context.command,
        file_changes=context.file_changes,
        paths=context.paths,
        cwd=context.cwd,
        grant_root=context.grant_root,
        network_approval_context=context.network_approval_context,
        proposed_execpolicy_amendment=context.proposed_execpolicy_amendment,
        proposed_network_policy_amendments=context.proposed_network_policy_amendments,
        reason=reason,
    )


def _read_handoff(store: StateStore) -> RestartHandoff | None:
    raw = store.read_text(HANDOFF, "").strip()
    if not raw:
        return None
    try:
        return RestartHandoff.model_validate_json(raw)
    except Exception:
        return None
