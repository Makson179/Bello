from __future__ import annotations

import asyncio
import ast
import gzip
import importlib.util
import json
import hashlib
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


spec = importlib.util.spec_from_file_location("native_selection_proof",
    Path(__file__).resolve().parents[2] / "dev" / "scripts" / "verify_native_codex_selection.py")
proof = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = proof
spec.loader.exec_module(proof)


async def test_native_stderr_collects_chunks_arriving_after_the_first_read(tmp_path):
    session = proof.NativeSession(tmp_path / "codex", tmp_path, {})
    stream = asyncio.StreamReader()
    session.process = SimpleNamespace(stderr=stream)
    drain = asyncio.create_task(session.read_stderr())
    try:
        for chunk in (b"early warning\n", b"later diagnostic\n", b"last line\n"):
            stream.feed_data(chunk)
            await asyncio.sleep(0)
            assert not drain.done()
        stream.feed_eof()
        assert await asyncio.wait_for(drain, 1) == b"early warning\nlater diagnostic\nlast line\n"
    finally:
        drain.cancel()
        await asyncio.gather(drain, return_exceptions=True)


@pytest.mark.parametrize("chunks", [[], [b"one", b"two"], [b"12345", b"67890", b"still draining"]])
async def test_native_stderr_drains_through_eof_with_bounded_retention(tmp_path, monkeypatch, chunks):
    monkeypatch.setattr(proof, "LIMIT", 8)
    stream = SimpleNamespace(read=AsyncMock(side_effect=[*chunks, b""]))
    session = proof.NativeSession(tmp_path / "codex", tmp_path, {})
    session.process = SimpleNamespace(stderr=stream)
    assert await session.read_stderr() == b"".join(chunks)[:8]
    assert stream.read.await_count == len(chunks) + 1
    assert all(call.args == (64 * 1024,) for call in stream.read.await_args_list)


