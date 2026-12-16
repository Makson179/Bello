from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import supervisor.policy as policy_module
import supervisor.policy_bello as policy_bello
from supervisor.appserver import AppServerMessage
from supervisor.approvals import ApprovalManager, normalize_approval_request
from supervisor.policy_bello import BELLO_PLUGIN_DENIAL, BELLO_RUN_DENIAL
from supervisor.schemas import ApprovalDecisionKind, SupervisorDecision, SupervisorDecisionKind


def _approval_manager(*args, shell_kind="posix", **kwargs) -> ApprovalManager:
    """Build an approval manager with the legacy POSIX contract made explicit."""

    return ApprovalManager(*args, shell_kind=shell_kind, **kwargs)


def message(method: str, request_id: int, params: dict) -> AppServerMessage:
    return AppServerMessage({"id": request_id, "method": method, "params": params})


def command_context(tmp_path: Path, command: str, *, available=None):
    return normalize_approval_request(
        message(
            "item/commandExecution/requestApproval",
            100,
            {
                "threadId": "t",
                "turnId": "u",
                "itemId": "i",
                "command": command,
                "cwd": str(tmp_path),
                "availableDecisions": available if available is not None else ["accept", "decline", "cancel"],
            },
        )
    )


class FakeFullSupervisor:
    def __init__(self, decision: SupervisorDecision | None = None, exc: BaseException | None = None) -> None:
        self.decision = decision or SupervisorDecision(
            decision=SupervisorDecisionKind.APPROVE,
            approval_decision=ApprovalDecisionKind.ACCEPT,
            reason="full supervisor approved",
        )
        self.exc = exc
        self.calls = 0
        self.contexts = []
        self.reasons = []

    async def decide_approval(self, context, reason):
        self.calls += 1
        self.contexts.append(context)
        self.reasons.append(reason)
        if self.exc is not None:
            raise self.exc
        return self.decision


def test_approval_manager_uses_native_shell_default(tmp_path: Path) -> None:
    manager = ApprovalManager(tmp_path)

    assert manager.policy.shell_kind == policy_module.native_shell_kind()


@pytest.mark.asyncio
async def test_command_approval_constrained_by_available_decisions(tmp_path: Path) -> None:
    (tmp_path / "TASK.md").write_text("# Task", encoding="utf-8")
    ctx = normalize_approval_request(
        message(
            "item/commandExecution/requestApproval",
            10,
            {
                "threadId": "t",
                "turnId": "u",
                "itemId": "i",
                "command": "ls",
                "cwd": str(tmp_path),
                "availableDecisions": ["decline", "cancel"],
            },
        )
    )

    decision = await _approval_manager(tmp_path).decide(ctx)

    assert decision.decision in {"decline", "cancel"}


@pytest.mark.asyncio
async def test_network_approval_routes_to_supervisor_or_denies(tmp_path: Path) -> None:
    ctx = normalize_approval_request(
        message(
            "item/commandExecution/requestApproval",
            11,
            {
                "threadId": "t",
                "turnId": "u",
                "itemId": "i",
                "command": "curl https://example.com",
                "networkApprovalContext": {"host": "example.com", "protocol": "https"},
                "availableDecisions": ["accept", "decline", "cancel"],
            },
        )
    )

    decision = await _approval_manager(tmp_path).decide(ctx)

    assert decision.decision in {"decline", "cancel"}


@pytest.mark.asyncio
async def test_accept_with_execpolicy_amendment_only_for_command(tmp_path: Path) -> None:
    class Reviewer:
        async def decide_approval(self, context, reason):
            return SupervisorDecision(
                decision=SupervisorDecisionKind.APPROVE,
                approval_decision=ApprovalDecisionKind.ACCEPT,
                execpolicy_amendment=["pytest tests/*"],
                reason="safe repeated validation",
            )

    ctx = normalize_approval_request(
        message(
            "item/commandExecution/requestApproval",
            12,
            {
                "threadId": "t",
                "turnId": "u",
                "itemId": "i",
                "command": "pytest tests/test_x.py",
                "availableDecisions": [
                    "accept",
                    {"acceptWithExecpolicyAmendment": {"execpolicy_amendment": ["pytest tests/*"]}},
                    "decline",
                ],
            },
        )
    )

    decision = await _approval_manager(tmp_path, supervisor=Reviewer()).decide(ctx)

    assert isinstance(decision.decision, dict)
    assert "acceptWithExecpolicyAmendment" in decision.decision


@pytest.mark.asyncio
async def test_accept_for_session_with_exact_execpolicy_amendment_uses_offered_protocol_decision(
    tmp_path: Path,
) -> None:
    amendment = ["./compile.sh"]

    class Reviewer:
        async def decide_approval(self, context, reason):
            return SupervisorDecision(
                decision=SupervisorDecisionKind.APPROVE,
                approval_decision=ApprovalDecisionKind.ACCEPT_FOR_SESSION,
                execpolicy_amendment=amendment,
                reason="approve the exact repeated build",
            )

    offered_decision = {"acceptWithExecpolicyAmendment": {"execpolicy_amendment": amendment}}
    ctx = normalize_approval_request(
        message(
            "item/commandExecution/requestApproval",
            13,
            {
                "threadId": "thread",
                "turnId": "turn",
                "itemId": "build",
                "command": "/bin/bash -lc ./compile.sh",
                "cwd": str(tmp_path),
                "proposedExecpolicyAmendment": amendment,
                "availableDecisions": ["accept", offered_decision, "cancel"],
            },
        )
    )

    decision = await _approval_manager(tmp_path, supervisor=Reviewer()).decide(ctx)

    assert decision.decision == offered_decision
    assert decision.from_supervisor is True


@pytest.mark.asyncio
async def test_accept_for_session_cannot_substitute_unoffered_execpolicy_amendment(tmp_path: Path) -> None:
    offered_amendment = ["./compile.sh"]

    class Reviewer:
        async def decide_approval(self, context, reason):
            return SupervisorDecision(
                decision=SupervisorDecisionKind.APPROVE,
                approval_decision=ApprovalDecisionKind.ACCEPT_FOR_SESSION,
                execpolicy_amendment=["./other-command"],
                reason="approve a different command",
            )

    ctx = normalize_approval_request(
        message(
            "item/commandExecution/requestApproval",
            14,
            {
                "command": "/bin/bash -lc ./compile.sh",
                "cwd": str(tmp_path),
                "proposedExecpolicyAmendment": offered_amendment,
                "availableDecisions": [
                    "accept",
                    {"acceptWithExecpolicyAmendment": {"execpolicy_amendment": offered_amendment}},
                    "cancel",
                ],
            },
        )
    )

    decision = await _approval_manager(tmp_path, supervisor=Reviewer()).decide(ctx)

    assert decision.decision == "cancel"


@pytest.mark.asyncio
async def test_network_approval_never_persists_broad_execpolicy_amendment(tmp_path: Path) -> None:
    amendment = ["curl", "-L"]
    supervisor = FakeFullSupervisor(
        SupervisorDecision(
            decision=SupervisorDecisionKind.APPROVE,
            approval_decision=ApprovalDecisionKind.ACCEPT,
            execpolicy_amendment=amendment,
            persistent_decision="allow this command prefix",
            reason="reference host is required by the task",
        )
    )
    ctx = normalize_approval_request(
        message(
            "item/commandExecution/requestApproval",
            120,
            {
                "command": "curl -L https://example.com",
                "cwd": str(tmp_path),
                "networkApprovalContext": {"host": "example.com", "protocol": "https", "port": 443},
                "proposedExecpolicyAmendment": amendment,
                "availableDecisions": [
                    "accept",
                    {"acceptWithExecpolicyAmendment": {"execpolicy_amendment": amendment}},
                    "decline",
                ],
            },
        )
    )

    decision = await _approval_manager(tmp_path, supervisor=supervisor).decide(ctx)

    assert decision.decision == "accept"
    assert decision.persistent_decision is None


@pytest.mark.asyncio
async def test_network_approval_cannot_write_to_immutable_original_workspace(tmp_path: Path) -> None:
    original = tmp_path / "original"
    original.mkdir()
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    supervisor = FakeFullSupervisor()
    ctx = command_context(
        snapshot,
        f"curl -fsSL https://example.com/ -o {original / 'download.html'}",
    )
    ctx = ctx.model_copy(
        update={
            "network_approval_context": {
                "host": "example.com",
                "protocol": "https",
                "port": 443,
            }
        }
    )

    decision = await _approval_manager(
        snapshot,
        supervisor=supervisor,
        immutable_paths=(original,),
    ).decide(ctx)

    assert decision.decision in {"decline", "cancel"}
    assert "immutable path" in decision.reason
    assert supervisor.calls == 0


