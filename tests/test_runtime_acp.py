"""The ACP engine against a scripted fake ACP agent over real pipes (made-up data only).

The fake agent (tests/support/fake_acp_agent.py) starts Bello's real stdio MCP
server from ``session/new``, so tool calls travel the whole way: harness ->
MCP shim -> private socket -> RuntimeClient -> ToolHost -> sandbox.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys

import pytest

from supervisor.appserver import AppServerError
from supervisor.runtime.acp import AcpBackend
from supervisor.runtime.acp_harness import AuthStatus, HARNESSES, harness_for_provider, opencode_status
from supervisor.runtime.client import RuntimeClient
from supervisor.runtime.models import parse_model_selection


FAKE_AGENT = Path(__file__).parent / "support" / "fake_acp_agent.py"


class Harness:
    def __init__(self, tmp_path: Path):
        self.root = tmp_path / "project"
        self.workspace = tmp_path / "workspace"
        self.root.mkdir()
        self.workspace.mkdir()
        self.log = tmp_path / "agent-log.jsonl"
        self.script = tmp_path / "agent-script.json"
        self.script.write_text("[]")
        self.notifications: list[dict] = []
        self.client: RuntimeClient | None = None
        self.backend: AcpBackend | None = None
        self.env_overrides: dict[str, str] = {}

    async def start(self, script: list | None = None, *, signed_in: bool = True, nnc=None, **env: str) -> RuntimeClient:
        if script is not None:
            self.script.write_text(json.dumps(script))
        self.env_overrides.update(env)

        async def note(message):
            self.notifications.append({"method": message.method, "params": message.params})

        client = RuntimeClient(cwd=self.root, notification_handler=note, state_dir=self.root / ".bello-state")
        client.configure_run(windows_native_root_read=True, **({"no_need_for_context": nnc} if nnc else {}))
        await client.start()
        import os
        environment = {**os.environ, "FAKE_ACP_LOG": str(self.log), "FAKE_ACP_SCRIPT": str(self.script),
                       **self.env_overrides}
        backend = AcpBackend(
            client.state_dir / "acp", emit=lambda raw: client._emit(raw, engine="acp"),
            tool_handler=client._call_tool, environment=environment,
            commands={"claude": [sys.executable, "-I", str(FAKE_AGENT)]},
            sign_in=lambda spec, env: AuthStatus(signed_in, "max" if signed_in else None,
                                                 detail="" if signed_in else "not signed in"),
        )
        backend.activity_observer = client._observe
        client._engines["acp"] = backend
        self.client, self.backend = client, backend
        return client

    def traffic(self, method: str | None = None) -> list[dict]:
        if not self.log.exists():
            return []
        rows = [json.loads(line) for line in self.log.read_text().splitlines() if line.strip()]
        return [row for row in rows if method is None or row.get("method") == method]

    async def thread(self, *, model: str = "acp-claude/fake-small", role: str | None = "coder", **extra) -> str:
        params = {"cwd": str(self.workspace), "runtimeWorkspaceRoots": [str(self.workspace)], "model": model,
                  "sandbox": "workspace-write", "approvalPolicy": "never", **extra}
        if role is not None:
            params["belloRole"] = role
        response = await self.client.thread_start(params)
        return response["thread"]["id"]

    async def turn(self, thread_id: str, text: str, **extra) -> dict:
        response = await self.client.turn_start({"threadId": thread_id, "input": [{"type": "text", "text": text}],
                                                 **extra})
        turn_id = response["turn"]["id"]
        message = await self.client.wait_for_notification(
            lambda m: m.method == "turn/completed" and m.params.get("turnId") == turn_id, timeout=60)
        return message.params["turn"]

    async def stop(self):
        if self.client is not None:
            await self.client.stop()


@pytest.fixture
async def acp(tmp_path):
    harness = Harness(tmp_path)
    yield harness
    await harness.stop()


def agent_texts(turn: dict) -> list[str]:
    return [item["text"] for item in turn.get("items", []) if item.get("type") == "agentMessage"]


def test_acp_model_ids_never_reach_pi():
    selection = parse_model_selection("acp-opencode/openai/gpt-5.5")
    assert (selection.engine, selection.provider, selection.model) == ("acp", "acp-opencode", "openai/gpt-5.5")
    assert selection.billing_route == "subscription"
    # A misspelled harness still belongs to the ACP engine, which refuses it; it never falls to Pi.
    assert parse_model_selection("acp-opencod/openai/gpt-5.5").engine == "acp"
    with pytest.raises(KeyError):
        harness_for_provider("acp-opencod")
    # Pi's OpenCode providers keep their API-key meaning.
    assert parse_model_selection("opencode/big-pickle").engine == "pi"
    assert parse_model_selection("opencode-go/kimi-k2").billing_route == "provider-api"
    assert {spec.provider for spec in HARNESSES.values()} == {"acp-claude", "acp-opencode", "acp-antigravity"}


def test_opencode_sign_in_parsing_reads_types_never_secrets():
    output = ("\x1b[2m┌  Credentials ~/.local/share/opencode/auth.json\x1b[0m\n"
              "│\n●  OpenAI oauth\n│\n●  Anthropic api\n│\n●  OpenCode Go api\n│\n└  3 credentials\n\n"
              "┌  Environment\n│\n●  OpenRouter OPENROUTER_API_KEY\n└  1 environment variable\n")
    status = opencode_status(output)
    assert status.signed_in
    # OAuth logins and OpenCode Go (a subscription) count; an Anthropic API key does not.
    assert status.subscription_providers == frozenset({"openai", "opencode-go"})
    assert not opencode_status("┌  Credentials x\n└  0 credentials\n").signed_in


async def test_coder_turn_uses_only_bellos_tools_through_mcp(acp):
    await acp.start([[
        {"say": "Starting."},
        {"tool": "write_file", "arguments": {"path": "notes.txt", "content": "made-up line\n"}},
        {"tool": "read_file", "arguments": {"path": "notes.txt"}},
        {"usage": {"used": 1200, "size": 200000}},
        {"say": "Done."},
        {"prompt_usage": {"inputTokens": 10, "outputTokens": 5, "totalTokens": 15, "cachedReadTokens": 3}},
    ]])
    thread_id = await acp.thread(effort="high")
    turn = await acp.turn(thread_id, "Write the notes file.")
    assert turn["status"] == "completed", turn
    assert (acp.workspace / "notes.txt").read_text() == "made-up line\n"
    texts = agent_texts(turn)
    assert texts[0] == "Starting."
    assert any("read_file error=False said:" in text and "made-up line" in text for text in texts)
    # The harness's usage covers the whole turn for this harness spec; nothing is estimated.
    assert turn["usage"] == {"input": 10, "output": 5, "totalTokens": 15, "cacheRead": 3}
    new = acp.traffic("session/new")[0]["params"]
    assert new["cwd"] == str(acp.workspace)
    [server] = new["mcpServers"]
    assert server["name"] == "bello" and server["args"][-1].endswith("acp_mcp.py")
    assert new["_meta"]["claudeCode"]["options"]["tools"] == []
    assert new["_meta"]["claudeCode"]["options"]["settingSources"] == []
    assert new["systemPrompt"]["mode"] == "append"
    assert "Use only the tools of the MCP server" in new["systemPrompt"]["content"][0]["text"]
    tools = next(row for row in acp.traffic() if "mcp_tools" in row)["mcp_tools"]
    assert "exec_command" in tools and "write_file" in tools
    settings = [(row["params"]["configId"], row["params"]["value"]) for row in acp.traffic("session/set_config_option")]
    assert ("effort", "high") in settings and ("mode", "default") in settings
    # Tool items come from Bello's tool host, like every other engine.
    started = [n for n in acp.notifications if n["method"] == "item/started"]
    assert {n["params"]["item"]["type"] for n in started} >= {"fileChange", "fileRead"}


async def test_permission_requests_allow_only_bellos_tools(acp):
    await acp.start([[
        {"permission": {"title": "mcp__bello__exec_command", "kind": "execute"}},
        {"permission": {"title": "Bash", "kind": "execute"}},
    ]])
    thread_id = await acp.thread()
    turn = await acp.turn(thread_id, "Ask twice.")
    texts = agent_texts(turn)
    assert '"optionId": "allow-once"' in texts[0]
    assert '"optionId": "reject-once"' in texts[1]


async def test_short_calls_share_a_warm_process_and_get_no_tools(acp):
    await acp.start([[{"say": "first"}], [{"say": "second"}]])
    first = await acp.thread(role="runtime")
    turn = await acp.turn(first, "Short question one.")
    assert agent_texts(turn) == ["first"]
    second = await acp.thread(role="describer")
    turn = await acp.turn(second, "Short question two.")
    assert agent_texts(turn) == ["second"]
    initialize = acp.traffic("initialize")
    news = acp.traffic("session/new")
    assert len(initialize) == 1, "one warm process serves both short calls"
    assert len(news) == 2 and all(row["params"]["mcpServers"] == [] for row in news)
    assert "Do not use any tool" in news[0]["params"]["systemPrompt"]["content"][0]["text"]


async def test_a_short_call_that_runs_its_own_tool_fails(acp):
    await acp.start([[{"foreign_tool": "Bash"}, {"say": "{}"}]])
    thread_id = await acp.thread(role="runtime")
    turn = await acp.turn(thread_id, "Decide.")
    assert turn["status"] == "failed"
    assert "used its own tool during a tool-less call (Bash)" in turn["error"]["message"]


async def test_structured_output_is_validated_and_repaired_once(acp):
    schema = {"type": "object", "properties": {"verdict": {"type": "string", "enum": ["yes", "no"]}},
              "required": ["verdict"], "additionalProperties": False}
    await acp.start([[{"say": "I think yes."}], [{"say": "```json\n{\"verdict\": \"yes\"}\n```"}]])
    thread_id = await acp.thread(role="runtime")
    turn = await acp.turn(thread_id, "Is it done?", outputSchema=schema)
    assert turn["status"] == "completed"
    assert agent_texts(turn)[-1] == '{"verdict":"yes"}'
    prompts = acp.traffic("session/prompt")
    assert "JSON Schema" in prompts[0]["params"]["prompt"][-1]["text"]
    assert "not a valid JSON object" in prompts[1]["params"]["prompt"][-1]["text"]


async def test_structured_output_fails_clearly_after_one_retry(acp):
    schema = {"type": "object", "properties": {"verdict": {"type": "string"}}, "required": ["verdict"]}
    await acp.start([[{"say": "no json"}], [{"say": "still none"}]])
    thread_id = await acp.thread(role="runtime")
    turn = await acp.turn(thread_id, "Is it done?", outputSchema=schema)
    assert turn["status"] == "failed"
    assert turn["error"]["belloFailureKind"] == "output_schema_validation"
    assert len(acp.traffic("session/prompt")) == 2


async def test_sign_in_and_limit_failures_are_classified(acp):
    await acp.start([[{"error": {"code": -32000, "message": "Authentication required"}}],
                     [{"error": {"code": -32603, "message": "Internal error: You have exhausted your quota"}}]])
    thread_id = await acp.thread()
    turn = await acp.turn(thread_id, "Go.")
    assert turn["status"] == "failed"
    assert turn["error"]["belloRouteFailure"] == "sign_in"
    assert "bello runtime login acp-claude" in turn["error"]["message"]
    turn = await acp.turn(thread_id, "Go again.")
    assert turn["error"]["belloRouteFailure"] == "subscription_limit"


async def test_not_signed_in_stops_before_any_session(acp):
    await acp.start(signed_in=False)
    with pytest.raises(AppServerError, match="not signed in"):
        await acp.thread()
    assert acp.traffic() == []


async def test_interrupt_cancels_the_prompt(acp):
    await acp.start([[{"say": "working"}, {"wait_cancel": True}]])
    thread_id = await acp.thread()
    response = await acp.client.turn_start({"threadId": thread_id, "input": [{"type": "text", "text": "Long."}]})
    turn_id = response["turn"]["id"]
    for _ in range(100):
        if acp.traffic("session/prompt"):
            break
        await asyncio.sleep(0.05)
    await acp.client.turn_interrupt(thread_id, turn_id)
    message = await acp.client.wait_for_notification(
        lambda m: m.method == "turn/completed" and m.params.get("turnId") == turn_id, timeout=30)
    assert message.params["turn"]["status"] == "interrupted"
    assert acp.traffic("session/cancel")


async def test_steering_is_delivered_as_the_next_prompt_of_the_turn(acp):
    await acp.start([[{"say": "first part"}, {"sleep": 0.5}], [{"echo_prompt": True}]])
    thread_id = await acp.thread()
    response = await acp.client.turn_start({"threadId": thread_id, "input": [{"type": "text", "text": "Start."}]})
    turn_id = response["turn"]["id"]
    await asyncio.sleep(0.2)
    await acp.client.turn_steer(thread_id, turn_id, "Also check the made-up config.")
    message = await acp.client.wait_for_notification(
        lambda m: m.method == "turn/completed" and m.params.get("turnId") == turn_id, timeout=30)
    assert agent_texts(message.params["turn"])[-1] == "Also check the made-up config."


async def test_unknown_usage_is_flagged_never_estimated(acp):
    await acp.start([[{"say": "no usage reported"}]])
    thread_id = await acp.thread()
    turn = await acp.turn(thread_id, "Go.")
    assert turn["usage"] == {} and turn["usageUnavailable"] is True


async def test_model_catalog_and_validation_come_from_acp_config_options(acp):
    await acp.start()
    listing = await acp.client.request("model/list", {"engines": ["acp"]})
    ids = {item["id"] for item in listing["data"]}
    assert {"acp-claude/fake-small", "acp-claude/fake-large"} <= ids
    entry = next(item for item in listing["data"] if item["id"] == "acp-claude/fake-large")
    assert entry["supportedReasoningEfforts"] == ["low", "medium", "high"]
    assert entry["billingRoute"] == "subscription"
    result = await acp.client.request("model/validate", {"model": "acp-claude/fake-large", "effort": "medium",
                                                         "belloRole": "coder"})
    assert result["valid"] is True
    with pytest.raises(AppServerError, match="does not offer effort"):
        await acp.client.request("model/validate", {"model": "acp-claude/fake-large", "effort": "max"})
    with pytest.raises(AppServerError, match="did not offer model"):
        await acp.client.request("model/validate", {"model": "acp-claude/unknown-model"})
    # Catalog discovery sends no prompt.
    assert acp.traffic("session/prompt") == []


async def test_a_new_session_after_restart_starts_from_bellos_record(acp, tmp_path):
    await acp.start([[{"tool": "write_file", "arguments": {"path": "a.txt", "content": "made-up\n"}},
                      {"say": "wrote a.txt"}]])
    thread_id = await acp.thread()
    turn = await acp.turn(thread_id, "Write a.txt.")
    assert turn["status"] == "completed"
    await acp.stop()
    acp.script.write_text(json.dumps([[{"echo_prompt": True}]]))
    client = await acp.start()
    await client.request("thread/resume", {"threadId": thread_id, "model": "acp-claude/fake-small"})
    turn = await acp.turn(thread_id, "Now continue.")
    text = agent_texts(turn)[-1]
    assert "Continue the active Bello task" in text and "write_file" in text and "Now continue." in text


async def test_no_need_for_context_continues_in_a_new_session_with_summary_and_tail(acp):
    from supervisor.project_config import NoNeedForContextConfig
    summary = "## Goals\nWrite the two made-up files.\n## Progress\nFirst file written; second written."
    await acp.start([
        {"when": "Conversation data to summarize", "steps": [{"say": summary}]},
        [{"say": "Writing."},
         {"usage": {"used": 700, "size": 100000}},  # the harness's own prompt is small here
         {"tool": "write_file", "arguments": {"path": "a.txt", "content": "alpha\n"}},
         {"usage": {"used": 5000, "size": 100000}},
         {"tool": "write_file", "arguments": {"path": "b.txt", "content": "beta\n"}},
         {"sleep": 0.3},
         {"say": "this line is never said"}],
        [{"echo_prompt": True}, {"prompt_usage": {"inputTokens": 30, "outputTokens": 10, "totalTokens": 40}}],
    ], nnc=NoNeedForContextConfig(enabled=True, threshold_tokens=2000, retain_tokens=400))
    thread_id = await acp.thread()
    turn = await acp.turn(thread_id, "Write a.txt and b.txt.")
    assert turn["status"] == "completed", turn
    # The cancelled prompt and the summary reported nothing: the reported sum is kept as a lower bound.
    assert turn["usage"] == {"input": 30, "output": 10, "totalTokens": 40} and turn["usageIncomplete"] is True
    assert (acp.workspace / "a.txt").read_text() == "alpha\n" and (acp.workspace / "b.txt").read_text() == "beta\n"
    receipts = [n["params"] for n in acp.notifications if n["method"] == "thread/contextCompacted"]
    assert len(receipts) == 1 and receipts[0]["engine"] == "acp"
    # Rounds: (prompt, text, write a), (its echo, write b), (its echo): the oldest is summarized.
    assert receipts[0]["summarizedRounds"] == 1 and receipts[0]["retainedRounds"] == 2
    texts = agent_texts(turn)
    assert "this line is never said" not in texts
    bootstrap = texts[-1]
    assert "Handoff summary of the earlier conversation" in bootstrap and "First file written" in bootstrap
    assert "b.txt" in bootstrap  # the retained round, verbatim
    assert acp.traffic("session/cancel")
    # Coder session, the summary's short session in the warm process, then the coder's new session.
    assert len(acp.traffic("session/new")) == 3
    summary_session = acp.traffic("session/new")[1]["params"]
    assert summary_session["mcpServers"] == []


class FakePi:
    """Stands in for the Pi engine (API billing) to observe an explicit fallback."""

    def __init__(self, client):
        self.client = client
        self.calls: list[tuple[str, dict]] = []

    async def request(self, method, params, timeout=30):
        self.calls.append((method, params))
        if method == "thread/start":
            return {"thread": {"id": params["threadId"]}}
        if method == "turn/start":
            turn = {"id": params["turnId"], "status": "completed",
                    "items": [{"id": "i1", "type": "agentMessage", "text": "continued on the API"}],
                    "usage": {"input": 7, "output": 3}}

            async def finish():
                await asyncio.sleep(0.05)
                await self.client._emit({"method": "turn/completed", "params": {
                    "threadId": params["threadId"], "turnId": params["turnId"], "turn": turn}}, engine="pi")
            asyncio.get_running_loop().create_task(finish())
            return {"turn": {"id": params["turnId"], "status": "inProgress"}}
        return {}

    async def stop(self):
        pass


async def test_a_subscription_limit_switches_visibly_to_the_configured_api_fallback(acp):
    await acp.start([[{"tool": "write_file", "arguments": {"path": "a.txt", "content": "made-up\n"}},
                      {"error": {"code": -32003, "message": "Quota exceeded",
                                 "data": {"errorKind": "rate_limit", "resetsAt": "2026-12-15T06:00:00Z"}}}]])
    pi = FakePi(acp.client)
    acp.client._engines["pi"] = pi
    acp.client.api_fallbacks = {("coder", "acp-claude/fake-small"): "anthropic/claude-haiku-4-5"}
    thread_id = await acp.thread()
    turn = await acp.turn(thread_id, "Write a.txt, then continue.")
    # The role's turn continued on the API fallback: one terminal event, the fallback's.
    assert turn["status"] == "completed" and agent_texts(turn) == ["continued on the API"]
    completed = [n for n in acp.notifications if n["method"] == "turn/completed"]
    assert len(completed) == 1
    [switch] = [n["params"] for n in acp.notifications if n["method"] == "thread/billingRouteChanged"]
    assert switch["reason"] == "subscription_limit"
    assert switch["from"] == {"engine": "acp", "provider": "acp-claude", "model": "acp-claude/fake-small",
                              "route": "subscription"}
    assert switch["to"]["model"] == "anthropic/claude-haiku-4-5" and switch["to"]["route"] == "provider-api"
    start = next(params for method, params in pi.calls if method == "thread/start")
    assert start["threadId"] == thread_id and start["model"] == "claude-haiku-4-5" and start["provider"] == "anthropic"
    turn_start = next(params for method, params in pi.calls if method == "turn/start")
    handoff = turn_start["input"][0]["text"]
    assert "ran on another model" in handoff and "write_file" in handoff
    assert turn_start["input"][-1]["text"] == "Write a.txt, then continue."
    # The thread now belongs to the fallback engine for the rest of the run.
    assert acp.client._threads[thread_id]["engine"] == "pi"
    assert acp.client.thread_identity(thread_id)["model"] == "anthropic/claude-haiku-4-5"


async def test_without_a_fallback_a_subscription_limit_stops_the_role(acp):
    await acp.start([[{"error": {"code": -32003, "message": "Quota exceeded"}}]])
    thread_id = await acp.thread()
    turn = await acp.turn(thread_id, "Go.")
    assert turn["status"] == "failed" and turn["error"]["belloRouteFailure"] == "subscription_limit"
    assert not [n for n in acp.notifications if n["method"] == "thread/billingRouteChanged"]


async def test_a_missing_sign_in_starts_the_role_on_its_fallback(acp):
    await acp.start(signed_in=False)
    pi = FakePi(acp.client)
    acp.client._engines["pi"] = pi
    acp.client.api_fallbacks = {("runtime", "acp-claude/fake-small"): "openrouter/made-up-model"}
    thread_id = await acp.thread(role="runtime")
    [switch] = [n["params"] for n in acp.notifications if n["method"] == "thread/billingRouteChanged"]
    assert switch["reason"] == "sign_in" and "turnId" not in switch
    assert acp.client._threads[thread_id]["qualifiedModel"] == "openrouter/made-up-model"
    turn = await acp.turn(thread_id, "Decide.")
    assert turn["status"] == "completed"
    assert acp.traffic() == []  # the harness was never started


def test_api_fallback_config_accepts_only_api_routes(tmp_path):
    from supervisor.project_config import ProjectConfigError, _api_fallback_config
    assert _api_fallback_config({"coder": "anthropic/claude-haiku-4-5", "describer": None}, path=tmp_path) == {
        "coder": "anthropic/claude-haiku-4-5"}
    for bad in ({"coder": "acp-claude/haiku"}, {"coder": "claude-code/claude-haiku-4-5"}, {"coder": "gpt-6-luna"},
                {"triage": "anthropic/claude-haiku-4-5"}, ["anthropic/x"]):
        with pytest.raises(ProjectConfigError):
            _api_fallback_config(bad, path=tmp_path)


async def test_a_checkpoint_that_cannot_reduce_is_skipped_not_looped(acp):
    from supervisor.project_config import NoNeedForContextConfig
    await acp.start([[
        {"say": "Reading."},
        {"usage": {"used": 9000, "size": 100000}},  # a large harness prompt against a small threshold
        {"tool": "write_file", "arguments": {"path": "a.txt", "content": "alpha\n"}},
        {"tool": "write_file", "arguments": {"path": "b.txt", "content": "beta\n"}},
        {"say": "Done."},
    ]], nnc=NoNeedForContextConfig(enabled=True, threshold_tokens=8000, retain_tokens=1000))
    thread_id = await acp.thread()
    turn = await acp.turn(thread_id, "Write two files.")
    assert turn["status"] == "completed" and agent_texts(turn)[-1] == "Done."
    skipped = [n["params"] for n in acp.notifications if n["method"] == "thread/contextCompactionFailed"]
    assert skipped and skipped[0]["category"] == "not_reducing"
    assert not [n for n in acp.notifications if n["method"] == "thread/contextCompacted"]
    assert len(acp.traffic("session/new")) == 1


def test_bello_tool_calls_are_recognized_in_every_harness_spelling(tmp_path):
    async def emit(_raw):
        return None
    backend = AcpBackend(tmp_path / "state", emit, tool_handler=emit, commands={"claude": ["true"]})
    record = {"harness": "antigravity", "tools": [{"name": "exec_command"}, {"name": "read_file"}]}
    for name in ("exec_command", "mcp__bello__exec_command", "bello_exec_command", "mcp_bello_read_file",
                 "mcp(bello/exec_command)", "Bello: exec_command"):
        assert backend._is_bello_tool(record, name), name
    assert backend._is_bello_tool(record, "call_mcp_tool", {"server": "bello", "tool": "read_file"})
    for name in ("run_command", "Bash", "read_file_outside", "mcp__other__exec_command", "write_file"):
        assert not backend._is_bello_tool(record, name), name
    assert not backend._is_bello_tool(record, "call_mcp_tool", {"server": "other", "tool": "read_file"})


async def test_preflight_starts_roles_on_their_fallback_when_the_harness_is_not_signed_in():
    from types import SimpleNamespace
    from supervisor.controller_parts.settings import Settings

    lines, progress, logs = [], [], []

    class Client:
        api_fallbacks = {("coder", "acp-claude/sonnet"): "anthropic/claude-sonnet-4-6"}
        required_models = ("acp-claude/sonnet", "gpt-6.2-sol")

        async def model_list(self):
            return {"data": [{"id": "anthropic/claude-sonnet-4-6", "qualifiedId": "anthropic/claude-sonnet-4-6"}]}

    ports = SimpleNamespace(client=Client(), tui=SimpleNamespace(render=lambda lane, text: lines.append(text)),
                            store=SimpleNamespace(append_text_locked=lambda path, text: progress.append(text),
                                                  append_raw_log=logs.append))
    settings = Settings(ports)
    error = AppServerError("Claude Agent (ACP): Claude Agent (ACP) is not signed in to a subscription (not signed in).")
    models, on_fallback = await settings._acp_sign_in_fallback(error)
    assert on_fallback == {"acp-claude/sonnet": ["anthropic/claude-sonnet-4-6"]}
    assert ports.client.required_models == ("gpt-6.2-sol", "anthropic/claude-sonnet-4-6")
    assert any(item["id"] == "acp-claude/sonnet" and item["startsOnApiFallback"] for item in models["data"])
    assert "billed to the API provider" in lines[0] and progress and logs[0]["type"] == "billing_route_preflight"
    # Another failure, or an ACP role without a fallback, keeps the original error.
    with pytest.raises(AppServerError):
        await settings._acp_sign_in_fallback(AppServerError("network down"))
    ports.client.required_models = ("acp-claude/sonnet", "acp-claude/haiku")
    with pytest.raises(AppServerError):
        await settings._acp_sign_in_fallback(error)


async def test_idle_thread_processes_are_capped(acp, monkeypatch):
    import supervisor.runtime.acp as acp_module
    monkeypatch.setattr(acp_module, "MAX_IDLE_PROCESSES", 1)
    await acp.start([[{"say": "one"}], [{"say": "two"}], [{"say": "three"}]])
    first = await acp.thread()
    await acp.turn(first, "First.")
    second = await acp.thread()
    await acp.turn(second, "Second.")
    assert set(acp.backend._live) == {second}, "the least recently used idle process is closed"
    turn = await acp.turn(first, "First again.")
    assert turn["status"] == "completed" and len(acp.traffic("initialize")) == 3


async def test_a_missing_harness_is_named_only_when_a_selected_model_needs_it(acp):
    await acp.start()
    listing = await acp.client.request("model/list", {"engines": ["acp"], "optionalEngines": True})
    assert "unavailableEngines" not in listing  # discovery: only installed harnesses are listed, quietly
    acp.client.required_models = ("acp-opencode/openai/gpt-5.5",)
    with pytest.raises(AppServerError, match=r"OpenCode \(ACP\) is not installed \(opencode not found\)"):
        await acp.client.request("model/list", {})


async def test_a_run_checks_only_the_harnesses_its_models_use(acp):
    # The fake "opencode" is installed but not signed in; a run on acp-claude must not depend on it.
    await acp.start()
    acp.backend._commands["opencode"] = acp.backend._commands["claude"]
    acp.backend._sign_in = lambda spec, env: AuthStatus(spec.id == "claude", "max" if spec.id == "claude" else None,
                                                        detail="" if spec.id == "claude" else "not signed in")
    acp.client.required_models = ("acp-claude/fake-small",)
    listing = await acp.client.request("model/list", {})
    assert {item["harness"] for item in listing["data"]} == {"claude"}
    acp.client.required_models = ("acp-opencode/openai/gpt-5.5",)
    with pytest.raises(AppServerError, match="OpenCode .ACP. is not signed in"):
        await acp.client.request("model/list", {})