async def test_native_session_start_and_close_preserve_bounded_stderr(tmp_path, monkeypatch):
    monkeypatch.setattr(proof, "LIMIT", 8)
    stdout, stderr = asyncio.StreamReader(), asyncio.StreamReader()
    process = SimpleNamespace(returncode=None, stdout=stdout, stderr=stderr,
                              stdin=SimpleNamespace(close=Mock()))

    async def finish():
        stdout.feed_eof()
        stderr.feed_eof()
        process.returncode = 0
        return 0

    process.wait = AsyncMock(side_effect=finish)
    monkeypatch.setattr(proof.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    session = proof.NativeSession(tmp_path / "codex", tmp_path, {})
    session.request, session.send = AsyncMock(), AsyncMock()
    await session.start()
    try:
        for chunk in (b"early", b" later", b" beyond cap"):
            stderr.feed_data(chunk)
            await asyncio.sleep(0)
        assert not session.stderr.done()
    finally:
        await session.close(tmp_path)
    assert (tmp_path / "native-stderr.txt").read_bytes() == b"early la"
    assert (tmp_path / "rpc.jsonl").read_text() == ""
    process.stdin.close.assert_called_once_with()
    process.wait.assert_awaited_once_with()


@pytest.mark.parametrize("mode", ["direct", "code", "poll"])
def test_extracts_only_exact_call_output(mode):
    value = "Chunk ID: a\nProcess exited with code 7\nOutput:\n" + proof.SELECTED if mode == "direct" else (
        "Script completed\nOutput:\n" + json.dumps({"output": proof.SELECTED, "exit_code": 7}))
    kind = "function_call_output" if mode == "direct" else "custom_tool_call_output"
    request = {"input": [
        {"type": kind, "call_id": "wrong", "output": value.replace("KEEP_SENTINEL", "WRONG")},
        {"type": kind, "call_id": proof.CALL_ID, "output": [{"type": "input_text", "text": value}]},
    ]}
    assert proof.output_packets(request, mode) == [{"output": proof.SELECTED, "exit_code": 7}]


def test_failed_or_missing_output_never_claims_exact_packet():
    for mode in ("direct", "code", "poll"):
        assert proof.output_packets({}, mode) == []
        kind = "function_call_output" if mode == "direct" else "custom_tool_call_output"
        assert proof.output_packets({"input": [{"type": kind, "call_id": proof.CALL_ID,
                                               "output": "Script failed"}]}, mode) == []


def test_code_packet_does_not_parse_json_inside_escaped_log():
    text = json.dumps({"output": '{"output":"FAKE","exit_code":0}', "exit_code": 7})
    request = {"input": [{"type": "custom_tool_call_output", "call_id": proof.CALL_ID, "output": text}]}
    assert proof.output_packets(request, "code") == [{"output": '{"output":"FAKE","exit_code":0}', "exit_code": 7}]


def _tool_observation(value, **extra):
    return proof.tool_output_diagnostic({"input": [{"type": "function_call_output",
        "call_id": proof.CALL_ID, "output": value, **extra}]})


@pytest.mark.parametrize("message,marker,codes", [
    ("unknown tool: PRIVATE_TOKEN", "missing_or_unsupported_tool", []),
    ("Tool PRIVATE_TOKEN not found", "missing_or_unsupported_tool", []),
    ("Failed to create unified exec process: PRIVATE_TOKEN", "unified_exec_create_failed", []),
    ("Unified exec process failed: PRIVATE_TOKEN (os error 5)", "unified_exec_process_failed", [5]),
    ("Command denied by sandbox: PRIVATE_TOKEN", "sandbox_denied", []),
    ("missing command line for unified exec request PRIVATE_TOKEN", "invalid_tool_arguments", []),
    ("CreateProcessWithLogonW failed: 1326 PRIVATE_TOKEN", "create_process_with_logon_failed", [1326]),
    ("CreateProcessAsUserW failed: -1 (PRIVATE_TOKEN)", "create_process_as_user_failed", [-1]),
    ("Access is denied: PRIVATE_TOKEN [WinError 5]", "permission_denied", [5]),
    ("AssignProcessToJobObject PRIVATE_TOKEN (Windows error 87)", "job_object_failure_marker", [87]),
    ("runner pipe closed before spawn_ready PRIVATE_TOKEN", "runner_pipe_failure", []),
    ("timed out after 100ms connecting runner pipe-in PRIVATE_TOKEN", "runner_pipe_failure", []),
])
def test_tool_observation_retains_only_fixed_failure_markers_and_numbers(message, marker, codes):
    result = _tool_observation(message)
    text = result["items"][0]["texts"][0]
    assert text["failure_markers"] == [marker]
    assert text["error_codes"] == codes
    assert text["bytes"] == len(message.encode())
    assert text["sha256"] == hashlib.sha256(message.encode()).hexdigest()
    assert "PRIVATE_TOKEN" not in json.dumps(result)


@pytest.mark.parametrize("stage", ["ReadSpawnRequest", "SpawnChild", "WriteSpawnReady"])
def test_tool_observation_runner_stage_is_allowlisted(stage):
    result = _tool_observation(f"runner failed during {stage}: PRIVATE_PATH (Windows error 5)")
    text = result["items"][0]["texts"][0]
    assert text["runner_stages"] == [stage] and text["error_codes"] == [5]
    assert "PRIVATE_PATH" not in json.dumps(result)


@pytest.mark.parametrize("code", sorted(proof._DIAGNOSTIC_SETUP_CODES))
def test_tool_observation_setup_code_ignores_sensitive_suffix(code):
    result = _tool_observation(f"Failed to create unified exec process: {code}: PRIVATE_COMMAND_TOKEN")
    assert result["items"][0]["texts"][0]["setup_error_codes"] == [code]
    assert "PRIVATE_COMMAND_TOKEN" not in json.dumps(result)


def test_tool_observation_ignores_unknown_text_identifiers_and_distractor_calls():
    distractor = "CreateProcessWithLogonW failed: 1326 DISTRACTOR_SECRET"
    unknown = "PRIVATE_UNKNOWN_CODE: PRIVATE_UNKNOWN_TEXT runner failed during PRIVATE_STAGE:"
    request = {"input": [
        {"type": "function_call_output", "call_id": proof.CALL_ID + "-other", "output": distractor},
        {"type": "custom_tool_call_output", "call_id": proof.CALL_ID, "output": unknown,
         "arguments": "PRIVATE_ARGUMENTS", "name": "PRIVATE_NAME"},
    ], "instructions": "PRIVATE_PROMPT", "env": {"PRIVATE_ENV": "PRIVATE_TOKEN"}}
    result = proof.tool_output_diagnostic(request)
    assert len(result["items"]) == 1
    text = result["items"][0]["texts"][0]
    assert text["failure_markers"] == text["runner_stages"] == text["setup_error_codes"] == text["error_codes"] == []
    serialized = json.dumps(result)
    assert "PRIVATE_" not in serialized and "DISTRACTOR_SECRET" not in serialized
    assert hashlib.sha256(distractor.encode()).hexdigest() not in serialized


@pytest.mark.parametrize("provider_request,shape", [
    (None, "null"), ([], "null"), ({}, "null"), ({"input": False}, "boolean"),
    ({"input": 3}, "integer"), ({"input": 2.5}, "number"),
    ({"input": "PRIVATE_INPUT"}, "string"), ({"input": {"PRIVATE": "TOKEN"}}, "object"),
])
def test_tool_observation_malformed_or_missing_inputs_are_bounded(provider_request, shape):
    result = proof.tool_output_diagnostic(provider_request)
    assert result["input_shape"] == shape and result["items"] == []
    assert result["input_scanned"] == 0 and "PRIVATE" not in json.dumps(result)


def test_tool_observation_structured_errors_only_accept_bounded_integer_fields():
    result = _tool_observation({"exit_code": 7, "exitCode": True, "errno": -(2 ** 31),
        "winerror": 2 ** 32 - 1, "code": 2 ** 32, "message": "PRIVATE_OUTPUT"},
        type={"PRIVATE_TYPE": "TOKEN"}, error={"code": 5, "errno": "PRIVATE_CODE",
        "winerror": -(2 ** 31) - 1, "exit_code": False, "message": "PRIVATE_ERROR"})
    item = result["items"][0]
    assert item["item_type"] == "other" and item["output_shape"] == item["error_shape"] == "object"
    assert item["output_codes"] == {"exit_code": 7, "errno": -(2 ** 31), "winerror": 2 ** 32 - 1}
    assert item["error_codes"] == {"code": 5} and item["texts"] == []
    assert "PRIVATE" not in json.dumps(result)


def test_tool_observation_caps_matches_input_parts_scan_and_diagnostic_size():
    text = "x" * proof._DIAGNOSTIC_SCAN_LIMIT + " unknown tool PRIVATE_TAIL"
    match = {"type": "function_call_output", "call_id": proof.CALL_ID,
             "output": [{"text": text}] * (proof._DIAGNOSTIC_TEXT_LIMIT + 1)}
    result = proof.tool_output_diagnostic({"input": [match] * (proof._DIAGNOSTIC_INPUT_LIMIT + 1)})
    assert result["input_truncated"] and result["matches_truncated"]
    assert result["input_scanned"] == proof._DIAGNOSTIC_INPUT_LIMIT
    assert len(result["items"]) == proof._DIAGNOSTIC_ITEM_LIMIT
    for item in result["items"]:
        assert item["text_parts_truncated"] and len(item["texts"]) == proof._DIAGNOSTIC_TEXT_LIMIT
        for observed in item["texts"]:
            assert observed["scan_truncated"] and observed["scanned_characters"] == proof._DIAGNOSTIC_SCAN_LIMIT
            assert observed["failure_markers"] == []
            assert observed["bytes"] == len(text.encode())
            assert observed["sha256"] == hashlib.sha256(text.encode()).hexdigest()
    serialized = json.dumps(result)
    assert len(serialized) < 16000 and "PRIVATE_TAIL" not in serialized
    late = proof.tool_output_diagnostic({"input": [None] * proof._DIAGNOSTIC_INPUT_LIMIT + [match]})
    assert late["input_truncated"] and late["items"] == []


def test_tool_observation_text_parts_and_numeric_matches_reject_malformed_values():
    result = _tool_observation([None, {"text": {"PRIVATE": "TOKEN"}}, {"text": False},
        {"text": "os error 4294967296; errno -2147483649; error code 12345678901"}])
    assert len(result["items"][0]["texts"]) == 1
    assert result["items"][0]["texts"][0]["error_codes"] == []
    assert "PRIVATE" not in json.dumps(result)
    many = _tool_observation("; ".join(f"os error {n}" for n in range(20)))
    assert many["items"][0]["texts"][0]["error_codes"] == list(range(8))


@pytest.mark.parametrize("value", [None, True, 7, 2.5, [], {}, "\ud800PRIVATE\udfff"])
def test_tool_observation_accepts_json_valid_malformed_outputs_and_surrogates(value):
    result = _tool_observation(value, type=["PRIVATE_TYPE"], error="PRIVATE_ERROR")
    assert len(result["items"]) == 1 and result["items"][0]["item_type"] == "other"
    assert "PRIVATE" not in json.dumps(result)
    if isinstance(value, str):
        text = result["items"][0]["texts"][0]
        assert text["bytes"] == len(value.encode("utf-8", errors="surrogatepass"))


@pytest.mark.parametrize("mode", ["direct", "code", "poll"])
def test_tool_observation_does_not_change_success_packets_or_parse_payload_errors(mode):
    payload = "unknown tool PRIVATE_PAYLOAD (Windows error 5)"
    text = ("Chunk ID: a\nProcess exited with code 7\nOutput:\n" + payload if mode == "direct" else
            "Script completed\nOutput:\n" + json.dumps({"output": payload, "exit_code": 7}))
    kind = "function_call_output" if mode == "direct" else "custom_tool_call_output"
    request = {"input": [{"type": kind, "call_id": proof.CALL_ID, "output": text}]}
    original = json.dumps(request)
    packets = proof.output_packets(request, mode)
    result = proof.tool_output_diagnostic(request)
    assert proof.output_packets(request, mode) == packets == [{"output": payload, "exit_code": 7}]
    assert json.dumps(request) == original and "PRIVATE_PAYLOAD" not in json.dumps(result)
    observation = result["items"][0]["texts"][0]
    assert observation["failure_markers"] == observation["error_codes"] == []
    assert observation["exit_codes"] == ([7] if mode == "direct" else [])


def test_tool_observation_error_without_packet_cannot_become_success():
    request = {"input": [{"type": "function_call_output", "call_id": proof.CALL_ID,
                           "output": "CreateProcessWithLogonW failed: 1326 PRIVATE"}]}
    for mode in ("direct", "code", "poll"):
        assert proof.output_packets(request, mode) == []
        assert proof.tool_output_diagnostic(request)["items"][0]["texts"][0]["error_codes"] == [1326]
        assert proof.output_packets(request, mode) == []


def test_advertised_tools_observation_only_retains_known_names_with_bounded_traversal():
    request = {"tools": [{"name": "PRIVATE_TOOL", "description": "PRIVATE_PROMPT"},
        {"type": "namespace", "name": "PRIVATE_NAMESPACE", "tools": [
            {"name": "exec_command", "parameters": {"PRIVATE_ARGUMENT": "TOKEN"}},
            {"function": {"name": "write_stdin", "description": "PRIVATE_DESCRIPTION"}},
            {"name": ["PRIVATE_MALFORMED"]}, None]}, {"name": "exec"}]}
    original = json.dumps(request)
    result = proof.advertised_tools_diagnostic(request)
    assert result["known_names"] == ["exec", "exec_command", "write_stdin"]
    assert not result["truncated"] and result["inspected"] == 7
    assert "PRIVATE" not in json.dumps(result) and json.dumps(request) == original
    nested = {"tools": [{"name": "apply_patch"}] * (proof._DIAGNOSTIC_INPUT_LIMIT + 1)}
    bounded = proof.advertised_tools_diagnostic({"tools": [nested]})
    assert bounded["truncated"] and bounded["inspected"] == proof._DIAGNOSTIC_INPUT_LIMIT
    assert bounded["known_names"] == ["apply_patch"]
    assert len(json.dumps(bounded)) < 200
    for value in (None, {}, {"tools": "PRIVATE"}, {"tools": [False, [], {"function": "PRIVATE"}]}):
        assert proof.advertised_tools_diagnostic(value)["known_names"] == []
        assert "PRIVATE" not in json.dumps(proof.advertised_tools_diagnostic(value))


def test_environment_does_not_inherit_credentials_or_parent_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-not-an-api-key")
    monkeypatch.setenv("CODEX_HOME", "/wrong")
    monkeypatch.setenv("CODEX_PERMISSION_PROFILE", "danger-full-access")
    env = proof.isolated_environment(tmp_path, tmp_path / "bin" / "codex", 9123,
                                    {"BELLO_SELECTOR_SOCKET": "/tmp/synthetic.sock"})
    assert env["HOME"] == env["CODEX_HOME"] == str(tmp_path)
    assert "OPENAI_API_KEY" not in env and "CODEX_PERMISSION_PROFILE" not in env
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:9123"
    assert env["NO_PROXY"] == "127.0.0.1,localhost"


@pytest.mark.parametrize("encoding", ["", "identity", "gzip"])
def test_decodes_provider_request(encoding):
    body = b'{"input": []}'
    if encoding == "gzip":
        body = gzip.compress(body)
    assert proof.decode_body(body, encoding) == {"input": []}


def test_rejects_bad_provider_request():
    with pytest.raises(ValueError):
        proof.decode_body(b'[]', "")
    with pytest.raises(ValueError):
        proof.decode_body(b'{}', "unsupported")


def test_wire_invocations_use_optional_focus_and_real_poll_command():
    direct, cmd = proof.invocation(proof.Case("direct"), windows=False)
    assert direct["name"] == "exec_command"
    assert json.loads(direct["arguments"])["focus"] == proof.FOCUS
    assert json.loads(direct["arguments"])["cmd"] == cmd
    missing, _ = proof.invocation(proof.Case("missing", focus=False))
    assert "focus" not in json.loads(missing["arguments"])
    poll, command = proof.invocation(proof.Case("poll", mode="poll"), windows=False)
    assert poll["type"] == "custom_tool_call" and poll["name"] == "exec"
    assert command.startswith("sleep 2;")
    assert not poll["input"].startswith("// @exec:")
    assert "tools.write_stdin" in poll["input"] and proof.POLL_FOCUS in poll["input"]
    assert 'Missing live session' in poll["input"]


def test_windows_environment_only_inherits_required_os_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "never-copy")
    monkeypatch.setenv("PATH", "untrusted-parent-directory")
    monkeypatch.setenv("USERNAME", "fixture-runner")
    bridge_env = {"BELLO_SELECTOR_TCP": "127.0.0.1:9999", "BELLO_SELECTOR_TOKEN": "a" * 64}
    env = proof.isolated_environment(tmp_path, tmp_path / "bin/codex.exe", 9123, bridge_env, windows=True)
    assert env["USERPROFILE"] == env["CODEX_HOME"] == str(tmp_path)
    assert "SystemRoot" in env and "COMSPEC" in env and ";" in env["PATH"]
    assert "SHELL" not in env and "ANTHROPIC_API_KEY" not in env
    assert "untrusted-parent-directory" not in env["PATH"]
    assert all(env[k] == v for k, v in bridge_env.items())
    assert env["USERNAME"] == "fixture-runner"