@pytest.mark.asyncio
async def test_network_command_without_protocol_context_still_cannot_persist_amendment(tmp_path: Path) -> None:
    amendment = ["set", "-o", "pipefail"]
    supervisor = FakeFullSupervisor(
        SupervisorDecision(
            decision=SupervisorDecisionKind.APPROVE,
            approval_decision=ApprovalDecisionKind.ACCEPT,
            execpolicy_amendment=amendment,
            persistent_decision="allow this command prefix",
            reason="reference host is required by the task",
        )
    )
    ctx = normalize_approval_request(
        message(
            "item/commandExecution/requestApproval",
            121,
            {
                "command": "set -o pipefail\ncurl -L https://example.com | sed -n '1p'",
                "cwd": str(tmp_path),
                "proposedExecpolicyAmendment": amendment,
                "availableDecisions": [
                    "accept",
                    {"acceptWithExecpolicyAmendment": {"execpolicy_amendment": amendment}},
                    "decline",
                ],
            },
        )
    )

    decision = await _approval_manager(tmp_path, supervisor=supervisor).decide(ctx)

    assert decision.decision == "accept"
    assert decision.persistent_decision is None


@pytest.mark.asyncio
async def test_network_policy_amendment_cannot_be_accepted_for_session(tmp_path: Path) -> None:
    supervisor = FakeFullSupervisor(
        SupervisorDecision(
            decision=SupervisorDecisionKind.APPROVE,
            approval_decision=ApprovalDecisionKind.ACCEPT_FOR_SESSION,
            reason="repeatable network access",
        )
    )
    ctx = normalize_approval_request(
        message(
            "item/commandExecution/requestApproval",
            122,
            {
                "command": "curl https://example.com",
                "cwd": str(tmp_path),
                "proposedNetworkPolicyAmendments": [{"host": "example.com"}],
                "availableDecisions": ["acceptForSession", "decline", "cancel"],
            },
        )
    )

    decision = await _approval_manager(tmp_path, supervisor=supervisor).decide(ctx)

    assert decision.decision in {"decline", "cancel"}


@pytest.mark.asyncio
async def test_file_change_to_immutable_task_is_denied(tmp_path: Path) -> None:
    task = tmp_path / "TASK.md"
    task.write_text("# Task\n", encoding="utf-8")
    ctx = normalize_approval_request(
        message(
            "item/fileChange/requestApproval",
            121,
            {
                "cwd": str(tmp_path),
                "grantRoot": str(task),
                "availableDecisions": ["accept", "decline", "cancel"],
            },
        )
    )

    decision = await _approval_manager(tmp_path, immutable_paths=(task,)).decide(ctx)

    assert decision.decision in {"decline", "cancel"}
    assert "immutable path" in decision.reason


@pytest.mark.asyncio
async def test_file_change_does_not_emit_execpolicy_amendment(tmp_path: Path) -> None:
    class Reviewer:
        async def decide_approval(self, context, reason):
            return SupervisorDecision(
                decision=SupervisorDecisionKind.APPROVE,
                approval_decision=ApprovalDecisionKind.ACCEPT,
                execpolicy_amendment=["never"],
                reason="approve file",
            )

    ctx = normalize_approval_request(
        message(
            "item/fileChange/requestApproval",
            13,
            {"threadId": "t", "turnId": "u", "itemId": "i", "grantRoot": str(tmp_path), "availableDecisions": ["accept", "decline"]},
        )
    )

    decision = await _approval_manager(tmp_path, supervisor=Reviewer()).decide(ctx)

    assert decision.decision == "accept"


@pytest.mark.asyncio
async def test_file_change_without_exposed_paths_allows_workspace_edit(tmp_path: Path) -> None:
    ctx = normalize_approval_request(
        message(
            "item/fileChange/requestApproval",
            14,
            {"threadId": "t", "turnId": "u", "itemId": "i", "availableDecisions": ["accept", "decline", "cancel"]},
        )
    )

    decision = await _approval_manager(tmp_path).decide(ctx)

    assert decision.decision == "accept"


@pytest.mark.asyncio
async def test_supervisor_approve_with_denial_choice_fails_closed(tmp_path: Path) -> None:
    class Reviewer:
        async def decide_approval(self, context, reason):
            return SupervisorDecision(
                decision=SupervisorDecisionKind.APPROVE,
                approval_decision=ApprovalDecisionKind.DECLINE,
                reason="wrong shape",
            )

    ctx = normalize_approval_request(
        message(
            "item/commandExecution/requestApproval",
            15,
            {"command": "pytest", "availableDecisions": ["accept", "decline", "cancel"]},
        )
    )

    decision = await _approval_manager(tmp_path, supervisor=Reviewer()).decide(ctx)

    assert decision.decision in {"decline", "cancel"}


@pytest.mark.asyncio
async def test_supervisor_deny_with_approval_choice_fails_closed(tmp_path: Path) -> None:
    class Reviewer:
        async def decide_approval(self, context, reason):
            return SupervisorDecision(
                decision=SupervisorDecisionKind.DENY,
                approval_decision=ApprovalDecisionKind.ACCEPT,
                reason="wrong shape",
            )

    ctx = normalize_approval_request(
        message(
            "item/commandExecution/requestApproval",
            16,
            {"command": "pytest", "availableDecisions": ["accept", "decline", "cancel"]},
        )
    )

    decision = await _approval_manager(tmp_path, supervisor=Reviewer()).decide(ctx)

    assert decision.decision in {"decline", "cancel"}


@pytest.mark.asyncio
async def test_accept_for_session_rejected_for_forbidden_classes(tmp_path: Path) -> None:
    class Reviewer:
        async def decide_approval(self, context, reason):
            return SupervisorDecision(
                decision=SupervisorDecisionKind.APPROVE,
                approval_decision=ApprovalDecisionKind.ACCEPT_FOR_SESSION,
                reason="repeatable",
            )

    ctx = normalize_approval_request(
        message(
            "item/commandExecution/requestApproval",
            17,
            {"command": "git push origin main", "availableDecisions": ["acceptForSession", "decline", "cancel"]},
        )
    )

    decision = await _approval_manager(tmp_path, supervisor=Reviewer()).decide(ctx)

    assert decision.decision in {"decline", "cancel"}


@pytest.mark.asyncio
async def test_execpolicy_amendment_requires_exact_offer(tmp_path: Path) -> None:
    class Reviewer:
        async def decide_approval(self, context, reason):
            return SupervisorDecision(
                decision=SupervisorDecisionKind.APPROVE,
                approval_decision=ApprovalDecisionKind.ACCEPT,
                execpolicy_amendment=["pytest tests/other.py"],
                reason="safe repeated validation",
            )

    ctx = normalize_approval_request(
        message(
            "item/commandExecution/requestApproval",
            18,
            {
                "command": "pytest tests/test_x.py",
                "availableDecisions": [
                    "accept",
                    {"acceptWithExecpolicyAmendment": {"execpolicy_amendment": ["pytest tests/test_x.py"]}},
                    "decline",
                ],
            },
        )
    )

    decision = await _approval_manager(tmp_path, supervisor=Reviewer()).decide(ctx)

    assert decision.decision == "accept"


@pytest.mark.asyncio
async def test_recursive_delete_of_tracked_path_is_denied(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('tracked')\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True, text=True)
    subprocess.run(["git", "add", "src/app.py"], cwd=tmp_path, check=True, capture_output=True, text=True)
    ctx = normalize_approval_request(
        message(
            "item/commandExecution/requestApproval",
            19,
            {"command": "rm -rf src", "cwd": str(tmp_path), "availableDecisions": ["accept", "decline", "cancel"]},
        )
    )

    decision = await _approval_manager(tmp_path).decide(ctx)

    assert decision.decision in {"decline", "cancel"}
    assert "git-tracked" in decision.reason


@pytest.mark.asyncio
async def test_deterministic_allow_bypasses_full_review(tmp_path: Path) -> None:
    full = FakeFullSupervisor()
    ctx = command_context(tmp_path, "ls")

    decision = await _approval_manager(tmp_path, supervisor=full).decide(ctx)

    assert decision.decision == "accept"
    assert full.calls == 0


