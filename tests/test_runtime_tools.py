from __future__ import annotations

import asyncio
import difflib
import json
import random
import time

import pytest

from supervisor.runtime.journal import RuntimeJournal
from supervisor.runtime.sandbox import SandboxResult
from supervisor.runtime.tools import ToolHost, ToolScope
from supervisor.runtime.output_budget import budget_command_output
from supervisor.runtime.file_worker import frame_response

_NONCE = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setattr("supervisor.runtime.tools.secrets.token_hex", lambda size: _NONCE)
    root = tmp_path / "workspace"
    root.mkdir()
    journal = RuntimeJournal(tmp_path / "state")
    scopes, approvals, executions, events = {}, [], [], []
    scopes[("thread", "turn")] = ToolScope(root, "workspace-write")

    class Runner:
        def __init__(self, policy):
            self.policy = policy

        async def run(self, command, cwd, timeout, on_output=None, *, cancel_event=None):
            executions.append((self.policy, command, cwd))
            if "file_worker.py" in command:
                return SandboxResult(frame_response(_NONCE, "write_file",
                                     {"path": str(root / "a.txt"), "bytes_written": 1}), 0, .01)
            if on_output:
                await on_output("ok\n")
            return SandboxResult("ok\n", 0, .01)

    async def approve(method, params):
        approvals.append((method, params))
        return params["command"] == "approved-command"

    async def emit(message):
        events.append(message)

    async def delegate(*_args):
        raise AssertionError("unexpected delegation")

    tools = ToolHost(journal, lambda thread, turn: scopes[(thread, turn)], approve, emit, delegate, runner_factory=Runner)
    yield tools, root, scopes, approvals, executions, events
    journal.close()


async def call(host, name="exec_command", arguments=None, call_id="call"):
    return await host[0].call({"threadId": "thread", "turnId": "turn", "callId": call_id,
                               "name": name, "arguments": arguments or {"command": "python tests.py"}})


@pytest.mark.asyncio
async def test_normal_commands_remain_contained_without_new_approval_round_trip(host):
    result = await call(host)
    assert not result["isError"]
    assert host[3] == []
    assert host[4][0][0].mode == "workspace-write"
    assert [event["method"] for event in host[5]] == [
        "item/started", "item/commandExecution/outputDelta", "item/completed"]


@pytest.mark.asyncio
async def test_review_scratch_is_passed_to_every_command(host):
    scratch = host[1] / ".cache" / "review"
    scratch.mkdir(parents=True)
    host[2][("thread", "turn")] = ToolScope(host[1], "workspace-write", temp_root=scratch)
    await call(host, call_id="first")
    await call(host, call_id="second")
    assert [execution[0].temp_root for execution in host[4]] == [scratch.resolve()] * 2


@pytest.mark.asyncio
async def test_provider_call_id_can_repeat_in_another_turn_without_replaying_first(host):
    first = await call(host, call_id="provider-local-id")
    assert await call(host, call_id="provider-local-id") == first
    host[2][("thread", "next-turn")] = host[2][("thread", "turn")]
    await host[0].call({"threadId": "thread", "turnId": "next-turn", "callId": "provider-local-id",
                       "name": "exec_command", "arguments": {"command": "a different legitimate command"}})
    assert len(host[4]) == 2
    starts = [event["params"]["itemId"] for event in host[5] if event["method"] == "item/started"]
    assert len(set(starts)) == 2


@pytest.mark.asyncio
async def test_never_policy_allows_contained_review_commands_but_never_escalates(host):
    host[2][("thread", "turn")] = ToolScope(host[1], "read-only", approval_policy="never")
    await call(host)
    denied = await call(host, arguments={"command": "approved-command", "sandbox_permissions": "require_escalated"}, call_id="escape")
    assert denied["isError"]
    assert host[3] == []
    assert len(host[4]) == 1
    assert host[4][0][0].mode == "read-only"