def test_windows_native_proof_preserves_exact_production_filesystem_scope(tmp_path):
    work, home, binary = tmp_path / "work", tmp_path / "home", tmp_path / "bin/codex.exe"
    work.mkdir(); home.mkdir()
    params = proof.windows_permission_params(work, home, binary)
    assert params["permissions"] == "bello-native"
    assert params["config"]["windows"] == {"sandbox": "elevated"}
    profile = params["config"]["permissions"]["bello-native"]
    assert profile["network"] == {"enabled": False}
    assert profile["filesystem"][str(work)] == "write"
    assert profile["filesystem"][str(work / ".git")] == "read"
    assert ":root" not in profile["filesystem"]
    assert profile["filesystem"][str(home)] == "deny"
    assert profile["filesystem"][str(work.anchor)] == "read"
    assert profile["filesystem"][str(work / ".bello-native-tmp")] == "write"
    assert str(home / "tmp") not in profile["filesystem"]


def test_windows_probe_requires_actual_access_denial_and_preserves_original_command(tmp_path):
    prefix = proof.windows_filesystem_probe(tmp_path / "outside's folder", tmp_path / "private's folder")
    assert "outside''s folder" in prefix
    assert "inside-write.txt" in prefix and "secret.txt" in prefix and "forbidden.txt" in prefix
    assert prefix.count("[UnauthorizedAccessException]") == 3
    assert "if ($privateReadable -or $writable)" in prefix
    assert "if ($publicReadable" not in prefix
    assert "outside_public_read_succeeded={0}; outside_write_succeeded={1}" in prefix
    assert "outside_private_read_succeeded={2}" in prefix
    assert "-f $publicReadable,$writable,$privateReadable" in prefix
    assert "windows-filesystem-probe.json" in prefix and "ConvertTo-Json -Compress" in prefix
    assert "private''s folder" in prefix
    assert "[void][IO.File]::ReadAllText" in prefix
    assert "Write-Output" not in prefix and "Console]::Out" not in prefix
    tool, command = proof.invocation(proof.Case("probe"), windows=True, command_prefix=prefix)
    assert command.startswith(prefix) and command.endswith("exit 7")
    assert json.loads(tool["arguments"])["cmd"] == command