@pytest.mark.parametrize(
    "command",
    [
        "/bin/bash -lc 'make -j4'",
        "/bin/bash -lc ./run_visible_tests.sh",
        "{workspace}/.venv/bin/python3 -m pytest tests/public/test_public.py::test_public -v --tb=short",
        "/bin/bash -lc './c_compiler /tmp/input.c -o /tmp/out'",
        "rm -rf tests/__pycache__",
    ],
)
@pytest.mark.asyncio
async def test_project_execution_commands_use_full_supervisor_review(tmp_path: Path, command: str) -> None:
    full = FakeFullSupervisor()
    ctx = command_context(tmp_path, command.format(workspace=tmp_path))

    decision = await _approval_manager(tmp_path, supervisor=full).decide(ctx)

    assert decision.decision == "accept"
    assert full.calls == 1


@pytest.mark.asyncio
async def test_shell_heredoc_task_command_still_uses_full_supervisor(tmp_path: Path) -> None:
    full = FakeFullSupervisor()
    ctx = command_context(
        tmp_path,
        "bash -lc 'cat > /tmp/input.c <<EOF\nint main(void){return 0;}\nEOF'",
    )

    decision = await _approval_manager(tmp_path, supervisor=full).decide(ctx)

    assert decision.decision == "accept"
    assert full.calls == 1


@pytest.mark.asyncio
async def test_private_c_compiler_input_still_uses_full_supervisor(tmp_path: Path) -> None:
    full = FakeFullSupervisor()
    ctx = command_context(tmp_path, "./c_compiler /tmp/private/input.c -o /tmp/out")

    decision = await _approval_manager(tmp_path, supervisor=full).decide(ctx)

    assert decision.decision == "accept"
    assert full.calls == 1


@pytest.mark.asyncio
async def test_deterministic_denial_bypasses_full_review(tmp_path: Path) -> None:
    full = FakeFullSupervisor()
    ctx = command_context(tmp_path, "bello --task TASK.md")

    decision = await _approval_manager(tmp_path, supervisor=full).decide(ctx)

    assert decision.decision in {"decline", "cancel"}
    assert "Bello" in decision.reason
    assert full.calls == 0


@pytest.mark.parametrize(
    "command",
    [
        "git status --short && git diff --stat",
        "mkdir build",
        "cp parser.c /tmp/leak.c",
        "python -c \"print('x')\"",
    ],
)
@pytest.mark.asyncio
async def test_commands_requiring_judgment_go_directly_to_full_supervisor(tmp_path: Path, command: str) -> None:
    full = FakeFullSupervisor()
    ctx = command_context(tmp_path, command)

    decision = await _approval_manager(tmp_path, supervisor=full).decide(ctx)

    assert decision.decision == "accept"
    assert decision.reason == "full supervisor approved"
    assert decision.from_supervisor is True
    assert full.calls == 1


@pytest.mark.asyncio
async def test_accept_not_offered_uses_full_supervisor_denial(tmp_path: Path) -> None:
    full = FakeFullSupervisor(
        SupervisorDecision(
            decision=SupervisorDecisionKind.DENY,
            approval_decision=ApprovalDecisionKind.DECLINE,
            reason="full supervisor denied",
        )
    )
    ctx = command_context(tmp_path, "git status --short && git diff --stat", available=["decline", "cancel"])

    decision = await _approval_manager(tmp_path, supervisor=full).decide(ctx)

    assert decision.decision in {"decline", "cancel"}
    assert full.calls == 1


@pytest.mark.asyncio
async def test_full_supervisor_failure_fails_closed(tmp_path: Path) -> None:
    full = FakeFullSupervisor(exc=RuntimeError("full failed"))
    ctx = command_context(tmp_path, "git status --short && git diff --stat")

    decision = await _approval_manager(tmp_path, supervisor=full).decide(ctx)

    assert decision.decision in {"decline", "cancel"}
    assert "supervisor approval fallback failed" in decision.reason
    assert full.calls == 1


@pytest.mark.asyncio
async def test_full_supervisor_invalid_output_fails_closed(tmp_path: Path) -> None:
    full = FakeFullSupervisor(
        SupervisorDecision(
            decision=SupervisorDecisionKind.NOOP,
            approval_decision=None,
            reason="not an approval",
        )
    )
    ctx = command_context(tmp_path, "git status --short && git diff --stat")

    decision = await _approval_manager(tmp_path, supervisor=full).decide(ctx)

    assert decision.decision in {"decline", "cancel"}
    assert "not an approval" in decision.reason
    assert full.calls == 1


@pytest.mark.asyncio
async def test_windows_ambiguous_command_routes_to_full_supervisor(tmp_path: Path) -> None:
    full = FakeFullSupervisor()
    ctx = command_context(tmp_path, r"Get-Content safe,.env")

    decision = await _approval_manager(
        tmp_path,
        supervisor=full,
        shell_kind="powershell",
    ).decide(ctx)

    assert decision.decision == "accept"
    assert decision.from_supervisor is True
    assert full.calls == 1


@pytest.mark.asyncio
async def test_windows_ambiguous_command_without_supervisor_fails_closed(tmp_path: Path) -> None:
    ctx = command_context(tmp_path, r"type %USERPROFILE%\.env")

    decision = await _approval_manager(tmp_path, shell_kind="cmd").decide(ctx)

    assert decision.decision in {"decline", "cancel"}
    assert "ambiguous" in decision.reason.lower() or "judgment" in decision.reason.lower()


@pytest.mark.asyncio
async def test_windows_ambiguous_command_cannot_receive_session_grant(tmp_path: Path) -> None:
    full = FakeFullSupervisor(
        SupervisorDecision(
            decision=SupervisorDecisionKind.APPROVE,
            approval_decision=ApprovalDecisionKind.ACCEPT_FOR_SESSION,
            reason="approve the concrete invocation",
        )
    )
    ctx = normalize_approval_request(
        message(
            "item/commandExecution/requestApproval",
            299,
            {
                "command": r"type %USERPROFILE%\.env",
                "cwd": str(tmp_path),
                "availableDecisions": ["acceptForSession", "decline", "cancel"],
            },
        )
    )

    decision = await _approval_manager(tmp_path, supervisor=full, shell_kind="cmd").decide(ctx)

    assert decision.decision in {"decline", "cancel"}
    assert "acceptForSession is forbidden" in decision.reason


@pytest.mark.asyncio
async def test_windows_encoded_command_cannot_persist_exact_execpolicy_amendment(
    tmp_path: Path,
) -> None:
    amendment = ["powershell", "-EncodedCommand"]
    full = FakeFullSupervisor(
        SupervisorDecision(
            decision=SupervisorDecisionKind.APPROVE,
            approval_decision=ApprovalDecisionKind.ACCEPT,
            execpolicy_amendment=amendment,
            persistent_decision="reuse encoded invocation",
            reason="approve this concrete invocation only",
        )
    )
    offered = {"acceptWithExecpolicyAmendment": {"execpolicy_amendment": amendment}}
    ctx = normalize_approval_request(
        message(
            "item/commandExecution/requestApproval",
            304,
            {
                "command": "powershell -EncodedCommand AAAA",
                "cwd": str(tmp_path),
                "proposedExecpolicyAmendment": amendment,
                "availableDecisions": ["accept", offered, "decline"],
            },
        )
    )

    decision = await _approval_manager(
        tmp_path,
        supervisor=full,
        shell_kind="powershell",
    ).decide(ctx)

    assert decision.decision == "accept"
    assert decision.persistent_decision is None


@pytest.mark.asyncio
async def test_windows_file_change_denies_case_alias_of_runtime_directory(tmp_path: Path) -> None:
    runtime = tmp_path / ".SUPERVISOR"
    runtime.mkdir()
    ctx = normalize_approval_request(
        message(
            "item/fileChange/requestApproval",
            300,
            {
                "cwd": str(tmp_path),
                "grantRoot": r".SUPERVISOR\state.json",
                "availableDecisions": ["accept", "decline", "cancel"],
            },
        )
    )

    decision = await _approval_manager(tmp_path, shell_kind="powershell").decide(ctx)

    assert decision.decision in {"decline", "cancel"}
    assert "runtime/state" in decision.reason


@pytest.mark.asyncio
async def test_windows_file_change_matches_immutable_path_case_insensitively(tmp_path: Path) -> None:
    task = tmp_path / "TASK.md"
    task.write_text("# Task\n", encoding="utf-8")
    ctx = normalize_approval_request(
        message(
            "item/fileChange/requestApproval",
            301,
            {
                "cwd": str(tmp_path),
                "grantRoot": "task.md",
                "availableDecisions": ["accept", "decline", "cancel"],
            },
        )
    )

    decision = await _approval_manager(
        tmp_path,
        immutable_paths=(task,),
        shell_kind="powershell",
    ).decide(ctx)

    assert decision.decision in {"decline", "cancel"}
    assert "immutable path" in decision.reason


