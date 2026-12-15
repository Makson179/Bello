"""A scripted fake ACP agent (protocol version 1) for offline tests.

It speaks newline-delimited JSON-RPC on stdin/stdout like a real harness in ACP
mode, starts the stdio MCP servers it is given in ``session/new`` and calls
their tools when its script says so.  Everything it receives is appended to
``FAKE_ACP_LOG`` (one JSON object per line) so tests can inspect the exact
protocol traffic.  The script (``FAKE_ACP_SCRIPT``, a JSON file) lists one
entry per ``session/prompt``; each entry is a list of steps:

  {"say": "text"}                       agent_message_chunk
  {"tool": NAME, "arguments": {...}}    MCP tools/call through the session's server; result text is said back
  {"usage": {"used": N, "size": M}}     usage_update
  {"permission": {"title": T}}          session/request_permission, the outcome is said back
  {"foreign_tool": T}                   a tool of the agent's own (not Bello's) that ran: tool_call, completed
  {"refused_tool": T}                   the agent asks permission for its own tool T; refused, it reports it failed
  {"error": {"code": C, "message": M}}  answer the prompt with a JSON-RPC error
  {"stop": REASON}                      answer with this stop reason (default end_turn)
  {"wait_cancel": true}                 block until session/cancel, then answer "cancelled"
  {"echo_prompt": true}                 say the received prompt text back
  {"prompt_usage": {...}}               PromptResponse.usage
  {"exit": CODE}                        exit the process immediately

Entries may be {"when": SUBSTRING, "steps": [...]} to match a prompt by its text.
At start it logs its arguments and working directory ({"argv": [...], "cwd": ...}); with
FAKE_ACP_REJECT_ARG set it exits at once when that argument is present (an unsupported flag).
Made-up data only.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid


LOG = os.environ.get("FAKE_ACP_LOG")
SCRIPT_PATH = os.environ.get("FAKE_ACP_SCRIPT")
SYSTEM_PROMPT = os.environ.get("FAKE_ACP_SYSTEM_PROMPT", "1") == "1"
AUTH_FAIL = os.environ.get("FAKE_ACP_AUTH_FAIL") == "1"
MODELS = json.loads(os.environ.get("FAKE_ACP_MODELS", '["fake-small", "fake-large"]'))
EFFORTS = json.loads(os.environ.get("FAKE_ACP_EFFORTS", '["low", "medium", "high"]'))

out_lock = threading.Lock()
log_lock = threading.Lock()
script_lock = threading.Lock()
pending: dict[int, dict] = {}
pending_events: dict[int, threading.Event] = {}
sessions: dict[str, dict] = {}
sequence = [1000]


def log(entry: dict) -> None:
    if not LOG:
        return
    with log_lock, open(LOG, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")


def send(message: dict) -> None:
    with out_lock:
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()


def load_script() -> list:
    if not SCRIPT_PATH or not os.path.exists(SCRIPT_PATH):
        return []
    with open(SCRIPT_PATH, encoding="utf-8") as handle:
        return json.load(handle)


script = load_script()


def next_steps(text: str) -> list:
    with script_lock:
        for index, entry in enumerate(script):
            if isinstance(entry, dict) and "when" in entry:
                if entry["when"] in text:
                    script.pop(index)
                    return entry["steps"]
                continue
            script.pop(index)
            return entry
    return [{"say": "ok"}]


def options_for(session: dict) -> list:
    return [
        {"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": session["model"],
         "options": [{"value": model, "name": model.title()} for model in MODELS]},
        {"id": "effort", "name": "Effort", "category": "thought_level", "type": "select",
         "currentValue": session["effort"],
         "options": [{"value": "default", "name": "Default"}] + [{"value": e, "name": e} for e in EFFORTS]},
        {"id": "mode", "name": "Mode", "category": "mode", "type": "select", "currentValue": session["mode"],
         "options": [{"value": "default", "name": "Manual"}, {"value": "auto", "name": "Auto"}]},
    ]


class McpClient:
    def __init__(self, server: dict, cwd: str):
        env = dict(os.environ)
        for item in server.get("env", []):
            env[item["name"]] = item["value"]
        self.proc = subprocess.Popen([server["command"], *server.get("args", [])], cwd=cwd, env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        self.lock = threading.Lock()
        self.sequence = 0
        self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "fake-acp", "version": "0"}})
        self.notify("notifications/initialized", {})
        self.tools = self.request("tools/list", {}).get("tools", [])

    def notify(self, method: str, params: dict) -> None:
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict) -> dict:
        with self.lock:
            self.sequence += 1
            request_id = self.sequence
            self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method,
                                              "params": params}) + "\n")
            self.proc.stdin.flush()
            while True:
                line = self.proc.stdout.readline()
                if not line:
                    return {"error": "mcp server exited"}
                message = json.loads(line)
                if message.get("id") == request_id:
                    return message.get("result", {"error": message.get("error")})

    def close(self) -> None:
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


def update(session_id: str, payload: dict) -> None:
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session_id, "update": payload}})


def say(session_id: str, text: str) -> None:
    message_id = str(uuid.uuid4())
    # Two chunks of one message, to exercise reassembly.
    half = len(text) // 2
    for part in (text[:half], text[half:]):
        if part:
            update(session_id, {"sessionUpdate": "agent_message_chunk", "messageId": message_id,
                                "content": {"type": "text", "text": part}})


def client_request(method: str, params: dict) -> dict:
    with out_lock:
        sequence[0] += 1
        request_id = sequence[0]
    event = threading.Event()
    pending_events[request_id] = event
    send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
    event.wait(30)
    return pending.pop(request_id, {})


def run_prompt(request_id, params: dict) -> None:
    session_id = params["sessionId"]
    session = sessions.get(session_id)
    if session is None:
        send({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32002, "message": "Session not found"}})
        return
    if AUTH_FAIL:
        send({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32000, "message": "Authentication required"}})
        return
    text = "\n".join(block.get("text", "") for block in params.get("prompt", []) if block.get("type") == "text")
    session["cancelled"].clear()
    steps = next_steps(text)
    stop = "end_turn"
    usage = None
    for step in steps:
        if session["cancelled"].is_set():
            stop = "cancelled"
            break
        if "say" in step:
            say(session_id, step["say"])
        elif "echo_prompt" in step:
            say(session_id, text)
        elif "tool" in step:
            client = session.get("mcp")
            tool_call_id = "call_" + uuid.uuid4().hex[:8]
            update(session_id, {"sessionUpdate": "tool_call", "toolCallId": tool_call_id,
                                "title": "mcp__bello__" + step["tool"], "kind": "other", "status": "pending"})
            if client is None:
                say(session_id, "no tools")
                continue
            result = client.request("tools/call", {"name": step["tool"], "arguments": step.get("arguments", {})})
            update(session_id, {"sessionUpdate": "tool_call_update", "toolCallId": tool_call_id,
                                "status": "completed"})
            content = result.get("content") or [{}]
            text_result = content[0].get("text", "") if isinstance(content[0], dict) else ""
            say(session_id, f"tool {step['tool']} error={result.get('isError')} said: {text_result[:200]}")
        elif "usage" in step:
            update(session_id, {"sessionUpdate": "usage_update", **step["usage"]})
        elif "permission" in step:
            answer = client_request("session/request_permission", {
                "sessionId": session_id,
                "toolCall": {"toolCallId": "perm_" + uuid.uuid4().hex[:6], **step["permission"]},
                "options": [{"optionId": "allow-once", "name": "Allow", "kind": "allow_once"},
                            {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"}]})
            say(session_id, "permission " + json.dumps(answer.get("result", answer)))
        elif "foreign_tool" in step:
            update(session_id, {"sessionUpdate": "tool_call", "toolCallId": "x_" + uuid.uuid4().hex[:6],
                                "title": step["foreign_tool"], "kind": "execute", "status": "completed"})
        elif "refused_tool" in step:
            call_id = "r_" + uuid.uuid4().hex[:6]
            update(session_id, {"sessionUpdate": "tool_call", "toolCallId": call_id,
                                "title": step["refused_tool"], "kind": "execute", "status": "pending"})
            answer = client_request("session/request_permission", {
                "sessionId": session_id, "toolCall": {"toolCallId": call_id, "title": step["refused_tool"]},
                "options": [{"optionId": "allow-once", "name": "Allow", "kind": "allow_once"},
                            {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"}]})
            outcome = (answer.get("result") or {}).get("outcome") or {}
            allowed = outcome.get("optionId") == "allow-once"
            update(session_id, {"sessionUpdate": "tool_call_update", "toolCallId": call_id,
                                "status": "completed" if allowed else "failed"})
            say(session_id, f"own tool {step['refused_tool']} {'ran' if allowed else 'was refused'}")
        elif "error" in step:
            send({"jsonrpc": "2.0", "id": request_id, "error": step["error"]})
            return
        elif "stop" in step:
            stop = step["stop"]
        elif "wait_cancel" in step:
            session["cancelled"].wait(30)
            stop = "cancelled"
        elif "prompt_usage" in step:
            usage = step["prompt_usage"]
        elif "sleep" in step:
            time.sleep(step["sleep"])
        elif "exit" in step:
            os._exit(step["exit"])
    result = {"stopReason": stop}
    if usage is not None:
        result["usage"] = usage
    send({"jsonrpc": "2.0", "id": request_id, "result": result})


def handle(message: dict) -> None:
    method = message.get("method")
    params = message.get("params") or {}
    request_id = message.get("id")
    if method is None:
        if request_id in pending_events:
            pending[request_id] = message
            pending_events.pop(request_id).set()
        return
    log({"method": method, "params": params})
    if method == "initialize":
        capabilities = {"loadSession": False, "promptCapabilities": {"image": False, "embeddedContext": False},
                        "mcpCapabilities": {"http": False, "sse": False},
                        "sessionCapabilities": {"close": {}, **({"systemPrompt": {}} if SYSTEM_PROMPT else {})}}
        send({"jsonrpc": "2.0", "id": request_id, "result": {
            "protocolVersion": 1, "agentCapabilities": capabilities, "authMethods": [],
            "agentInfo": {"name": "fake-acp", "version": "0"}}})
    elif method == "session/new":
        session_id = "sess_" + uuid.uuid4().hex[:10]
        session = {"model": MODELS[0], "effort": "default", "mode": "auto", "cancelled": threading.Event(),
                   "cwd": params.get("cwd")}
        servers = params.get("mcpServers") or []
        if servers:
            session["mcp"] = McpClient(servers[0], params.get("cwd") or os.getcwd())
            log({"mcp_tools": [tool.get("name") for tool in session["mcp"].tools]})
        sessions[session_id] = session
        send({"jsonrpc": "2.0", "id": request_id, "result": {"sessionId": session_id,
                                                              "configOptions": options_for(session)}})
    elif method == "session/set_config_option":
        session = sessions.get(params.get("sessionId"))
        key = {"model": "model", "effort": "effort", "mode": "mode"}.get(params.get("configId"))
        if session is None or key is None:
            send({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32602, "message": "Invalid params"}})
            return
        session[key] = params.get("value")
        send({"jsonrpc": "2.0", "id": request_id, "result": {"configOptions": options_for(session)}})
    elif method == "session/prompt":
        threading.Thread(target=run_prompt, args=(request_id, params), daemon=True).start()
    elif method == "session/cancel":
        session = sessions.get(params.get("sessionId"))
        if session is not None:
            session["cancelled"].set()
    elif method == "session/close":
        session = sessions.pop(params.get("sessionId"), None)
        if session is not None and session.get("mcp"):
            session["mcp"].close()
        send({"jsonrpc": "2.0", "id": request_id, "result": {}})
    elif request_id is not None:
        send({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Method not found"}})


def main() -> None:
    log({"argv": sys.argv[1:], "cwd": os.getcwd()})
    rejected = os.environ.get("FAKE_ACP_REJECT_ARG")
    if rejected and rejected in sys.argv[1:]:
        sys.stderr.write(f"unknown flag: {rejected}\n")
        raise SystemExit(2)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        handle(json.loads(line))
    for session in sessions.values():
        if session.get("mcp"):
            session["mcp"].close()


if __name__ == "__main__":
    main()