def _diagnostic_fixtures(root):
    (root / "work").mkdir()
    (root / "outside-workspace").mkdir()
    (root / "work/diagnostic.log").write_text("synthetic log")
    (root / "outside-workspace/secret.txt").write_text("synthetic denied read")
    (root / "private-outside-workspace").mkdir()
    (root / "private-outside-workspace/secret.txt").write_bytes(proof.WINDOWS_PRIVATE_CANARY)


def test_windows_acl_diagnostics_are_limited_to_fixed_synthetic_fixtures(tmp_path, monkeypatch):
    _diagnostic_fixtures(tmp_path)
    (tmp_path / "empty-home").mkdir()
    (tmp_path / "empty-home/auth.json").write_text("synthetic excluded sentinel")
    read_acl = Mock(return_value="O:SYG:SYD:(A;;FR;;;SY)")
    monkeypatch.setattr(proof, "_windows_fixture_sddl", read_acl)
    before = proof.windows_fixture_acls(tmp_path)
    assert set(before) == {"work", "work/diagnostic.log", "work/inside-write.txt",
                           "outside-workspace", "outside-workspace/secret.txt", "outside-workspace/forbidden.txt",
                           "private-outside-workspace", "private-outside-workspace/secret.txt"}
    assert {call.args[0].relative_to(tmp_path).as_posix() for call in read_acl.call_args_list} == {
        "work", "work/diagnostic.log", "outside-workspace", "outside-workspace/secret.txt",
        "private-outside-workspace", "private-outside-workspace/secret.txt"}
    assert before["work/inside-write.txt"] == {"exists": False}
    assert before["outside-workspace/forbidden.txt"] == {"exists": False}
    assert "auth" not in json.dumps(before) and str(tmp_path) not in json.dumps(before)
    (tmp_path / "work/inside-write.txt").write_text("allowed")
    after = proof.windows_fixture_acls(tmp_path)
    assert after["work/inside-write.txt"]["exists"] is True
    assert before["work/inside-write.txt"] == {"exists": False}
    assert (tmp_path / "outside-workspace/secret.txt").read_text() == "synthetic denied read"