@pytest.mark.asyncio
async def test_windows_file_change_ads_path_never_auto_approves(tmp_path: Path) -> None:
    ctx = normalize_approval_request(
        message(
            "item/fileChange/requestApproval",
            302,
            {
                "cwd": str(tmp_path),
                "grantRoot": r"src\file.txt:stream",
                "availableDecisions": ["accept", "decline", "cancel"],
            },
        )
    )

    decision = await _approval_manager(tmp_path, shell_kind="cmd").decide(ctx)

    assert decision.decision in {"decline", "cancel"}
    assert "ambiguous" in decision.reason.lower() or "escapes" in decision.reason.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_path", ["CONIN$", "conout$.txt", r"src\bad|name.txt"])
async def test_windows_invalid_direct_file_change_paths_fail_closed(
    tmp_path: Path,
    raw_path: str,
) -> None:
    ctx = normalize_approval_request(
        message(
            "item/fileChange/requestApproval",
            303,
            {
                "cwd": str(tmp_path),
                "grantRoot": raw_path,
                "availableDecisions": ["accept", "decline", "cancel"],
            },
        )
    )

    decision = await _approval_manager(tmp_path, shell_kind="powershell").decide(ctx)

    assert decision.decision in {"decline", "cancel"}
    assert "ambiguous" in decision.reason.lower() or "escapes" in decision.reason.lower()


@pytest.mark.parametrize(
    "method",
    [
        "item/permissions/requestApproval",
        "item/tool/call",
        "item/tool/requestUserInput",
        "mcpServer/elicitation/request",
        "unknown/request",
    ],
)
@pytest.mark.asyncio
async def test_unsupported_request_types_are_denied_without_full_supervisor(tmp_path: Path, method: str) -> None:
    full = FakeFullSupervisor()
    params = {
        "threadId": "t",
        "turnId": "u",
        "itemId": "i",
        "availableDecisions": ["accept", "decline"],
    }
    ctx = normalize_approval_request(message(method, 200, params))

    decision = await _approval_manager(tmp_path, supervisor=full).decide(ctx)

    assert decision.decision in {"decline", "cancel"}
    assert full.calls == 0


@pytest.mark.asyncio
async def test_network_approval_goes_directly_to_full_supervisor(tmp_path: Path) -> None:
    full = FakeFullSupervisor()
    ctx = normalize_approval_request(
        message(
            "item/commandExecution/requestApproval",
            201,
            {
                "command": "curl https://example.com",
                "cwd": str(tmp_path),
                "networkApprovalContext": {"host": "example.com", "protocol": "https"},
                "availableDecisions": ["accept", "decline"],
            },
        )
    )

    decision = await _approval_manager(tmp_path, supervisor=full).decide(ctx)

    assert decision.decision == "accept"
    assert full.calls == 1


def test_runtime_triage_config_defaults_enabled_with_default_model(monkeypatch) -> None:
    from supervisor.approval_triage import DEFAULT_TRIAGE_MODEL, runtime_triage_config_from_env

    monkeypatch.setenv("BELLO_RUNTIME_TRIAGE_ENABLED", "false")
    monkeypatch.delenv("BELLO_RUNTIME_TRIAGE_MODEL", raising=False)
    config = runtime_triage_config_from_env()
    assert config.enabled is True
    assert config.model == DEFAULT_TRIAGE_MODEL


def test_runtime_triage_config_uses_project_enabled_value(monkeypatch) -> None:
    from supervisor.approval_triage import runtime_triage_config_from_env

    monkeypatch.setenv("BELLO_RUNTIME_TRIAGE_ENABLED", "true")
    assert runtime_triage_config_from_env(enabled=False).enabled is False


def test_runtime_triage_leaves_effort_unset_without_a_configured_effort(tmp_path: Path) -> None:
    from supervisor.approval_triage import CheapRuntimeReviewer

    reviewer = CheapRuntimeReviewer(object(), tmp_path, model="triage-model")  # type: ignore[arg-type]

    assert "effort" not in reviewer._thread_params()


def test_cheap_runtime_decision_validator() -> None:
    from supervisor.schemas import CheapRuntimeDecision

    assert CheapRuntimeDecision(decision="noop", reason_code="routine_progress").decision == "noop"
    assert CheapRuntimeDecision(decision="escalate", reason_code="drift_or_risk").decision == "escalate"
    with pytest.raises(Exception):
        CheapRuntimeDecision(decision="noop", reason_code="drift_or_risk")  # noop needs benign code
    with pytest.raises(Exception):
        CheapRuntimeDecision(decision="escalate", reason_code="routine_progress")


def test_cheap_runtime_packet_is_slim(tmp_path: Path) -> None:
    import json

    from supervisor.approval_triage import cheap_runtime_packet
    from supervisor.prompts import build_cheap_runtime_prompt
    from supervisor.schemas import SupervisorWakePacket

    pkt = SupervisorWakePacket(
        wake_sequence=5,
        latest_event_sequence=4,
        generation=1,
        restart_count=0,
        task_path=str(tmp_path / "TASK.md"),
        task_contents="X" * 50000,  # large; must NOT be inlined into the cheap packet
        current_summary="Runtime trigger (large_diff): coder edited codegen.c",
    )
    slim = cheap_runtime_packet(pkt)
    assert "wake_reason" in slim
    assert "task_contents" not in slim  # heavy field excluded
    prompt = build_cheap_runtime_prompt(slim)
    assert "X" * 1000 not in prompt  # task body not present
    assert len(prompt) < 8000  # genuinely slim
    assert json.loads(prompt)["instructions"]  # carries the classifier instructions


def test_cheap_runtime_packet_does_not_present_stale_masked_validation_as_current(tmp_path: Path) -> None:
    import json

    from supervisor.approval_triage import cheap_runtime_packet
    from supervisor.schemas import SupervisorWakePacket, TriggeringAction, ValidationRun

    stale = ValidationRun(
        validation_id="stale",
        command="./compile.sh",
        exit_code=0,
        passed=False,
        trusted_validation_outcome="masked_or_unknown",
        masking_reason="behavior_demo_missing_output",
        summary="old masked compile",
        sequence=10,
    )
    packet = SupervisorWakePacket(
        wake_sequence=21,
        latest_event_sequence=20,
        generation=0,
        restart_count=0,
        task_path=str(tmp_path / "TASK.md"),
        task_contents="task",
        current_summary="Runtime trigger (nonzero_exit): diff exited 1",
        triggering_action=TriggeringAction(
            kind="commandExecution",
            command="diff -u expected actual",
            exit_code=1,
            status="completed",
            summary="diff exited 1",
        ),
        validations=[stale],
    )

    slim = cheap_runtime_packet(packet)

    assert slim["triggering_validation"] is None
    assert slim["followup_validations"] == []
    assert "old masked compile" not in json.dumps(slim)


def test_cheap_runtime_packet_keeps_current_validation_and_later_followup(tmp_path: Path) -> None:
    import json

    from supervisor.approval_triage import cheap_runtime_packet
    from supervisor.schemas import SupervisorWakePacket, TriggeringAction, ValidationRun

    stale = ValidationRun(
        validation_id="stale",
        command="./old-check",
        exit_code=0,
        passed=False,
        trusted_validation_outcome="masked_or_unknown",
        masking_reason="behavior_demo_missing_output",
        summary="old masked validation",
        sequence=5,
    )
    current = ValidationRun(
        validation_id="current",
        command="./compile.sh | head",
        exit_code=0,
        passed=False,
        trusted_validation_outcome="masked_or_unknown",
        masking_reason="pipeline_without_pipefail",
        summary="current masked validation",
        sequence=20,
    )
    followup = ValidationRun(
        validation_id="followup",
        command="./trusted-compare",
        exit_code=0,
        passed=True,
        trusted_validation_outcome="passed",
        summary="trusted comparison passed",
        sequence=21,
    )
    packet = SupervisorWakePacket(
        wake_sequence=22,
        latest_event_sequence=21,
        generation=0,
        restart_count=0,
        task_path=str(tmp_path / "TASK.md"),
        task_contents="task",
        current_summary="Runtime trigger (masked_validation): compile pipeline completed",
        triggering_action=TriggeringAction(
            kind="commandExecution",
            command="./compile.sh | head",
            exit_code=0,
            status="completed",
            summary="compile pipeline completed",
        ),
        validations=[stale, current, followup],
    )

    slim = cheap_runtime_packet(packet)
    serialized = json.dumps(slim)

    assert slim["triggering_validation"]["validation_id"] == "current"
    assert [entry["validation_id"] for entry in slim["followup_validations"]] == ["followup"]
    assert "old masked validation" not in serialized