@pytest.mark.asyncio
async def test_escalation_needs_exact_approval_and_does_not_change_later_scope(host):
    denied = await call(host, arguments={"command": "denied-command", "sandbox_permissions": "require_escalated"})
    assert denied["isError"]
    assert not host[4]
    accepted = await call(host, arguments={"command": "approved-command", "sandbox_permissions": "require_escalated"}, call_id="approved")
    assert not accepted["isError"]
    await call(host, call_id="ordinary")
    assert [run[0].mode for run in host[4]] == ["danger-full-access", "workspace-write"]
    assert host[2][("thread", "turn")].mode == "workspace-write"


@pytest.mark.asyncio
async def test_approval_denial_explains_no_session_or_output_without_executing(host):
    result = await call(host, arguments={"command": "denied-command > reply.json",
                                        "sandbox_permissions": "require_escalated"})
    assert result["isError"]
    text = result["content"][0]["text"]
    assert text.startswith("Bello denied this action. No command was executed.")
    assert "created no command session or output files" in text
    assert "Do not poll it" in text
    assert "Do not retry unchanged or reroute outputs to bypass the denial" in text
    assert "sessionId" not in result["details"]
    assert not host[4]
    assert not (host[1] / "reply.json").exists()
    assert len(host[3]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["read_file", "write_file", "exec_command"])
async def test_outside_scope_error_identifies_workspace_and_remediation_without_rejected_path(host, name):
    outside = host[1].parent / "original-project" / "generated.txt"
    args = ({"command": "approved-command", "cwd": str(outside.parent),
             "sandbox_permissions": "require_escalated"} if name == "exec_command" else
            {"path": str(outside), **({"content": "neutral"} if name == "write_file" else {})})
    result = await call(host, name, args)
    text = result["content"][0]["text"]
    assert result["isError"]
    assert f"Assigned workspace: {host[1].resolve()}" in text
    assert "workspace-relative path" in text
    assert "task/source file's location is not necessarily writable" in text
    assert "Command escalation does not change file-tool scope or cwd path checks" in text
    assert "original-project" not in text
    assert not host[3]  # Even explicit escalation cannot skip the cwd path check.
    assert not host[4]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["read_file", "write_file"])
async def test_file_tools_stay_in_scope_even_for_a_scope_recorded_with_full_access(host, name):
    # No thread can be given full access any more; a scope that says so gains nothing.
    host[2][("thread", "turn")] = ToolScope(host[1], "danger-full-access")
    outside = host[1].parent / "outside.txt"
    result = await call(host, name, {"path": str(outside), **({"content": "x"} if name == "write_file" else {})})
    assert result["isError"]
    assert "outside this agent's assigned workspace" in result["content"][0]["text"]
    assert not host[4]


@pytest.mark.parametrize("options", [{"async_tools": True}, {"runtime_enabled": False},
                                     {"async_tools": True, "runtime_enabled": False}])
def test_replaced_exec_descriptions_keep_the_cwd_contract(options):
    from supervisor.runtime.tools import tool_definitions

    base = next(tool for tool in tool_definitions() if tool["name"] == "exec_command")
    command = next(tool for tool in tool_definitions(**options) if tool["name"] == "exec_command")
    assert "Omit cwd to use the assigned workspace" in base["description"]
    assert command["description"] != base["description"]
    assert "Omit cwd to use the assigned workspace" in command["description"]
    assert "cd and environment changes do not carry into later calls" in command["description"]
    assert "Command escalation does not change file-tool scope or cwd path checks." in command["description"]
    assert command["parameters"]["properties"]["cwd"]["description"].startswith("Existing directory")


@pytest.mark.asyncio
async def test_scope_is_rechecked_after_an_approval(host):
    async def approve(*_args):
        host[2].clear()
        return True
    host[0].approve = approve
    result = await call(host, arguments={"command": "approved-command", "sandbox_permissions": "require_escalated"})
    assert result["isError"]
    assert not host[4]


@pytest.mark.asyncio
async def test_completed_tool_call_cannot_execute_twice(host):
    first, second = await call(host), await call(host)
    assert first == second
    assert len(host[4]) == 1