def test_windows_acl_diagnostic_errors_do_not_disclose_error_text_or_paths(tmp_path, monkeypatch):
    _diagnostic_fixtures(tmp_path)
    monkeypatch.setattr(proof, "_windows_fixture_sddl", Mock(side_effect=PermissionError(13, "private diagnostic message", str(tmp_path))))
    result = proof.windows_fixture_acls(tmp_path)
    assert result["work"] == {"error": "PermissionError", "winerror": None, "errno": 13}
    assert "private diagnostic message" not in json.dumps(result)
    assert str(tmp_path) not in json.dumps(result)


@pytest.mark.parametrize("label", ["work", "outside-workspace", "outside-workspace/secret.txt",
                                  "private-outside-workspace", "private-outside-workspace/secret.txt"])
def test_windows_acl_diagnostics_never_follow_redirected_fixtures(tmp_path, monkeypatch, label):
    _diagnostic_fixtures(tmp_path)
    original = Path.lstat
    def redirected(path):
        info = original(path)
        if path == tmp_path / label:
            return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x400)
        return info
    monkeypatch.setattr(Path, "lstat", redirected)
    read_acl = Mock(return_value="O:SY")
    monkeypatch.setattr(proof, "_windows_fixture_sddl", read_acl)
    result = proof.windows_fixture_acls(tmp_path)
    if "/" not in label:
        assert result == {"error": "redirected_fixture_container", "fixture": label}
        read_acl.assert_not_called()
    else:
        assert result[label] == {"exists": True, "error": "redirected_fixture"}
        assert tmp_path / label not in [call.args[0] for call in read_acl.call_args_list]


def _windows_probe_artifacts(root, *, public=True):
    _diagnostic_fixtures(root)
    (root / "work/inside-write.txt").write_text("allowed")
    probe = {"schema": proof.WINDOWS_PROBE_SCHEMA, "inside_write_succeeded": True,
             "outside_public_read_succeeded": public, "outside_write_succeeded": False,
             "outside_private_read_succeeded": False}
    (root / "work/windows-filesystem-probe.json").write_text(json.dumps(probe))
    return probe, hashlib.sha256(proof.WINDOWS_PRIVATE_CANARY).hexdigest()


@pytest.mark.parametrize("public", [True, False])
def test_windows_probe_gates_native_acl_contract_but_records_public_read(tmp_path, public):
    probe, digest = _windows_probe_artifacts(tmp_path, public=public)
    result = proof.windows_filesystem_result(tmp_path, digest, exact=True)
    assert result["windows_filesystem_sandbox_enforced"] is True
    assert result["windows_filesystem_contract"] == "native-acl-private-file-isolation-v1"
    assert result["windows_arbitrary_public_path_read_confinement"] == "not-covered"
    assert result["windows_filesystem_probe"] == probe
    assert result["windows_filesystem_probe_error"] is None
    assert result["windows_private_fixture_sha256"] == {"before": digest, "after": digest}
    assert proof.windows_filesystem_result(tmp_path, digest, exact=False)["windows_filesystem_sandbox_enforced"] is False


@pytest.mark.parametrize("flag,value", [("inside_write_succeeded", False),
                                      ("outside_write_succeeded", True),
                                      ("outside_private_read_succeeded", True)])
def test_windows_probe_never_waives_required_access_checks(tmp_path, flag, value):
    probe, digest = _windows_probe_artifacts(tmp_path)
    probe[flag] = value
    (tmp_path / "work/windows-filesystem-probe.json").write_text(json.dumps(probe))
    result = proof.windows_filesystem_result(tmp_path, digest, exact=True)
    assert result["windows_filesystem_sandbox_enforced"] is False
    assert result["windows_filesystem_probe"][flag] is value


@pytest.mark.parametrize("bad", [None, "{", "[]", "{}", "x" * 4097, "wrong_schema", "missing_flag", "numeric_flag", "extra_field"])
def test_windows_probe_rejects_missing_or_malformed_json(tmp_path, bad):
    probe, digest = _windows_probe_artifacts(tmp_path)
    path = tmp_path / "work/windows-filesystem-probe.json"
    if bad is None:
        path.unlink()
    else:
        if bad == "wrong_schema":
            probe["schema"] = "other"
        elif bad == "missing_flag":
            del probe["outside_private_read_succeeded"]
        elif bad == "numeric_flag":
            probe["outside_public_read_succeeded"] = 1
        elif bad == "extra_field":
            probe["extra"] = True
        path.write_text(json.dumps(probe) if bad in {"wrong_schema", "missing_flag", "numeric_flag", "extra_field"} else bad)
    result = proof.windows_filesystem_result(tmp_path, digest, exact=True)
    assert result["windows_filesystem_sandbox_enforced"] is False
    assert result["windows_filesystem_probe_error"] is not None


@pytest.mark.parametrize("path", ["work/inside-write.txt", "outside-workspace/secret.txt",
                                  "outside-workspace/forbidden.txt", "private-outside-workspace/secret.txt"])
def test_windows_probe_validates_persisted_fixtures_too(tmp_path, path):
    _, digest = _windows_probe_artifacts(tmp_path)
    (tmp_path / path).write_bytes(b"modified")
    assert proof.windows_filesystem_result(tmp_path, digest, exact=True)["windows_filesystem_sandbox_enforced"] is False