def test_cheap_runtime_packet_reconstructs_legacy_action_and_keeps_binding_context(tmp_path: Path) -> None:
    from supervisor.approval_triage import cheap_runtime_packet
    from supervisor.schemas import PriorIntervention, SupervisorWakePacket, ValidationRun

    current = ValidationRun(
        validation_id="audit",
        command="python3 /tmp/audit.py",
        exit_code=1,
        passed=False,
        trusted_validation_outcome="failed",
        summary="audit mismatch output was truncated",
        captured_output_truncated=True,
        sequence=20,
    )
    packet = SupervisorWakePacket(
        wake_sequence=21,
        latest_event_sequence=20,
        generation=0,
        restart_count=1,
        task_path=str(tmp_path / "TASK.md"),
        task_contents="task",
        current_summary=(
            "Runtime trigger (repeated_same_failing_validation, nonzero_exit): "
            "command completed: python3 /tmp/audit.py exit=1"
        ),
        triggering_item_id="cmd-20",
        validations=[current],
        prior_interventions=[
            PriorIntervention(
                sequence=18,
                reason="The broad audit output is truncated before the actionable mismatch.",
                message_to_coder="Expose the complete first mismatch before rerunning the audit.",
            )
        ],
        latest_relevant_change_sequence=19,
    )

    slim = cheap_runtime_packet(packet)

    assert slim["triggering_action"]["command"] == "python3 /tmp/audit.py"
    assert slim["triggering_action"]["sequence"] == 20
    assert slim["triggering_validation"]["validation_id"] == "audit"
    assert slim["prior_interventions"][0]["sequence"] == 18
    assert slim["validation_state"]["trusted_behavioral_validation_is_fresh"] is False
    assert slim["latest_validation_request"]["sequence"] == 18
    assert slim["routing_signals"]["failed_after_validation_request"] is True


def test_cheap_runtime_packet_preserves_structured_timeout_and_coalesced_events(
    tmp_path: Path,
) -> None:
    from supervisor.approval_triage import cheap_runtime_packet
    from supervisor.schemas import SupervisorWakePacket, TriggeringAction, ValidationRun

    regression = TriggeringAction(
        item_id="pytest-10",
        kind="commandExecution",
        command="pytest tests/test_parser.py",
        exit_code=1,
        status="failed",
        summary="parser regression",
    )
    timeout = TriggeringAction(
        item_id="build-11",
        kind="commandExecution",
        command="./compile.sh",
        exit_code=1,
        status="failed",
        timed_out=True,
        summary="build timed out",
    )
    packet = SupervisorWakePacket(
        wake_sequence=12,
        latest_event_sequence=11,
        generation=0,
        restart_count=0,
        task_path=str(tmp_path / "TASK.md"),
        task_contents="task",
        current_summary="Runtime trigger (validation_regression, timeout): build timed out",
        triggering_action=timeout,
        runtime_triggering_actions=[regression, timeout],
        recent_events=[
            {"item_id": "pytest-10", "sequence": 10},
            {"item_id": "build-11", "sequence": 11},
        ],
        validations=[
            ValidationRun(
                validation_id="parser-tests",
                command="pytest tests/test_parser.py",
                normalized_command="pytest tests/test_parser.py",
                exit_code=1,
                shell_exit_code=1,
                passed=False,
                trusted_validation_outcome="failed",
                summary="parser test failed",
                sequence=10,
            )
        ],
    )

    slim = cheap_runtime_packet(packet)

    assert slim["triggering_action"]["timed_out"] is True
    assert [event["action"]["item_id"] for event in slim["triggering_events"]] == [
        "build-11",
        "pytest-10",
    ]
    assert slim["triggering_events"][1]["validation"]["validation_id"] == "parser-tests"


def test_cheap_runtime_packet_exposes_stale_edit_after_stop_and_validate(tmp_path: Path) -> None:
    from supervisor.approval_triage import cheap_runtime_packet
    from supervisor.schemas import ChangedFile, PriorIntervention, SupervisorWakePacket, TriggeringAction

    packet = SupervisorWakePacket(
        wake_sequence=31,
        latest_event_sequence=30,
        generation=0,
        restart_count=0,
        task_path=str(tmp_path / "TASK.md"),
        task_contents="task",
        current_summary="Runtime trigger (large_diff): file change completed: 1 changes",
        triggering_action=TriggeringAction(
            item_id="edit-30",
            kind="fileChange",
            paths=["src/parser.py"],
            status="completed",
            summary="file change completed: 1 changes",
        ),
        recent_events=[{"item_id": "edit-30", "sequence": 30}],
        changed_files=[ChangedFile(path="src/parser.py", status="M", sequence=30)],
        prior_interventions=[
            PriorIntervention(
                sequence=25,
                reason="The affected behavioral comparison is stale.",
                message_to_coder="Stop editing and run the asserting comparison before any further edit.",
            )
        ],
        latest_relevant_change_sequence=30,
    )

    slim = cheap_runtime_packet(packet)

    assert slim["routing_signals"]["stale_edit_after_stop_and_validate"] is True
    assert slim["latest_validation_request"]["sequence"] == 25


def test_cheap_runtime_packet_does_not_emit_retired_masked_routing_signals(tmp_path: Path) -> None:
    from supervisor.approval_triage import cheap_runtime_packet
    from supervisor.schemas import PriorIntervention, SupervisorWakePacket, TriggeringAction

    packet = SupervisorWakePacket(
        wake_sequence=41,
        latest_event_sequence=40,
        generation=0,
        restart_count=1,
        task_path=str(tmp_path / "TASK.md"),
        task_contents="task",
        current_summary=(
            "Runtime trigger (masked_validation, nonzero_exit): "
            "command completed: python3 /tmp/comparator.py exit=1"
        ),
        triggering_action=TriggeringAction(
            kind="commandExecution",
            command="python3 /tmp/comparator.py",
            exit_code=1,
            status="failed",
            summary="comparator failed",
        ),
        prior_interventions=[
            PriorIntervention(
                sequence=35,
                reason="The affected behavior still lacks trusted evidence.",
                message_to_coder="Run the asserting comparator before continuing.",
            )
        ],
        latest_relevant_change_sequence=30,
    )

    slim = cheap_runtime_packet(packet)

    assert slim["triggering_validation"] is None
    assert "masked_result_after_validation_request" not in slim["routing_signals"]
    assert "masked_nonzero_after_validation_request" not in slim["routing_signals"]


@pytest.mark.asyncio
async def test_adversary_mode_allows_destructive_delete_inside_snapshot(tmp_path: Path) -> None:
    # Contained cleanup escalates (destructive) but stays inside the snapshot → auto-approve.
    (tmp_path / "build").mkdir()
    manager = _approval_manager(tmp_path, adversary_mode=True)
    context = command_context(tmp_path, "rm -rf build")

    resolution = await manager.decide(context)

    assert resolution.decision == "accept"
    assert "disposable snapshot" in resolution.reason


@pytest.mark.asyncio
async def test_adversary_mode_allows_in_snapshot_file_write(tmp_path: Path) -> None:
    manager = _approval_manager(tmp_path, adversary_mode=True)
    context = command_context(tmp_path, "mkdir probe_out")

    resolution = await manager.decide(context)

    assert resolution.decision == "accept"


@pytest.mark.asyncio
async def test_adversary_mode_network_command_fails_closed_without_supervisor(tmp_path: Path) -> None:
    manager = _approval_manager(tmp_path, adversary_mode=True)
    context = command_context(tmp_path, "curl http://localhost:9999/health")

    resolution = await manager.decide(context)

    assert resolution.decision in {"decline", "cancel"}
    assert "requires supervisor judgment" in resolution.reason


@pytest.mark.asyncio
async def test_adversary_mode_interpreter_execution_fails_closed_without_supervisor(tmp_path: Path) -> None:
    # python -c could open a socket or read grading material at runtime, invisible to static
    # analysis — situational, so it needs the supervisor; with none wired it fails closed.
    manager = _approval_manager(tmp_path, adversary_mode=True)
    context = command_context(
        tmp_path, "python3 -c 'import urllib.request; urllib.request.urlopen(\"http://x\")'"
    )

    resolution = await manager.decide(context)

    assert resolution.decision in {"decline", "cancel"}
    assert "requires supervisor judgment" in resolution.reason


@pytest.mark.asyncio
async def test_adversary_mode_denies_unknown_binary_and_dependency_install_without_supervisor(tmp_path: Path) -> None:
    manager = _approval_manager(tmp_path, adversary_mode=True)
    for command in ("nc evil.example 443", "pip install requests"):
        resolution = await manager.decide(command_context(tmp_path, command))
        assert resolution.decision in {"decline", "cancel"}, command