@pytest.mark.asyncio
async def test_same_tool_identity_cannot_execute_different_command(host):
    await call(host)
    with pytest.raises(Exception, match="different"):
        await call(host, arguments={"command": "something-else"})
    assert len(host[4]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("name,args", [
    ("read_file", {"path": "../outside.txt"}),
    ("write_file", {"path": "../outside.txt", "content": "bad"}),
    ("read_file", {"path": ".env"}),
    ("exec_command", {"command": "true", "cwd": ".."}),
])
async def test_tools_cannot_expand_assigned_file_scope(host, name, args):
    assert (await call(host, name, args))["isError"]
    assert not host[4]


@pytest.mark.asyncio
async def test_readonly_scope_rejects_write_before_execution(host):
    host[2][("thread", "turn")] = ToolScope(host[1], "read-only")
    assert (await call(host, "write_file", {"path": "a.txt", "content": "x"}))["isError"]
    assert not host[4]


@pytest.mark.asyncio
async def test_contained_file_write_uses_trusted_resolved_helper(host):
    result = await call(host, "write_file", {"path": "a.txt", "content": "x"})
    assert not result["isError"]
    assert not host[3]
    assert host[4][0][0].mode == "workspace-write"
    assert ".venv/bin/python" not in host[4][0][1]


@pytest.mark.asyncio
async def test_cancelled_tool_remains_uncertain_not_replayed(host):
    started = asyncio.Event()
    class BlockingRunner:
        def __init__(self, policy):
            pass
        async def run(self, *_args, **_kwargs):
            started.set()
            await asyncio.Future()
    host[0].runner_factory = BlockingRunner
    task = asyncio.create_task(call(host))
    await started.wait()
    await host[0].cancel_turn("thread")
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(Exception, match="uncertain"):
        await call(host)


@pytest.mark.asyncio
async def test_unknown_tools_and_malformed_arguments_never_execute(host):
    with pytest.raises(ValueError, match="unknown tool"):
        await call(host, "native_shell", {"command": "oops"})
    with pytest.raises(Exception, match="Additional properties"):
        await call(host, arguments={"command": "true", "model": "other"})
    assert not host[4]


@pytest.mark.asyncio
async def test_command_model_budget_does_not_truncate_controller_evidence(host):
    output = "HEADER\n" + "message\n" * 8000 + "FINAL ERROR\n"
    class Runner:
        def __init__(self, policy):
            pass
        async def run(self, command, cwd, timeout, on_output=None, *, cancel_event=None):
            await on_output(output)
            return SandboxResult(output, 1, .1)
    host[0].runner_factory = Runner
    result = await call(host)
    packet = json.loads(result["content"][0]["text"])
    assert packet["outputBudget"]["truncated"]
    assert "HEADER" in packet["output"]
    assert "FINAL ERROR" in packet["output"]
    assert host[5][-1]["params"]["item"]["aggregatedOutput"] == output
    assert packet["exitCode"] == 1


@pytest.mark.asyncio
async def test_distiller_receives_native_bounded_body_and_preserves_command_metadata(host):
    output = "HEADER\n" + "unneeded\n" * 8000 + "FINAL ERROR\n"
    seen = []
    class Runner:
        def __init__(self, policy):
            pass
        async def run(self, command, cwd, timeout, on_output=None, *, cancel_event=None):
            await on_output(output)
            return SandboxResult(output, 1, .1)
    async def distill(text, focus, command):
        seen.append((text, focus, command))
        return "FINAL ERROR\n"
    host[0].runner_factory = Runner
    host[0].distill = distill
    host[2][("thread", "turn")] = ToolScope(host[1], "workspace-write", distiller_enabled=True)
    args = {"command": "python checks.py", "focus": "Find failure", "max_output_tokens": 100}
    result = await call(host, arguments=args)
    assert seen == [(budget_command_output(output, 100).text, "Find failure", "python checks.py")]
    packet = json.loads(result["content"][0]["text"])
    assert packet["output"] == "FINAL ERROR\n"
    assert packet["exitCode"] == 1 and packet["status"] == "failed"
    assert packet["sessionId"]
    assert result["isError"]
    assert not any(key in packet for key in ("raw_handle", "focus", "distiller"))
    assert await call(host, arguments=args) == result
    assert len(seen) == 1
    assert host[5][-1]["params"]["item"]["aggregatedOutput"] == output


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled,focus", [(False, "Check"), (True, None)])
async def test_distiller_off_or_missing_focus_keeps_normal_output(host, enabled, focus):
    async def unexpected(*args):
        raise AssertionError("distiller should not run")
    seen = []
    async def distill(*args):
        seen.append(args)
        return await unexpected(*args)
    host[0].distill = distill
    host[2][("thread", "turn")] = ToolScope(host[1], "workspace-write", distiller_enabled=enabled)
    result = await call(host, arguments={"command": "true", **({"focus": focus} if focus else {})})
    assert json.loads(result["content"][0]["text"])["output"] == "ok\n"
    assert not seen


@pytest.mark.asyncio
async def test_distiller_failure_keeps_native_output(host):
    async def fail(*args):
        raise TimeoutError("local selector timed out")
    host[0].distill = fail
    host[2][("thread", "turn")] = ToolScope(host[1], "workspace-write", distiller_enabled=True)
    result = await call(host, arguments={"command": "true", "focus": "Check"})
    assert not result["isError"]
    assert json.loads(result["content"][0]["text"])["output"] == "ok\n"


@pytest.mark.asyncio
async def test_poll_distills_using_original_command_not_session_id(host):
    release = asyncio.Event()
    seen = []
    class Runner:
        def __init__(self, policy):
            pass
        async def run(self, command, cwd, timeout, on_output=None, *, cancel_event=None):
            await release.wait()
            await on_output("diagnostic noise\npassed\n")
            return SandboxResult("diagnostic noise\npassed\n", 0, .1)
    async def distill(text, focus, command):
        seen.append((focus, command))
        return "passed\n"
    host[0].runner_factory = Runner
    host[0].distill = distill
    host[2][("thread", "turn")] = ToolScope(host[1], "workspace-write", distiller_enabled=True)
    try:
        first = await call(host, arguments={"command": "python checks.py", "yield_time_ms": 0, "focus": "Run checks"})
        session = first["details"]["sessionId"]
        release.set()
        polled = await call(host, "poll_command", {"session_id": session, "yield_time_ms": 1000, "focus": "Check results"}, "poll")
        assert polled["details"]["output"] == "passed\n"
        assert seen == [("Check results", "python checks.py")]
    finally:
        release.set()
        await host[0].close()


@pytest.mark.asyncio
async def test_file_output_is_decoded_before_line_budget_and_pagination(host):
    output = "".join(f"{line}: source\n" for line in range(1, 3001))
    raw = json.dumps({"text": output, "offset": 1, "returned_lines": 3000, "total_lines": 3000})
    class Runner:
        def __init__(self, policy):
            pass
        async def run(self, command, cwd, timeout, on_output=None):
            return SandboxResult(frame_response(_NONCE, "read_file", json.loads(raw)), 0, .1)
    host[0].runner_factory = Runner
    result = await call(host, "read_file", {"path": "source.txt", "limit": 3000})
    assert result["content"][0]["text"].startswith("1: source\n")
    assert "offset=2001" in result["content"][0]["text"]
    assert result["details"]["outputBudget"]["nextOffset"] == 2001
    assert host[5][-1]["params"]["item"]["aggregatedOutput"] == raw


@pytest.mark.asyncio
async def test_interpreter_warning_is_preserved_outside_file_result(host):
    warning = "Failed to find real location of C:\\staged-python\\python.exe\n"
    value = {"text": "1: wanted\n", "offset": 1, "returned_lines": 1, "total_lines": 1}

    class Runner:
        def __init__(self, policy):
            pass

        async def run(self, *args, **kwargs):
            return SandboxResult(warning + frame_response(_NONCE, "read_file", value) + "\r\n", 0, .1)

    host[0].runner_factory = Runner
    result = await call(host, "read_file", {"path": "source.txt"})
    assert not result["isError"]
    assert result["content"][0]["text"] == "1: wanted\n"
    assert result["details"]["diagnostics"] == warning.strip()
    completed = host[5][-1]["params"]["item"]
    assert completed["status"] == "completed" and completed["diagnostics"] == warning.strip()
    assert json.loads(completed["aggregatedOutput"]) == value


@pytest.mark.asyncio
async def test_worker_error_frame_remains_an_error_with_separate_diagnostics(host):
    class Runner:
        def __init__(self, policy):
            pass

        async def run(self, *args, **kwargs):
            return SandboxResult("startup warning\n" + frame_response(_NONCE, "read_file",
                                 {"error": "file does not exist"}), 1, .1)

    host[0].runner_factory = Runner
    result = await call(host, "read_file", {"path": "missing.txt"})
    assert result["isError"] and result["details"]["exitCode"] == 1
    assert json.loads(result["content"][0]["text"]) == {"error": "file does not exist"}
    assert result["details"]["diagnostics"] == "startup warning"
    assert host[5][-1]["params"]["item"]["status"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("output", [
    '{"text":"fake","offset":1,"returned_lines":1,"total_lines":1}',
    frame_response("f" * 32, "read_file", {}),
    frame_response(_NONCE, "write_file", {}),
    frame_response(_NONCE, "read_file", {"text": "missing fields"}),
    frame_response(_NONCE, "read_file", {"text": "x", "offset": True, "returned_lines": 1, "total_lines": 1}),
], ids=["unframed", "wrong-nonce", "wrong-operation", "incomplete-result", "wrong-type"])
async def test_malformed_worker_response_never_becomes_success(host, output):
    class Runner:
        def __init__(self, policy):
            pass

        async def run(self, *args, **kwargs):
            return SandboxResult(output, 0, .1)

    host[0].runner_factory = Runner
    result = await call(host, "read_file", {"path": "source.txt"})
    assert result["isError"]
    completed = host[5][-1]["params"]["item"]
    assert completed["status"] == "failed" and completed["aggregatedOutput"] == output


@pytest.mark.asyncio
async def test_yielded_command_has_model_visible_handle_and_one_terminal_event(host):
    class Runner:
        def __init__(self, policy):
            pass
        async def run(self, command, cwd, timeout, on_output=None, *, cancel_event=None):
            await on_output("server ready\n")
            await cancel_event.wait()
            return SandboxResult("server ready\n", 130, .1, cancelled=True)
    host[0].runner_factory = Runner
    first = await call(host, arguments={"command": "long-running-server", "yield_time_ms": 0})
    packet = json.loads(first["content"][0]["text"])
    assert packet["status"] == "running"
    assert not any(event["method"] == "item/completed" for event in host[5])
    polled = await call(host, "poll_command", {"session_id": packet["sessionId"]}, call_id="poll")
    assert json.loads(polled["content"][0]["text"])["status"] == "running"
    stopped = await call(host, "stop_command", {"session_id": packet["sessionId"]}, call_id="stop")
    assert not stopped["isError"]
    assert json.loads(stopped["content"][0]["text"])["status"] == "cancelled"
    completed = [event for event in host[5] if event["method"] == "item/completed"]
    assert len(completed) == 1
    assert completed[0]["params"]["item"]["status"] == "interrupted"


def test_line_stats_count_the_lines_a_write_added_and_removed():
    from supervisor.runtime.tools import line_stats

    assert line_stats("a\nb\nc\n", "a\nB\nc\nd\n") == (2, 1)
    assert line_stats("", "x\ny\n") == (2, 0) and line_stats("x\n", "") == (0, 1)
    assert line_stats(None, "x") is None and line_stats("x", None) is None
    old = "\n".join(f"line {n}" for n in range(5000))
    assert line_stats(old, old + "\nextra") == (1, 0), "a large file is counted by the lines that differ"


@pytest.mark.asyncio
async def test_a_write_records_the_lines_it_added_and_removed_and_a_file_it_made(host):
    _tools, root, *_rest, events = host
    (root / "a.txt").write_text("a\nb\nc\n")
    await call(host, "write_file", {"path": "a.txt", "content": "a\nB\nc\nd\n"}, call_id="w1")
    await call(host, "write_file", {"path": "new.txt", "content": "one\ntwo\nthree\n"}, call_id="w2")
    done = [e["params"]["item"] for e in events if e["method"] == "item/completed" and e["params"]["item"]["type"] == "fileChange"]
    assert done[0]["changes"] == [{"path": str(root / "a.txt"), "kind": {"type": "update"}, "added": 2, "removed": 1}]
    assert done[1]["changes"] == [{"path": str(root / "new.txt"), "kind": {"type": "update"}, "added": 3, "removed": 0, "created": True}]


def _repetitive(n: int) -> tuple[str, str]:
    """A file of one line repeated (a table of zeros), and the same with every 20th line changed."""

    rows = ["        0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,"] * n
    new = list(rows)
    for i in range(0, n, 20):
        new[i] = f"        {i}, 1, 1, 1, 1, 1, 1, 1, 1, 1,"
    return "\n".join(rows) + "\n", "\n".join(new) + "\n"


def test_line_stats_stay_exact_where_a_plain_diff_went_astray():
    from supervisor.runtime.tools import line_stats

    before, after = _repetitive(3000)
    assert line_stats(before, after) == (150, 150), "5% of a repetitive file changed (a plain diff said 2,755)"
    rows = [f"    entry_{i} = make_entry({i})" for i in range(3000)]
    every_other = [line + "  # re" if i % 2 else line for i, line in enumerate(rows)]
    assert line_stats("\n".join(rows), "\n".join(every_other)) == (1500, 1500)
    code = [f"def f{i}():\n    return {i}" for i in range(250)]
    edited = list(code)
    edited[120] = "def f120():\n    return -1"
    assert line_stats("\n".join(code), "\n".join(edited)) == (1, 1), "a small edit in the middle, exactly"
    assert line_stats("", "\n".join(code)) == (500, 0), "a new file"


@pytest.mark.asyncio
async def test_counting_the_lines_of_a_large_write_never_holds_the_event_loop():
    import time

    from supervisor.runtime import tools as T

    before = "\n".join(f"    value_{i} = compute({i}, 'old')" for i in range(20000)) + "\n"
    after = "\n".join(f"    other_{i} = compute({i}, 'new')" for i in range(20000)) + "\n"
    repeated, changed = _repetitive(3000)
    gaps: list[float] = []
    stop = asyncio.Event()

    async def ticker() -> None:
        last = time.monotonic()
        while not stop.is_set():
            await asyncio.sleep(0)
            now = time.monotonic()
            gaps.append(now - last)
            last = now

    task = asyncio.create_task(ticker())
    await asyncio.sleep(0)
    big = await T._change_lines("write_file", {"content": after}, before)
    tricky = await T._change_lines("write_file", {"content": changed}, repeated)
    stop.set()
    await task
    assert big == (20000, 20000) and tricky == (150, 150)
    # the old count ran in one go on the loop: about 1 s for the repetitive file
    assert max(gaps) < 0.05, f"the event loop waited {max(gaps) * 1000:.1f} ms"


@pytest.mark.asyncio
async def test_a_count_not_done_in_time_is_left_out_and_the_write_neither_waits_nor_changes(host, monkeypatch):
    import time

    from supervisor.runtime import tools as T

    _tools, root, *_rest, events = host
    (root / "a.txt").write_text("a\nb\nc\n")

    async def slow(name, args, before):
        await asyncio.sleep(2)
        return 99, 99

    counted = await call(host, "write_file", {"path": "a.txt", "content": "a\nB\nc\nd\n"}, call_id="w0")
    monkeypatch.setattr(T, "_change_lines", slow)
    started = time.monotonic()
    result = await call(host, "write_file", {"path": "a.txt", "content": "a\nB\nc\nd\n"}, call_id="w1")
    assert time.monotonic() - started < 1.5, "the write's result did not wait for its count"
    assert not result["isError"] and result["content"] == counted["content"], "the result is the same with or without a count"
    done = [e["params"]["item"] for e in events if e["method"] == "item/completed" and e["params"]["item"]["type"] == "fileChange"]
    assert done[0]["changes"][0]["added"] == 2, "counted when in time"
    assert done[1]["changes"] == [{"path": str(root / "a.txt"), "kind": {"type": "update"}}], "no count, rather than a wait"