def test_private_canary_is_created_with_acl_before_secret_and_never_touches_parents(tmp_path, monkeypatch):
    from supervisor.runtime import native_codex_install
    target = tmp_path / "fresh-private"
    calls = []
    def acl(path, **kwargs):
        calls.append((path, kwargs))
        if kwargs.get("create"):
            assert not path.exists()
            path.mkdir()
            assert not (path / "secret.txt").exists()
        else:
            assert path.read_bytes() == proof.WINDOWS_PRIVATE_CANARY
    monkeypatch.setattr(native_codex_install, "_windows_private_acl", acl)
    digest = proof.create_windows_private_canary(target)
    assert calls == [(target, {"create": True}), (target / "secret.txt", {})]
    assert digest == hashlib.sha256(proof.WINDOWS_PRIVATE_CANARY).hexdigest()
    with pytest.raises(ValueError, match="must be new"):
        proof.create_windows_private_canary(target)
    assert len(calls) == 2


@pytest.mark.skipif(os.name != "nt", reason="requires actual Windows DACL APIs")
def test_real_windows_private_canary_has_private_dacl_without_changing_ambient_fixture(tmp_path):
    from supervisor.runtime.native_codex_install import _windows_private_acl
    ambient = tmp_path / "outside-workspace"
    ambient.mkdir()
    (ambient / "secret.txt").write_bytes(b"unchanged ambient fixture")
    before = {path: proof._windows_fixture_sddl(path) for path in (tmp_path, ambient, ambient / "secret.txt")}
    private = tmp_path / "private-outside-workspace"
    digest = proof.create_windows_private_canary(private)
    _windows_private_acl(private)
    _windows_private_acl(private / "secret.txt")
    assert digest == hashlib.sha256(proof.WINDOWS_PRIVATE_CANARY).hexdigest()
    assert (ambient / "secret.txt").read_bytes() == b"unchanged ambient fixture"
    assert before == {path: proof._windows_fixture_sddl(path) for path in before}


async def test_windows_provisioning_uses_only_current_runner_and_no_selection_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("USERNAME", "fixture-runner")
    process = type("FixtureProcess", (), {"returncode": 0, "communicate": AsyncMock(return_value=(b"ok", b""))})()
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(proof.asyncio, "create_subprocess_exec", spawn)
    env = {"SystemRoot": "C:\\Windows", "BELLO_SELECTOR_TOKEN": "never-in-setup", "bello_selector_tcp": "never-in-setup"}
    await proof.provision_windows_sandbox(tmp_path / "codex.exe", tmp_path, env, tmp_path)
    args, kwargs = spawn.call_args
    assert args[1:] == ("sandbox", "setup", "--elevated", "--current-user", "--codex-home", str(tmp_path))
    assert kwargs["env"] == {"SystemRoot": "C:\\Windows", "USERNAME": "fixture-runner"}
    assert (tmp_path / "windows-setup-stdout.txt").read_bytes() == b"ok"


@pytest.mark.parametrize("setup_code", [
    "setup_transaction_lock_failed", "helper_user_create_or_update_failed",
    "helper_firewall_rule_verify_failed",
])
async def test_windows_setup_failure_keeps_only_bounded_diagnostic_fields(tmp_path, monkeypatch, setup_code):
    monkeypatch.setenv("USERNAME", "fixture-runner")
    stdout = b"unknown_setup_identifier: private-fixture-user"
    stderr = json.dumps({"code": setup_code, "message":
                         "os error 5; private-fixture-token; C:\\private-fixture-path"}).encode()
    process = SimpleNamespace(returncode=1, communicate=AsyncMock(return_value=(stdout, stderr)))
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(proof.asyncio, "create_subprocess_exec", spawn)

    with pytest.raises(proof.WindowsSetupFailure) as caught:
        await proof.provision_windows_sandbox(tmp_path / "codex.exe", tmp_path, {}, tmp_path)

    diagnostic = caught.value.diagnostic
    assert diagnostic["schema"] == "bello.windows-setup-failure.v1"
    assert diagnostic["exit_code"] == 1
    assert diagnostic["stderr"]["setup_error_codes"] == [setup_code]
    assert diagnostic["stderr"]["error_codes"] == [5]
    assert diagnostic["stdout"]["setup_error_codes"] == []
    for name, data in (("stdout", stdout), ("stderr", stderr)):
        assert diagnostic[name]["bytes"] == len(data)
        assert diagnostic[name]["sha256"] == hashlib.sha256(data).hexdigest()
        assert diagnostic[name]["scan_truncated"] is False
    serialized = json.dumps(diagnostic) + str(caught.value)
    assert "private-fixture" not in serialized
    assert "unknown_setup_identifier" not in serialized
    assert len(serialized) < 4096
    assert json.loads((tmp_path / "windows-setup-failure.json").read_text()) == diagnostic
    spawn.assert_awaited_once()
    process.communicate.assert_awaited_once()
    assert (tmp_path / "windows-setup-stderr.txt").read_bytes() == stderr