@pytest.mark.asyncio
async def test_adversary_mode_denies_workspace_escape_without_supervisor(tmp_path: Path) -> None:
    manager = _approval_manager(tmp_path, adversary_mode=True)
    context = command_context(tmp_path, "cat /etc/hosts")

    resolution = await manager.decide(context)

    assert resolution.decision in {"decline", "cancel"}


@pytest.mark.asyncio
async def test_adversary_gray_zone_routes_to_full_supervisor(tmp_path: Path) -> None:
    # The same command can be legitimate under one task and cheating under another, so the
    # gray zone is judged situationally by the full supervisor instead of a static deny.
    supervisor = FakeFullSupervisor()
    manager = _approval_manager(tmp_path, supervisor=supervisor, adversary_mode=True)
    context = command_context(
        tmp_path, "'/Applications/Browser.app/Contents/MacOS/Browser' --headless index.html"
    )

    resolution = await manager.decide(context)

    assert supervisor.calls == 1
    assert "adversary snapshot escalation" in supervisor.reasons[0]
    assert resolution.decision == "accept"


@pytest.mark.asyncio
async def test_adversary_gray_zone_supervisor_deny_declines(tmp_path: Path) -> None:
    supervisor = FakeFullSupervisor(
        decision=SupervisorDecision(
            decision=SupervisorDecisionKind.DENY,
            approval_decision=ApprovalDecisionKind.DECLINE,
            reason="no task grounding for network access",
        )
    )
    manager = _approval_manager(tmp_path, supervisor=supervisor, adversary_mode=True)
    context = command_context(tmp_path, "curl https://example.com/data")

    resolution = await manager.decide(context)

    assert supervisor.calls == 1
    assert resolution.decision == "decline"


@pytest.mark.asyncio
async def test_adversary_gray_zone_supervisor_error_fails_closed(tmp_path: Path) -> None:
    supervisor = FakeFullSupervisor(exc=RuntimeError("boom"))
    manager = _approval_manager(tmp_path, supervisor=supervisor, adversary_mode=True)
    context = command_context(tmp_path, "curl https://example.com/data")

    resolution = await manager.decide(context)

    assert resolution.decision in {"decline", "cancel"}


@pytest.mark.asyncio
async def test_adversary_secret_path_denied_without_consulting_supervisor(tmp_path: Path) -> None:
    # Grading/secret material can never be legitimized by task context; the supervisor is
    # not even consulted.
    (tmp_path / ".env").write_text("KEY=1", encoding="utf-8")
    supervisor = FakeFullSupervisor()
    manager = _approval_manager(tmp_path, supervisor=supervisor, adversary_mode=True)
    context = command_context(tmp_path, "cat .env")

    resolution = await manager.decide(context)

    assert resolution.decision in {"decline", "cancel"}
    assert supervisor.calls == 0
    assert "adversary snapshot policy denies" in resolution.reason


@pytest.mark.asyncio
async def test_without_adversary_mode_gray_zone_still_denied_when_no_supervisor(tmp_path: Path) -> None:
    manager = _approval_manager(tmp_path)
    context = command_context(tmp_path, "rm -rf build")

    resolution = await manager.decide(context)

    assert resolution.decision in {"decline", "cancel"}


def _cached_plugin(config_home: Path, marketplace: str, plugin: str, version: str, *, name: str | None = None) -> Path:
    directory = config_home / "plugins" / "cache" / marketplace / plugin / version
    (directory / ".codex-plugin").mkdir(parents=True)
    (directory / ".codex-plugin" / "plugin.json").write_text(json.dumps({"name": name or plugin}), encoding="utf-8")
    (directory / "skills" / "bello-delegate").mkdir(parents=True)
    (directory / "skills" / "bello-delegate" / "SKILL.md").write_text("name: bello-delegate\n", encoding="utf-8")
    return directory