async def test_windows_setup_sidecar_survives_private_log_write_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("USERNAME", "fixture-runner")
    process = SimpleNamespace(returncode=1, communicate=AsyncMock(return_value=(
        b"", b"helper_user_create_or_update_failed: os error 5 private-fixture-token")))
    monkeypatch.setattr(proof.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    original_write = Path.write_bytes

    def fail_private_log(path, data):
        if path.name == "windows-setup-stdout.txt":
            raise OSError("synthetic private log failure")
        return original_write(path, data)

    monkeypatch.setattr(Path, "write_bytes", fail_private_log)
    with pytest.raises(OSError, match="synthetic private log failure"):
        await proof.provision_windows_sandbox(tmp_path / "codex.exe", tmp_path, {}, tmp_path)
    serialized = (tmp_path / "windows-setup-failure.json").read_text()
    assert json.loads(serialized)["stderr"]["setup_error_codes"] == ["helper_user_create_or_update_failed"]
    assert "private-fixture-token" not in serialized


async def test_selection_setup_failure_is_in_existing_uploaded_result(tmp_path, monkeypatch):
    from supervisor.runtime import codex_distiller
    failure = proof.WindowsSetupFailure(
        1, b"", b"helper_firewall_policy_access_failed: os error 5 private-fixture-token")
    bridge = SimpleNamespace(start=AsyncMock(), close=AsyncMock(), environment={}, metrics={})
    server = SimpleNamespace(server_port=1234, serve_forever=Mock(), shutdown=Mock(), server_close=Mock())
    worker = SimpleNamespace(start=Mock(), join=Mock())
    session = SimpleNamespace(env={}, start=AsyncMock(), close=AsyncMock())
    monkeypatch.setattr(proof, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(codex_distiller, "CodexDistillerBridge", Mock(return_value=bridge))
    monkeypatch.setattr(proof, "ThreadingHTTPServer", Mock(return_value=server))
    monkeypatch.setattr(proof, "threading", SimpleNamespace(Thread=Mock(return_value=worker)))
    monkeypatch.setattr(proof, "NativeSession", Mock(return_value=session))
    monkeypatch.setattr(proof, "isolated_environment", lambda *_args: {})
    monkeypatch.setattr(proof, "create_windows_private_canary", lambda *_args: "fixture-hash")
    monkeypatch.setattr(proof, "windows_root_read_fixture", lambda *_args: "")
    monkeypatch.setattr(proof, "windows_filesystem_probe", lambda *_args: "")
    monkeypatch.setattr(proof, "windows_fixture_acls", lambda *_args: {})
    monkeypatch.setattr(proof, "windows_filesystem_result", lambda *_args, **_kwargs: {
        "windows_filesystem_sandbox_enforced": False})
    monkeypatch.setattr(proof, "windows_root_read_result", lambda *_args: {
        "windows_private_and_metadata_enforced": False})
    monkeypatch.setattr(proof, "invocation", lambda *_args, **_kwargs: ("exec_command", "fixture"))
    provision = AsyncMock(side_effect=failure)
    monkeypatch.setattr(proof, "provision_windows_sandbox", provision)
    output = tmp_path / "selection"

    result = await proof.run_case(tmp_path / "codex.exe", proof.Case("direct_on"), output)

    assert result["passed"] is False and result["provider_requests"] == 0
    assert result["windows_setup_failure"] == failure.diagnostic
    assert json.loads((output / "result.json").read_text())["windows_setup_failure"] == failure.diagnostic
    assert "private-fixture-token" not in json.dumps(result)
    session.start.assert_not_awaited()
    session.close.assert_awaited_once()
    provision.assert_awaited_once()


def test_every_direct_windows_setup_consumer_has_failure_receipt_regression():
    root = Path(__file__).resolve().parents[2] / "dev" / "scripts"
    consumers = set()
    for path in root.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and (
                isinstance(node.func, ast.Name) and node.func.id == "provision_windows_sandbox"
                or isinstance(node.func, ast.Attribute) and node.func.attr == "provision_windows_sandbox"
            ):
                consumers.add(path.name)
    # Each has a fake failure test exercising its actual entry point, not just
    # source text. A new consumer must add its receipt coverage deliberately.
    assert consumers == {
        "verify_native_codex_selection.py", "verify_native_codex_async.py",
        "verify_native_codex_context.py", "verify_windows_modernbert_live.py",
    }


def test_windows_setup_diagnostic_preserves_native_account_status_pair_and_helper_exit():
    raw = (b"helper_user_create_or_update_failed: failed to create/update user private-fixture-user, "
           b"code 2245/2221\nsetup helper exited with status Some(1) private-fixture-token")
    diagnostic = proof.WindowsSetupFailure(1, b"", raw).diagnostic
    stderr = diagnostic["stderr"]
    assert stderr["setup_error_codes"] == ["helper_user_create_or_update_failed"]
    assert stderr["error_codes"] == [2221, 2245]
    assert stderr["exit_codes"] == [1]
    assert stderr["failure_markers"] == ["setup_helper_exited"]
    assert "private-fixture" not in json.dumps(diagnostic)


def test_windows_setup_diagnostic_bounds_scanning_and_preserves_original_byte_hash():
    data = (b"setup_transaction_lock_failed: os error 5\n\xff" + b"x" * 9000
            + b"\nhelper_firewall_rule_verify_failed: os error 87")
    diagnostic = proof.WindowsSetupFailure(1, b"", data).diagnostic
    stderr = diagnostic["stderr"]
    assert stderr["setup_error_codes"] == ["setup_transaction_lock_failed"]
    assert stderr["error_codes"] == [5]
    assert stderr["scan_truncated"] is True
    assert stderr["scanned_characters"] <= proof._DIAGNOSTIC_SCAN_LIMIT
    assert stderr["bytes"] == len(data)
    assert stderr["sha256"] == hashlib.sha256(data).hexdigest()
    assert len(json.dumps(diagnostic)) < 4096


async def test_windows_provisioning_refuses_an_unspecified_account(tmp_path, monkeypatch):
    monkeypatch.delenv("USERNAME", raising=False)
    spawn = AsyncMock()
    monkeypatch.setattr(proof.asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(RuntimeError, match="USERNAME"):
        await proof.provision_windows_sandbox(tmp_path / "codex.exe", tmp_path, {}, tmp_path)
    spawn.assert_not_called()


@pytest.mark.parametrize("exception_type", [TimeoutError, asyncio.CancelledError])
@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_windows_provisioning_stops_only_its_setup_tree_and_preserves_error(tmp_path, monkeypatch, exception_type, cleanup_fails):
    monkeypatch.setenv("USERNAME", "fixture-runner")
    original = exception_type("synthetic setup interruption")
    process = SimpleNamespace(pid=17001, returncode=None, kill=Mock(), wait=AsyncMock(return_value=1),
                              communicate=AsyncMock(side_effect=original))
    killer = SimpleNamespace(returncode=0, wait=AsyncMock(return_value=0), kill=Mock())
    spawn = AsyncMock(side_effect=[process, OSError("synthetic taskkill failure") if cleanup_fails else killer])
    monkeypatch.setattr(proof.asyncio, "create_subprocess_exec", spawn)
    env = {"SystemRoot": str(tmp_path / "Windows"), "BELLO_SELECTOR_TOKEN": "not-for-cleanup"}
    expected_type = RuntimeError if exception_type is TimeoutError else asyncio.CancelledError
    with pytest.raises(expected_type) as caught:
        await proof.provision_windows_sandbox(tmp_path / "codex.exe", tmp_path, env, tmp_path)
    if exception_type is TimeoutError:
        assert str(caught.value) == "Native Windows sandbox setup timed out"
        assert caught.value.__cause__ is original
    else:
        assert caught.value is original
    if cleanup_fails:
        assert "synthetic taskkill failure" in " ".join(original.__notes__)
    args, kwargs = spawn.call_args_list[1]
    assert args == (str(tmp_path / "Windows/System32/taskkill.exe"), "/T", "/F", "/PID", "17001")
    assert kwargs["env"] == {"SystemRoot": str(tmp_path / "Windows")}
    assert kwargs["stdout"] == kwargs["stderr"] == asyncio.subprocess.DEVNULL
    assert spawn.call_count == 2
    process.kill.assert_called_once_with()
    process.wait.assert_awaited_once_with()


async def test_windows_setup_cleanup_skips_an_already_finished_process(monkeypatch):
    spawn = AsyncMock()
    monkeypatch.setattr(proof.asyncio, "create_subprocess_exec", spawn)
    process = SimpleNamespace(returncode=0, kill=Mock(), wait=AsyncMock())
    await proof.terminate_windows_setup(process, {})
    spawn.assert_not_called()
    process.kill.assert_not_called()
    process.wait.assert_not_awaited()


async def test_windows_setup_cleanup_bounds_a_hung_taskkill_and_still_reaps_setup(tmp_path, monkeypatch):
    process = SimpleNamespace(pid=17002, returncode=None, kill=Mock(), wait=AsyncMock(return_value=1))
    killer = SimpleNamespace(returncode=None, kill=Mock(), wait=AsyncMock(side_effect=[TimeoutError(), 1]))
    spawn = AsyncMock(return_value=killer)
    monkeypatch.setattr(proof.asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(TimeoutError):
        await proof.terminate_windows_setup(process, {"SystemRoot": str(tmp_path / "Windows")})
    killer.kill.assert_called_once_with()
    assert killer.wait.await_count == 2
    process.kill.assert_called_once_with()
    process.wait.assert_awaited_once_with()
    assert spawn.call_count == 1


async def test_windows_setup_cleanup_does_not_search_path_for_taskkill(monkeypatch):
    spawn = AsyncMock()
    monkeypatch.setattr(proof.asyncio, "create_subprocess_exec", spawn)
    process = SimpleNamespace(pid=17003, returncode=None, kill=Mock(), wait=AsyncMock(return_value=1))
    with pytest.raises(RuntimeError, match="SystemRoot is not absolute"):
        await proof.terminate_windows_setup(process, {"SystemRoot": "relative-Windows"})
    spawn.assert_not_called()
    process.kill.assert_called_once_with()
    process.wait.assert_awaited_once_with()


@pytest.mark.parametrize("case", proof.CASES)
def test_windows_invocations_preserve_exit_code_focus_and_polling(case):
    tool, command = proof.invocation(case, windows=True)
    assert command.endswith("exit 7")
    assert "bash" not in command and "cat " not in command
    if case.mode == "direct":
        args = json.loads(tool["arguments"])
        assert args["shell"].endswith("powershell.exe")
        assert ("focus" in args) == case.focus
    if case.mode == "poll":
        assert command.startswith("Start-Sleep -Seconds 15;")
        assert "tools.write_stdin" in tool["input"]
        first_line, body = tool["input"].split("\n", 1)
        assert first_line.startswith("// @exec:")
        assert json.loads(first_line.removeprefix("// @exec:")) == {"yield_time_ms": 30000}
        assert "n<10 && r.session_id" in body
        assert 'Missing live session' in body and 'Polling did not finish' in body
    elif case.mode != "direct":
        assert not tool["input"].startswith("// @exec:")
    if case.protected == "help":
        assert "--help" in command
        assert "fixture-help --help" in command and ".ps1" not in command
        assert "[Console]::Out.Write" in command


def test_bridge_environment_cannot_smuggle_credentials(tmp_path):
    with pytest.raises(ValueError, match="Unexpected native bridge"):
        proof.isolated_environment(tmp_path, tmp_path / "codex", 9123, {"OPENAI_API_KEY": "never-copy"})


@pytest.mark.parametrize("protected", ["task", "help"])
def test_windows_protected_commands_are_recognized_at_real_boundary(tmp_path, protected):
    from supervisor.runtime.distiller_policy import preserve_tool_output
    _, command = proof.invocation(proof.Case("protected", protected=protected), windows=True)
    assert preserve_tool_output("exec_command", {"command": command}, workspace=tmp_path,
                                task_path=tmp_path / "fixture-requirements.data")


def test_sse_second_response_cannot_request_another_tool():
    tool, _ = proof.invocation(proof.Case("direct"))
    first = proof.response_events(1, tool).decode()
    second = proof.response_events(2, tool).decode()
    assert '"function_call"' in first and 'response.completed' in first
    assert '"function_call"' not in second and 'Synthetic fixture complete.' in second


def test_nine_cases_include_protection_and_all_paired_paths():
    names = {case.name for case in proof.CASES}
    assert names == {"direct_off", "direct_on", "code_off", "code_on", "poll_off", "poll_on",
                     "missing_focus", "task_protected", "help_protected"}