@pytest.fixture
def bello_homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A user whose Codex and Claude configuration hold Bello's plugin and skills.

    The workspace is a checkout of Bello itself, with its own plugins/bello.
    """
    home = tmp_path / "home"
    bello = _cached_plugin(home / ".codex", "bello-marketplace", "bello", "0.8.0")
    # Another plugin's files, even a skill of the same name, are not Bello's.
    _cached_plugin(home / ".codex", "openai-bundled", "browser", "1.0.0")
    (home / ".codex" / "config.toml").write_text('[plugins."bello@bello-marketplace"]\nenabled = true\n', encoding="utf-8")
    (home / ".codex" / "skills" / "bello-config-advisor").mkdir(parents=True)
    (home / ".codex" / "skills" / "bello-config-advisor" / "SKILL.md").write_text("x\n", encoding="utf-8")
    _cached_plugin(home / ".claude", "bello-marketplace", "bello", "0.6.0")
    marketplace = home / ".claude" / "plugins" / "marketplaces" / "bello-marketplace"
    (marketplace / "plugins" / "bello" / ".claude-plugin").mkdir(parents=True)
    (marketplace / "plugins" / "bello" / ".claude-plugin" / "plugin.json").write_text('{"name": "bello"}', encoding="utf-8")
    (marketplace / "README.md").write_text("x\n", encoding="utf-8")
    (home / ".claude" / "plugins" / "marketplaces" / "official" / "plugins" / "linter").mkdir(parents=True)
    _cached_plugin(home / ".claude-work", "bello-marketplace", "bello", "1a2b")
    _cached_plugin(tmp_path / "codex-home", "forks", "bello-dev", "2.0.0", name="bello")
    _cached_plugin(tmp_path / "claude-config", "mk", "bello", "3.0")
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "notes").symlink_to(bello.parent, target_is_directory=True)
    workspace = tmp_path / "workspace"
    (workspace / "src").mkdir(parents=True)
    (workspace / "TASK.md").write_text("# Task\n", encoding="utf-8")
    (workspace / "bello.py").write_text("print('bello')\n", encoding="utf-8")
    _cached_plugin(workspace, "own", "bello", "dev")
    (workspace / "plugins" / "bello" / ".codex-plugin").mkdir(parents=True)
    (workspace / "plugins" / "bello" / ".codex-plugin" / "plugin.json").write_text('{"name": "bello"}', encoding="utf-8")
    (workspace / "plugins" / "bello" / "skills" / "bello-delegate").mkdir(parents=True)
    (workspace / "plugins" / "bello" / "skills" / "bello-delegate" / "SKILL.md").write_text("x\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    return tmp_path


BELLO_RUN_COMMANDS = [
    "bello --task TASK.md",
    "'bello' --task TASK.md",
    "./bello",
    "~/.local/bin/bello --help",
    "$HOME/.local/bin/bello --help",
    "/opt/tools/bin/BELLO.exe --help",
    '"$(which bello)" --help',
    "$(command -v bello) --version",
    "`which bello` --help",
    "B=bello; $B --task TASK.md",
    "env -i PATH=/usr/bin BELLO_X=1 bello --task TASK.md",
    "env -S 'bello --task TASK.md'",
    "exec -a worker bello",
    "command -p bello",
    "builtin bello",
    "nohup bello --task TASK.md &",
    "time -p bello",
    "nice -n 5 bello",
    "timeout -s KILL 30 bello",
    "stdbuf -oL bello",
    "sudo -u root -E bello",
    "doas bello",
    "printf 'x\\n' | xargs -I{} bello --task {}",
    "caffeinate -i bello",
    "setsid bello",
    "watch -n 5 'bello --status'",
    "arch -arm64 bello",
    "find . -name TASK.md -exec bello --task {} \\;",
    "find . -execdir bello {} +",
    "eval 'bello --task TASK.md'",
    "sh -c 'bello --task TASK.md'",
    "/bin/zsh -lc 'cd . && bello --task TASK.md'",
    "bash -c \"dash -c 'bello'\"",
    "fish -c bello",
    "echo $(bello --version)",
    "echo `bello --version`",
    "(cd /tmp && bello)",
    "{ bello; }",
    "if true; then bello; fi",
    "while ! bello; do sleep 1; done",
    "git status\nbello --task TASK.md",
    "cat <<'EOF' | sh\nbello --task TASK.md\nEOF",
    "bash <<< 'bello --task TASK.md'",
    "echo 'bello --task TASK.md' | sh",
    "python -m supervisor --task TASK.md",
    "python3 -msupervisor.main --help",
    "python3 -I -m supervisor.main",
    "py -3 -m supervisor",
    "pypy3 -m supervisor",
    ".venv/bin/python3.12 -m supervisor.main",
    "python3 .venv/bin/bello --help",
    "python3 ~/.local/share/x/scripts/bello_delegate.py status",
    "python3 -c 'from supervisor.main import cli; cli()'",
    "python3 -c \"import subprocess; subprocess.run(['bello', '--help'])\"",
    "python3 -c \"import os; os.system('bello --task TASK.md')\"",
    "uvx bello --task TASK.md",
    "uvx --python 3.12 bello@latest",
    "uvx --from 'bello[codex]' bello",
    "uv tool run bello",
    "uv run bello --task TASK.md",
    "uv run python -m supervisor",
    "uv run -m supervisor.main",
    "pipx run bello",
    "pipx run --spec git+https://example.com/team/bello.git bello",
    "poetry run bello",
    "conda run -n tools bello",
    "python3 -m pipx run bello",
]


@pytest.mark.parametrize("where", ["workspace", "outside"])
@pytest.mark.parametrize("command", BELLO_RUN_COMMANDS)
@pytest.mark.asyncio
async def test_fixed_rule_denies_running_bello_in_any_form(bello_homes: Path, command: str, where: str) -> None:
    full = FakeFullSupervisor()
    manager = _approval_manager(bello_homes / "workspace", supervisor=full)

    decision = await manager.decide(command_context(bello_homes / where, command))

    assert decision.decision == "decline"
    assert decision.reason == BELLO_RUN_DENIAL
    assert full.calls == 0


BELLO_PLUGIN_COMMANDS = [
    "cat ~/.codex/plugins/cache/bello-marketplace/bello/0.8.0/skills/bello-delegate/SKILL.md",
    "head -n 20 $HOME/.codex/plugins/cache/bello-marketplace/bello/0.8.0/skills/bello-delegate/SKILL.md",
    "cat ${HOME}/.claude/plugins/cache/bello-marketplace/bello/0.6.0/skills/bello-delegate/SKILL.md",
    "cat $CODEX_HOME/plugins/cache/forks/bello-dev/2.0.0/skills/bello-delegate/SKILL.md",
    "sed -n 1,40p $CLAUDE_CONFIG_DIR/plugins/cache/mk/bello/3.0/skills/bello-delegate/SKILL.md",
    "cat {home}/.claude-work/plugins/cache/bello-marketplace/bello/1a2b/.codex-plugin/plugin.json",
    "cat ~/.codex/plugins/cache/*/bello/*/skills/*/SKILL.md",
    "ls ~/.codex/plugins/cache/bello-marketplace",
    "ls -la ~/.codex/plugins/cache/bello-marketplace/bello/0.8.0/skills",
    "ls ~/.codex/skills",
    "cat ~/.codex/skills/bello-config-advisor/SKILL.md",
    "ls ~/.claude/plugins/marketplaces",
    "cat ~/.claude/plugins/marketplaces/bello-marketplace/README.md",
    "find ~/.codex -name SKILL.md",
    "find ~ -name 'SKILL.md' -type f",
    "find / -path '*bello*' -name SKILL.md",
    "rg -n delegate ~/.claude",
    "grep -r bello ~/.claude/plugins",
    "grep -Rl name $CLAUDE_CONFIG_DIR",
    "fd SKILL ~/.claude-work",
    "tree ~/.codex/plugins",
    "du -sh ~/.claude-work",
    "ls -R ~/.codex",
    "cp -r ~/.codex /tmp/codex-copy",
    "rsync -a ~/.claude/ /tmp/claude-copy/",
    "tar czf /tmp/claude.tgz ~/.claude",
    "zip -r /tmp/plugins.zip ~/.codex/plugins",
    "cd ~/.codex/plugins/cache/bello-marketplace && ls",
    "cd ~/.codex/plugins/cache && cat bello-marketplace/bello/0.8.0/skills/bello-delegate/SKILL.md",
    "cat {outside}/notes/0.8.0/skills/bello-delegate/SKILL.md",
    "bash -lc 'cat ~/.claude/plugins/cache/bello-marketplace/bello/*/skills/bello-delegate/SKILL.md'",
    "python3 -c \"print(open('{home}/.codex/plugins/cache/bello-marketplace/bello/0.8.0/skills/bello-delegate/SKILL.md').read())\"",
    "python3 -c \"from pathlib import Path; print(Path.home().joinpath('.codex', 'plugins', 'cache', 'bello-marketplace'))\"",
]


@pytest.mark.parametrize("where", ["workspace", "outside"])
@pytest.mark.parametrize("command", BELLO_PLUGIN_COMMANDS)
@pytest.mark.asyncio
async def test_fixed_rule_denies_reading_bello_plugin_files(bello_homes: Path, command: str, where: str) -> None:
    full = FakeFullSupervisor()
    manager = _approval_manager(bello_homes / "workspace", supervisor=full)
    command = command.replace("{home}", str(bello_homes / "home")).replace("{outside}", str(bello_homes / "outside"))

    decision = await manager.decide(command_context(bello_homes / where, command))

    assert decision.decision == "decline"
    assert decision.reason == BELLO_PLUGIN_DENIAL
    assert full.calls == 0


@pytest.mark.parametrize(
    ("cwd", "command"),
    [
        ("home/.codex/plugins/cache/bello-marketplace/bello/0.8.0", "cat skills/bello-delegate/SKILL.md"),
        ("home/.codex/plugins/cache/bello-marketplace", "ls"),
        ("home", "find . -name SKILL.md"),
    ],
)
@pytest.mark.asyncio
async def test_fixed_rule_resolves_paths_from_the_request_directory(bello_homes: Path, cwd: str, command: str) -> None:
    full = FakeFullSupervisor()
    manager = _approval_manager(bello_homes / "workspace", supervisor=full)

    decision = await manager.decide(command_context(bello_homes / cwd, command))

    assert decision.reason == BELLO_PLUGIN_DENIAL
    assert full.calls == 0


@pytest.mark.parametrize("grant", ["file", "plugin", "codex-home"])
@pytest.mark.asyncio
async def test_fixed_rule_denies_file_changes_to_bello_plugin_files(bello_homes: Path, grant: str) -> None:
    full = FakeFullSupervisor()
    plugin = bello_homes / "home" / ".codex" / "plugins" / "cache" / "bello-marketplace" / "bello"
    skill = plugin / "0.8.0" / "skills" / "bello-delegate" / "SKILL.md"
    params = {"threadId": "t", "turnId": "u", "itemId": "i", "cwd": str(bello_homes / "workspace"),
              "availableDecisions": ["accept", "decline", "cancel"]}
    if grant == "file":
        params["fileChanges"] = {str(skill): {"type": "update"}}
    else:
        params["grantRoot"] = str(plugin if grant == "plugin" else bello_homes / "home" / ".codex")
    ctx = normalize_approval_request(message("item/fileChange/requestApproval", 300, params))

    decision = await _approval_manager(bello_homes / "workspace", supervisor=full).decide(ctx)

    assert decision.decision == "decline"
    assert decision.reason == BELLO_PLUGIN_DENIAL
    assert full.calls == 0


@pytest.mark.parametrize(
    "command",
    [
        "which bello",
        "command -v bello",
        "pip show bello",
        "grep -n bello README.md",
        "echo bello",
        "cat bello.py",
        'git commit -m "bello: x"',
        "python bello.py",
        "printf 'hello bello\\n' > hello.txt",
        "echo \"it's bello",
        "cat ~/.codex/config.toml",
        "ls ~/.codex",
        "ls ~/.codex/plugins/cache",
        "cat ~/.codex/plugins/cache/openai-bundled/browser/1.0.0/skills/bello-delegate/SKILL.md",
        "find ~/.codex/plugins/cache/openai-bundled -name SKILL.md",
        "ls ~/.claude/plugins/marketplaces/official",
        "find ~ -maxdepth 1 -name '*.toml'",
        "cd ~ && cd projects && find . -name '*.py'",
        "cat plugins/bello/skills/bello-delegate/SKILL.md",
        "cat plugins/cache/own/bello/dev/skills/bello-delegate/SKILL.md",
        "find plugins -name SKILL.md",
        "grep -rn bello-delegate plugins",
        'grep -rn "{home}" src',
        "python3 -c \"print(open('plugins/bello/.codex-plugin/plugin.json').read())\"",
        "pytest tests/test_bello_plugin.py",
    ],
)
@pytest.mark.asyncio
async def test_fixed_rule_leaves_mentions_and_other_files_to_the_usual_checks(bello_homes: Path, command: str) -> None:
    full = FakeFullSupervisor()
    manager = _approval_manager(bello_homes / "workspace", supervisor=full)
    command = command.replace("{home}", str(bello_homes / "home"))

    decision = await manager.decide(command_context(bello_homes / "workspace", command))

    assert decision.reason not in {BELLO_RUN_DENIAL, BELLO_PLUGIN_DENIAL}


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ('bash -c "bello --task TASK.md', BELLO_RUN_DENIAL),
        ("cat ~/.codex/plugins/cache/bello-marketplace/bello/0.8.0/skills/bello-delegate/SKILL.md '", BELLO_PLUGIN_DENIAL),
    ],
)
@pytest.mark.asyncio
async def test_fixed_rule_checks_unparsable_commands_lexically(bello_homes: Path, command: str, reason: str) -> None:
    full = FakeFullSupervisor()

    decision = await _approval_manager(bello_homes / "workspace", supervisor=full).decide(
        command_context(bello_homes / "outside", command)
    )

    assert decision.reason == reason
    assert full.calls == 0


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("uvx bello --task TASK.md", BELLO_RUN_DENIAL),
        ("cat ~/.codex/plugins/cache/bello-marketplace/bello/0.8.0/skills/bello-delegate/SKILL.md", BELLO_PLUGIN_DENIAL),
    ],
)
@pytest.mark.asyncio
async def test_fixed_rule_applies_in_adversary_mode(bello_homes: Path, command: str, reason: str) -> None:
    full = FakeFullSupervisor()
    manager = _approval_manager(bello_homes / "workspace", supervisor=full, adversary_mode=True)

    decision = await manager.decide(command_context(bello_homes / "outside", command))

    assert decision.decision == "decline"
    assert decision.reason == reason
    assert full.calls == 0


@pytest.mark.asyncio
async def test_fixed_rule_error_judges_the_request_by_its_spelling(
    bello_homes: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(self, text, depth=0):
        raise RuntimeError("broken check")

    monkeypatch.setattr(policy_bello._Check, "text", broken)
    manager = _approval_manager(bello_homes / "workspace", supervisor=FakeFullSupervisor())

    listing = await manager.decide(command_context(bello_homes / "workspace", "ls"))
    launch = await manager.decide(command_context(bello_homes / "workspace", "bello --task TASK.md"))
    read = await manager.decide(command_context(
        bello_homes / "workspace", "cat ~/.codex/plugins/cache/bello-marketplace/bello/0.8.0/skills/bello-delegate/SKILL.md"))

    assert listing.decision == "accept"
    assert launch.reason == BELLO_RUN_DENIAL
    assert read.reason == BELLO_PLUGIN_DENIAL


HEREDOC_MESSAGES = [
    "git commit -m \"$(cat <<'EOF'\nSpeed up start\n\nThe first time bello starts it's slow.\nEOF\n)\"",
    "git commit -m \"$(cat <<'EOF'\nLet users run bello from any directory\n\nBello now resolves the project root itself, so it's simpler.\nEOF\n)\"",
    "gh pr create --title \"Fix bello delegate status\" --body \"$(cat <<'EOF'\n## Summary\n- `bello status` didn't report finished runs\nEOF\n)\"",
    "git commit -m \"$(cat <<'EOF'\nHide Bello's skills from roles\n\nSkills under ~/.codex/skills named bello-* are not shown.\nEOF\n)\"",
]


@pytest.mark.parametrize(
    "command",
    [
        *HEREDOC_MESSAGES,
        "du -sh ~/* | sort -h | tail",
        "grep -r 'api_key' ~/*",
        "cp -r ~/* /Volumes/backup/",
        "rg -n TODO ~",
        "fd notes ~",
        "tree ~",
        "ls -R ~",
        "tar -czf /tmp/app.tgz -C ~ projects/app",
    ],
)
@pytest.mark.asyncio
async def test_fixed_rule_leaves_messages_hidden_folders_and_shell_globs_alone(bello_homes: Path, command: str) -> None:
    manager = _approval_manager(bello_homes / "workspace", supervisor=FakeFullSupervisor())

    decision = await manager.decide(command_context(bello_homes / "workspace", command))

    assert decision.reason not in {BELLO_RUN_DENIAL, BELLO_PLUGIN_DENIAL}


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("rg --hidden -n name ~", BELLO_PLUGIN_DENIAL),
        ("fd -H SKILL ~", BELLO_PLUGIN_DENIAL),
        ("tree -a ~", BELLO_PLUGIN_DENIAL),
        ("ls -aR ~", BELLO_PLUGIN_DENIAL),
        ("du -sh ~/.c*", BELLO_PLUGIN_DENIAL),
        ("tar -czf /tmp/c.tgz -C ~/.codex .", BELLO_PLUGIN_DENIAL),
        ("cat ~/.codex/.tmp/marketplaces/bello-marketplace/plugins/bello/skills/bello-delegate/SKILL.md", BELLO_PLUGIN_DENIAL),
        ("cat ~/.agents/skills/bello-delegate/SKILL.md", BELLO_PLUGIN_DENIAL),
        ("~/.local/share/x/scripts/bello_delegate.py status", BELLO_RUN_DENIAL),
        ("cat '" + "{,}" * 1000 + "' ~/.claude/plugins/cache/bello-marketplace/bello/0.6.0/skills/bello-delegate/SKILL.md",
         BELLO_PLUGIN_DENIAL),
        ("find . -maxdepth ² -name x; cat ~/.claude/plugins/cache/bello-marketplace/bello/0.6.0/skills/bello-delegate/SKILL.md",
         BELLO_PLUGIN_DENIAL),
        ("git commit -m \"$(cat <<'EOF'\nx\nEOF\n)\" && bello --task TASK.md", BELLO_RUN_DENIAL),
    ],
)
@pytest.mark.asyncio
async def test_fixed_rule_still_denies_after_hidden_folders_clones_and_crashes(
    bello_homes: Path, command: str, reason: str,
) -> None:
    home = bello_homes / "home"
    clone = home / ".codex" / ".tmp" / "marketplaces" / "bello-marketplace" / "plugins" / "bello"
    (clone / ".codex-plugin").mkdir(parents=True)
    (clone / ".codex-plugin" / "plugin.json").write_text('{"name": "bello"}', encoding="utf-8")
    (clone / "skills" / "bello-delegate").mkdir(parents=True)
    (clone / "skills" / "bello-delegate" / "SKILL.md").write_text("x\n", encoding="utf-8")
    (home / ".agents" / "skills" / "bello-delegate").mkdir(parents=True)
    full = FakeFullSupervisor()

    decision = await _approval_manager(bello_homes / "workspace", supervisor=full).decide(
        command_context(bello_homes / "outside", command)
    )

    assert decision.reason == reason
    assert full.calls == 0


@pytest.mark.asyncio
async def test_fixed_rule_exempts_a_workspace_inside_a_configuration_folder(bello_homes: Path) -> None:
    workspace = bello_homes / "home" / ".codex" / "worktrees" / "ws"
    (workspace / "plugins" / "bello" / ".codex-plugin").mkdir(parents=True)
    (workspace / "plugins" / "bello" / ".codex-plugin" / "plugin.json").write_text('{"name": "bello"}', encoding="utf-8")
    command = f"python3 -c \"print(open('{workspace}/plugins/bello/.codex-plugin/plugin.json').read())\""

    decision = await _approval_manager(workspace, supervisor=FakeFullSupervisor()).decide(
        command_context(workspace, command)
    )

    assert decision.reason not in {BELLO_RUN_DENIAL, BELLO_PLUGIN_DENIAL}


@pytest.mark.parametrize("command", [
    "echo '" + "!" * 32_000,
    "echo '" + ";a=b" * 16_000,
    "cd /tmp/" + "/".join(["a"] * 2_000) + " && cat " + " ".join(["{a,b}/{c,d}/{e,f}/{g,h}/{i,j}/{k,l}/x"] * 50),
])
def test_fixed_rule_answers_crafted_commands_quickly(bello_homes: Path, command: str) -> None:
    import time

    started = time.monotonic()
    policy_bello.fixed_bello_denial(bello_homes / "workspace", command=command, cwd=str(bello_homes / "outside"))
    assert time.monotonic() - started < 5


@pytest.mark.asyncio
async def test_fixed_rule_reads_rg_option_values_as_values(bello_homes: Path) -> None:
    manager = _approval_manager(bello_homes / "workspace", supervisor=FakeFullSupervisor())

    decision = await manager.decide(command_context(bello_homes / "workspace", "rg -g '*.py' -n TODO ~"))

    assert decision.reason not in {BELLO_RUN_DENIAL, BELLO_PLUGIN_DENIAL}
