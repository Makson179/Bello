"""ACP engine: Bello roles on external coding-agent harnesses over the Agent Client Protocol.

The harness runs on the user's own subscription in that harness (Claude Agent,
OpenCode, Antigravity, ...).  Like the Claude Code engine, it is an execution
engine, not a second policy boundary: its built-in tools are switched off
where the harness allows it, and the only tools it is offered are Bello's,
through a stdio MCP server (``acp_mcp.py``) that forwards every call to Bello's
tool host.  Sandbox, approvals, budgets, the log distiller and Smart Execution
therefore work unchanged.  Permission requests for anything else are rejected.

Every role gets exactly the tools RuntimeClient gives it, as on the Claude Code
engine: the coder, reviewers and adversary all of Bello's tools, the runtime
supervisor (and its triage and approval judgment) the same tools in a read-only
sandbox, Ask-the-mascot the read tools, the map's describer and NNC summaries
none.

Process model:
- a long thread (coder, reviewers, adversary, subagents) gets its own harness
  process;
- short calls (runtime supervisor and its triage, approval judgment, the map's
  describer, Ask-the-mascot) and NNC summaries share one warm process per
  harness and open a new session per call, unless they use tools on a harness
  whose MCP servers are not private to a session (OpenCode registers them per
  directory instance): such a call gets its own process, so no thread can ever
  reach another thread's tools.

A tool call of the harness's own that still runs is written to the run log as
having run outside Bello.

ACP has no structured output: a turn with ``outputSchema`` asks for JSON,
validates it against the schema, asks once more on failure, then fails with
``belloFailureKind: output_schema_validation``.

Usage: only what the harness reports.  A harness whose prompt response does
not cover the whole turn gets ``usageUnavailable: true`` instead of numbers;
Bello never estimates usage.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any
from uuid import uuid4

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from supervisor.appserver import AppServerError, AppServerTimeoutError
from supervisor.runtime.acp_bridge import ToolBridge
from supervisor.runtime.acp_client import (
    AUTH_REQUIRED, QUOTA_EXCEEDED, AcpConnection, AcpError,
)
from supervisor.runtime import acp_context
from supervisor.runtime import acp_harness
from supervisor.runtime.acp_harness import AuthStatus, HarnessSpec
from supervisor.runtime.context_policy import context_policies_match
from supervisor.schemas.models import fill_omitted_nullable, nullable_properties_optional


ENGINE = "acp"
_STATE_VERSION = 1
# Roles whose calls are short (client.py _PLAIN_ROLES): they may share a harness's warm process.
SHORT_ROLES = frozenset({"runtime", "describer", "asker", "asker_at_moment"})
# Roles whose workspace is the user's own project (the run map's Ask reads it, read-only); every other role
# works in a Bello copy or a temporary folder (a run refuses a workspace that holds Bello's state).
_USER_PROJECT_ROLES = frozenset({"asker", "asker_at_moment"})
_TOOL_RE = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@\-\[\]]{0,255}\Z")
_CLIENT_INFO = {"name": "bello", "title": "Bello", "version": "0.9.0"}
# Bello offers no client file system or terminal: every file and command goes through Bello's tools.
_CLIENT_CAPABILITIES: dict[str, Any] = {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}
# Per-thread harness processes kept while their threads are idle; older idle ones are closed (their next
# turn starts a new process and session from Bello's record of the work).
MAX_IDLE_PROCESSES = 4
_STARTUP_TIMEOUT = 120.0
_SESSION_TIMEOUT = 120.0
_CANCEL_GRACE = 15.0
_SYSTEM_PROMPT = (
    "You are running inside Bello, a supervisor for coding agents. Use only the tools of the MCP server "
    "named \"bello\" for filesystem access, commands and delegation: Bello owns the workspace scope, the "
    "sandbox, approvals and cancellation. Do not use any other tool, even if one is listed."
)
_NO_TOOLS_PROMPT = (
    "You are answering one request for Bello, a supervisor for coding agents. This request comes with no "
    "tools: answer from the request alone."
)
_PRIVATE_WORKSPACE_NOTE = (
    "Bello runs this session in a private directory of its own. The project you work on is {workspace}: "
    "Bello's tools resolve relative paths against it."
)
_JSON_INSTRUCTION = (
    "Reply with exactly one JSON object and nothing else (no prose, no Markdown fence). It must match this "
    "JSON Schema:\n{schema}"
)
_JSON_REPAIR = (
    "Your previous reply was not a valid JSON object for the required schema ({reason}). Reply again with "
    "exactly one JSON object and nothing else. It must match this JSON Schema:\n{schema}"
)
# Free-text failures that mean the subscription's limit, not a broken request.  Used only to
# classify -32603 errors from harnesses that have no dedicated code (OpenCode, Antigravity).
_LIMIT_TEXT = re.compile(
    r"quota|rate.?limit|usage limit|limit reached|exhausted|too many requests|\b429\b|insufficient_quota|"
    r"usage_not_included|credits? balance|spend.?cap|resets? (in|at)",
    re.IGNORECASE,
)
_SIGN_IN_TEXT = re.compile(r"not signed in|sign.?in required|authentication required|unauthori[sz]ed|\b401\b|"
                           r"login required|please log ?in|/login", re.IGNORECASE)


class _Tally:
    """A turn's token usage as the harness reported it, prompt by prompt; never estimated.

    All reported: the sum. Some reported: the sum as a lower bound (``usageIncomplete``, as the Claude Code
    engine marks it). None reported (or a harness whose prompt usage does not cover a whole prompt):
    unknown (``usageUnavailable``).
    """

    def __init__(self, trusted: bool):
        self.trusted = trusted
        self.numbers: dict[str, Any] = {}
        self.reported = 0
        self.missing = 0

    def add(self, reported: Any) -> None:
        if self.trusted and _add_usage(self.numbers, reported):
            self.reported += 1
        else:
            self.missing += 1

    def merge(self, other: "_Tally | None") -> None:
        if other is None:
            return
        for key, value in other.numbers.items():
            self.numbers[key] = self.numbers.get(key, 0) + value
        self.reported += other.reported
        self.missing += other.missing


class _CheckpointFailure(Exception):
    def __init__(self, category: str):
        super().__init__(category)
        self.category = category


@dataclass
class _Live:
    """A thread's live ACP session (not persisted)."""

    conn: AcpConnection
    session_id: str
    shared: bool
    token: str | None = None
    system_prompt_sent: bool = False
    prompts: int = 0
    chunks: list[str] = field(default_factory=list)
    message_id: str | None = None
    turn_id: str | None = None
    used: int | None = None
    size: int | None = None
    cost: float | None = None
    # The harness's tool calls by id: (name, kind, raw input), and those already reported as outside Bello.
    tool_calls: dict[str, tuple[str, Any, Any]] = field(default_factory=dict)
    warned: set[str] = field(default_factory=set)
    tool_names: frozenset[str] = frozenset()
    # Bello's own size estimate of everything this session has seen (prompts, replies, tool rounds).
    # Only a trigger input for No Need For Context, like Pi's; never reported as usage.
    estimate: int = 0
    checkpoint: bool = False
    checkpoint_tokens: int = 0
    # Set after a context checkpoint: the next usage_update measures the new session's real size.
    measure_fresh: bool = False
    last_used: float = 0.0


class AcpBackend:
    """Normalized thread/turn API over ACP harness sessions."""

    def __init__(
        self,
        state_dir: Path,
        emit: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        tool_handler: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]],
        environment: Mapping[str, str] | None = None,
        commands: Mapping[str, list[str]] | None = None,
        sign_in: Callable[[HarnessSpec, Mapping[str, str]], AuthStatus] | None = None,
    ):
        self.state_dir = Path(state_dir).absolute()
        self.emit = emit
        self.tool_handler = tool_handler
        self._environment = dict(os.environ if environment is None else environment)
        # Test-only override of each harness's command (a scripted fake agent).
        self._commands = {key: list(value) for key, value in (commands or {}).items()}
        self._sign_in = sign_in or acp_harness.check_sign_in
        self._auth: dict[str, AuthStatus] = {}
        self._catalog: dict[str, list[dict[str, Any]]] = {}
        self._threads: dict[str, dict[str, Any]] = {}
        self._live: dict[str, _Live] = {}
        self._sessions: dict[str, str] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._steer: dict[str, list[str]] = {}
        self._warm: dict[str, AcpConnection] = {}
        # A thread's own process kept across a context checkpoint (its next session reuses it).
        self._spare: dict[str, AcpConnection] = {}
        self._warm_lock = asyncio.Lock()
        self._removed_env: dict[str, list[str]] = {}
        self._bridge = ToolBridge()
        # Sessions of short calls not bound to a thread (NNC summaries, timing probes): reply text and
        # any tool the harness ran on its own.
        self._collectors: dict[str, list[str]] = {}
        self._collector_violations: dict[str, list[str]] = {}
        # Harnesses that refused Bello's per-process settings (started without them; a run-log warning
        # names it once per thread), and Antigravity's private session workspace.
        self._settings_refused: set[str] = set()
        self._settings_warned: set[str] = set()
        self._private_workspaces: dict[str, Path] = {}
        # Bello-private folders outside every project, for harnesses that mark the repository around a
        # directory they open.
        self._outside_folders: dict[str, Path] = {}
        self._closing = False
        self.activity_observer: Callable[[str, dict[str, Any]], None] | None = None
        self._state_file = self.state_dir / "threads.json"
        self._prepare_state_directory()
        self._load_state()

    # ------------------------------------------------------------------ API

    @property
    def command(self) -> list[str]:
        """Launcher identity for crash recovery (controller_recovery._engine_identity).

        Bello's side of the engine is its interpreter and the MCP bridge script; the harnesses are
        the user's own installations (some update themselves) and are not pinned.
        """
        return recovery_command()

    async def request(self, method: str, params: dict[str, Any] | None = None, *,
                      timeout: float = 30) -> dict[str, Any]:
        if timeout <= 0:
            raise AppServerTimeoutError(f"ACP {method} timed out before dispatch")
        try:
            async with asyncio.timeout(timeout):
                return await self._dispatch(method, deepcopy(params or {}))
        except TimeoutError as exc:
            raise AppServerTimeoutError(f"ACP {method} timed out; an uncertain action is not retried") from exc

    async def stop(self) -> None:
        self._closing = True
        for thread_id, task in list(self._tasks.items()):
            live = self._live.get(thread_id)
            if live is not None and not task.done():
                try:
                    await live.conn.notify("session/cancel", {"sessionId": live.session_id})
                except AcpError:
                    pass
        tasks = [task for task in self._tasks.values() if not task.done()]
        if tasks:
            _done, pending = await asyncio.wait(tasks, timeout=5)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        for thread_id in list(self._live):
            await self._drop_live(thread_id)
        for conn in [*self._warm.values(), *self._spare.values()]:
            await conn.close()
        self._warm.clear()
        self._spare.clear()
        await self._bridge.close()
        for folder in self._outside_folders.values():
            _remove_tree(str(folder))
        self._outside_folders.clear()

    async def _dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "initialize":
            return self._initialize()
        if method == "account/read":
            return await self._account_read(params)
        if method == "model/list":
            return {"data": await self._model_list(params)}
        if method == "model/validate":
            return await self._model_validate(params)
        if method == "thread/start":
            return await self._thread_start(params)
        if method == "thread/resume":
            return await self._thread_resume(params)
        if method == "thread/read":
            record = self._record(params.get("threadId"))
            return {"thread": self._public_thread(record, include_turns=bool(params.get("includeTurns", True)))}
        if method == "thread/list":
            records = sorted((r for r in self._threads.values() if not r.get("closed")), key=lambda r: r["id"])
            return _page([self._public_thread(r, include_turns=False) for r in records], params)
        if method == "thread/turns/list":
            record = self._record(params.get("threadId"))
            turns = deepcopy(record["turns"])
            if params.get("sortDirection", "desc") != "asc":
                turns.reverse()
            if params.get("itemsView") == "none":
                for turn in turns:
                    turn.pop("items", None)
            return _page(turns, params)
        if method in {"thread/archive", "thread/unsubscribe"}:
            return await self._thread_close(params)
        if method == "thread/handoff":
            return self._thread_handoff(params)
        if method == "turn/start":
            return await self._turn_start(params)
        if method == "turn/steer":
            return await self._turn_steer(params)
        if method == "turn/interrupt":
            return await self._turn_interrupt(params)
        raise AppServerError(f"ACP backend does not support {method}")

    def _initialize(self) -> dict[str, Any]:
        installed = {spec.id: bool(self._harness_command(spec)) for spec in acp_harness.HARNESSES.values()}
        return {
            "engine": ENGINE,
            "protocolVersion": 1,
            "billingRoute": "subscription",
            "harnesses": installed,
            "capabilities": {"threads": True, "steering": True, "interrupt": True, "structuredOutput": True,
                             "builtinTools": False, "contextCompaction": True},
        }

    # ------------------------------------------------------- sign-in, catalog

    def _harness_command(self, spec: HarnessSpec) -> list[str] | None:
        if spec.id in self._commands:
            return list(self._commands[spec.id])
        if self._commands:
            # Test mode: only injected harnesses exist.
            return None
        return spec.command(self._environment)

    def _harness_env(self, spec: HarnessSpec, *, compaction_off: bool) -> dict[str, str]:
        extra: dict[str, str] = {}
        if spec.id == "opencode":
            # Bello's own configuration directory: the user's global/project OpenCode config is not loaded,
            # the user's sign-in (data directory) is kept.
            extra["XDG_CONFIG_HOME"] = str(acp_harness.private_config_home(self.state_dir, spec))
            extra["OPENCODE_SERVER_PASSWORD"] = uuid4().hex
        env, removed = acp_harness.harness_environment(spec, self._environment, compaction_off=compaction_off,
                                                       extra=extra)
        self._removed_env[spec.id] = removed
        return env

    async def _auth_status(self, spec: HarnessSpec, *, refresh: bool = False) -> AuthStatus:
        if refresh or spec.id not in self._auth:
            env, _removed = acp_harness.harness_environment(spec, self._environment, compaction_off=False)
            status = await asyncio.to_thread(self._sign_in, spec, env)
            self._auth[spec.id] = status
        return self._auth[spec.id]

    async def _require_sign_in(self, spec: HarnessSpec, model: str | None = None) -> AuthStatus:
        status = await self._auth_status(spec)
        if not status.known:
            # No verdict, so no sign-in command. The wording still counts as "not signed in to a
            # subscription" for a configured API fallback (client._route_failure_text).
            raise AppServerError(
                f"{spec.label} is not signed in to a subscription as far as Bello can tell: "
                f"{status.detail or 'its sign-in status could not be read'}. Check it with: bello doctor"
            )
        if not status.signed_in:
            raise AppServerError(
                f"{spec.label} is not signed in to a subscription ({status.detail or 'no sign-in'}). "
                f"Sign in with: bello runtime login {spec.provider}"
            )
        if spec.id == "opencode" and model is not None:
            provider = model.split("/", 1)[0]
            if provider not in status.subscription_providers:
                raise AppServerError(
                    f"OpenCode has no subscription sign-in for provider {provider!r}; Bello uses OpenCode only "
                    "through a subscription login (an API key would be API billing). Sign in with: "
                    "bello runtime login acp-opencode"
                )
        return status

    async def _account_read(self, params: dict[str, Any]) -> dict[str, Any]:
        accounts = []
        for spec in acp_harness.HARNESSES.values():
            if self._harness_command(spec) is None:
                continue
            status = await self._auth_status(spec)
            accounts.append({"provider": spec.provider, "billingRoute": "subscription", "signedIn": status.signed_in,
                             "subscription": status.subscription})
        return {"provider": ENGINE, "billingRoute": "subscription", "harnesses": accounts}

    async def _model_list(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        failures: list[str] = []
        required = {model.split("/", 1)[0] for model in params.get("requiredModels") or [] if isinstance(model, str)}
        # A run checks only the harnesses its models use; discovery lists every installed one.
        specs = [spec for spec in acp_harness.HARNESSES.values() if not required or spec.provider in required]
        for spec in specs:
            if self._harness_command(spec) is None:
                if required:
                    # A selected model needs it: say so plainly (discovery alone lists only installed harnesses).
                    raise AppServerError(f"{spec.label} is not installed ({spec.executable} not found). "
                                         f"Install it: {spec.install_hint}")
                continue
            try:
                entries.extend(await self._catalog_for(spec))
            except AppServerError as exc:
                if required:
                    raise
                failures.append(f"{spec.label}: {exc}")
        if failures and not entries:
            raise AppServerError("; ".join(failures))
        # No harness installed: an empty catalog, like an engine with nothing configured.
        return entries

    async def _catalog_for(self, spec: HarnessSpec) -> list[dict[str, Any]]:
        if spec.id in self._catalog:
            return deepcopy(self._catalog[spec.id])
        status = await self._require_sign_in(spec)
        conn = await self._warm_connection(spec)
        workdir = tempfile.mkdtemp(prefix="bello-acp-models-")
        try:
            session = await conn.request("session/new", self._session_params(
                spec, conn, self._session_cwd(spec, Path(workdir)), tools=None, short=True), timeout=_SESSION_TIMEOUT)
            session_id = session.get("sessionId")
            options = session.get("configOptions") if isinstance(session.get("configOptions"), list) else []
            model_option = _option(options, "model")
            if model_option is None:
                raise AppServerError(f"{spec.label} did not offer a model choice over ACP")
            entries = []
            for value, name in _option_values(model_option):
                if spec.id == "opencode" and value.split("/", 1)[0] not in status.subscription_providers:
                    continue  # API-key or free providers are never offered as a subscription route
                efforts = await self._efforts_for(conn, session_id, model_option, value)
                entries.append(_catalog_entry(spec, value, name, efforts))
            await self._close_session(conn, session_id)
        except AcpError as exc:
            raise AppServerError(_acp_failure_text(spec, exc)) from exc
        finally:
            _remove_tree(workdir)
        self._catalog[spec.id] = entries
        return deepcopy(entries)

    async def _efforts_for(self, conn: AcpConnection, session_id: Any, model_option: dict[str, Any],
                           value: str) -> list[str]:
        if not isinstance(session_id, str):
            return []
        try:
            result = await conn.request("session/set_config_option",
                                        {"sessionId": session_id, "configId": model_option["id"], "value": value},
                                        timeout=_SESSION_TIMEOUT)
        except AcpError:
            return []
        options = result.get("configOptions") if isinstance(result.get("configOptions"), list) else []
        effort = _option(options, "thought_level")
        if effort is None:
            return []
        return [item for item, _name in _option_values(effort) if item.lower() != "default"]

    async def _model_validate(self, params: dict[str, Any]) -> dict[str, Any]:
        provider = params.get("provider")
        spec = self._spec_for_provider(provider)
        model = self._model(params.get("model"))
        if self._harness_command(spec) is None:
            raise AppServerError(f"{spec.label} is not installed ({spec.executable} not found). "
                                 f"Install it: {spec.install_hint}")
        catalog = await self._catalog_for(spec)
        descriptor = next((entry for entry in catalog if entry["model"] == model), None)
        if descriptor is None:
            raise AppServerError(f"{spec.label} did not offer model {model!r} for the signed-in subscription")
        effort = params.get("effort")
        if effort is not None and effort not in descriptor["supportedReasoningEfforts"]:
            choices = ", ".join(descriptor["supportedReasoningEfforts"]) or "none"
            raise AppServerError(f"{spec.label} model {model!r} does not offer effort {effort!r}; available: "
                                 f"{choices}. Bello will not substitute an effort")
        if params.get("serviceTier") is not None:
            raise AppServerError(f"{spec.label} does not expose a selectable service tier")
        return {"valid": True, "provider": spec.provider, "model": model, "billingRoute": "subscription",
                "harness": spec.id}

    # -------------------------------------------------------------- threads

    def _spec_for_provider(self, provider: Any) -> HarnessSpec:
        try:
            return acp_harness.harness_for_provider(provider)
        except KeyError as exc:
            raise AppServerError(str(exc.args[0])) from exc

    async def _thread_start(self, params: dict[str, Any]) -> dict[str, Any]:
        if self._closing:
            raise AppServerError("ACP backend is stopping")
        thread_id = _identifier(params.get("threadId"), "threadId")
        if thread_id in self._threads:
            raise AppServerError("duplicate ACP thread id")
        spec = self._spec_for_provider(params.get("provider"))
        model = self._model(params.get("model"))
        if self._harness_command(spec) is None:
            raise AppServerError(f"{spec.label} is not installed ({spec.executable} not found). "
                                 f"Install it: {spec.install_hint}")
        await self._require_sign_in(spec, model)
        cwd = Path(params.get("cwd", "")).absolute()
        if not cwd.is_dir():
            raise AppServerError("ACP thread cwd must be an existing directory")
        tools = _validate_tools(params.get("tools", []))
        developer = params.get("developerInstructions")
        if developer is not None and not isinstance(developer, str):
            raise AppServerError("developerInstructions must be text")
        role = params.get("belloRole") if isinstance(params.get("belloRole"), str) else "coder"
        short = role in SHORT_ROLES
        policy = acp_context.context_policy(params.get("noNeedForContext"))
        if short and policy["enabled"]:
            raise AppServerError("short ACP calls never use No Need For Context")
        record: dict[str, Any] = {
            "id": thread_id,
            "harness": spec.id,
            "model": model,
            "cwd": str(cwd),
            # Exactly the tools RuntimeClient gives this role (as on the Claude Code engine).
            "tools": tools,
            "developerInstructions": developer or "",
            "asyncTools": params.get("asyncTools") is True and not short,
            "effort": params.get("effort"),
            "role": role,
            "short": short,
            "turns": [],
            "closed": False,
            "noNeedForContext": policy,
            "contextState": acp_context.new_context() if not short else None,
        }
        for key in ("parentThreadId", "ephemeral"):
            if key in params:
                record[key] = deepcopy(params[key])
        self._threads[thread_id] = record
        self._persist()
        return {"thread": self._public_thread(record, include_turns=False)}

    async def _thread_resume(self, params: dict[str, Any]) -> dict[str, Any]:
        record = self._record(params.get("threadId"))
        if "noNeedForContext" in params and not context_policies_match(
                record.get("noNeedForContext"), acp_context.context_policy(params["noNeedForContext"])):
            raise AppServerError("resuming an ACP thread cannot change noNeedForContext")
        if "model" in params and self._model(params["model"]) != record["model"]:
            raise AppServerError("resuming an ACP thread cannot change its model")
        if "asyncTools" in params and (params["asyncTools"] is True) != record.get("asyncTools", False) \
                and not record.get("short"):
            raise AppServerError("resuming an ACP thread cannot change asyncTools")
        record["closed"] = False
        record.pop("activeTurnId", None)
        self._persist()
        return {"thread": self._public_thread(record, include_turns=True)}

    async def _thread_close(self, params: dict[str, Any]) -> dict[str, Any]:
        record = self._record(params.get("threadId"))
        task = self._tasks.get(record["id"])
        if task is not None and not task.done():
            await self._interrupt(record, record.get("activeTurnId"))
        await self._drop_live(record["id"])
        record["closed"] = True
        record.pop("activeTurnId", None)
        self._persist()
        return {"thread": self._public_thread(record, include_turns=False)}

    def _thread_handoff(self, params: dict[str, Any]) -> dict[str, Any]:
        """Plain-text handoff of a thread's work (for an API fallback): no model call is made."""
        record = self._record(params.get("threadId"))
        return {"text": acp_context.handoff_text(record.get("contextState"), record.get("turns", []),
                                                  record.get("developerInstructions", ""))}

    # ---------------------------------------------------------------- turns

    async def _turn_start(self, params: dict[str, Any]) -> dict[str, Any]:
        record = self._record(params.get("threadId"))
        if record.get("closed"):
            raise AppServerError("cannot start a turn on an archived ACP thread")
        if record.get("activeTurnId"):
            raise AppServerError("ACP thread already has an active turn")
        turn_id = _identifier(params.get("turnId"), "turnId")
        if any(turn.get("id") == turn_id for turn in record["turns"]):
            raise AppServerError("duplicate ACP turn id")
        prompt = _input_text(params.get("input"))
        effort = params.get("effort", record.get("effort"))
        schema = params.get("outputSchema")
        if schema is not None:
            if not isinstance(schema, dict):
                raise AppServerError("outputSchema must be a JSON Schema object")
            try:
                Draft202012Validator.check_schema(schema)
            except SchemaError as exc:
                raise AppServerError("outputSchema is not a valid Draft 2020-12 JSON Schema") from exc
            # The prompt and the check below let a field that would be null be left out;
            # it is filled in before the answer is recorded.
            schema = nullable_properties_optional(schema)
        turn = {"id": turn_id, "status": "inProgress", "items": []}
        record["turns"].append(turn)
        record["activeTurnId"] = turn_id
        if effort != record.get("effort"):
            record["effort"] = effort
            # A different effort needs a new session setting; the live session is reopened.
            await self._drop_live(record["id"], keep_context=True)
        if record.get("contextState") is not None:
            acp_context.begin_request(record["contextState"], prompt)
        self._persist()
        await self.emit({"method": "turn/started",
                         "params": {"threadId": record["id"], "turnId": turn_id, "turn": deepcopy(turn)}})
        self._steer[record["id"]] = []
        task = asyncio.create_task(self._drive_turn(record, turn_id, prompt, schema))
        self._tasks[record["id"]] = task
        return {"turn": deepcopy(turn)}

    async def _turn_steer(self, params: dict[str, Any]) -> dict[str, Any]:
        record = self._record(params.get("threadId"))
        expected = _identifier(params.get("expectedTurnId"), "expectedTurnId")
        if record.get("activeTurnId") != expected:
            raise AppServerError("cannot steer an inactive or stale ACP turn")
        prompt = _input_text(params.get("input"))
        # ACP has no steering request: the text is delivered as the next prompt of this turn.
        self._steer.setdefault(record["id"], []).append(prompt)
        if record.get("contextState") is not None:
            acp_context.append_input(record["contextState"], prompt)
        return {"turn": deepcopy(self._turn(record, expected))}

    async def _turn_interrupt(self, params: dict[str, Any]) -> dict[str, Any]:
        record = self._record(params.get("threadId"))
        turn_id = _identifier(params.get("turnId"), "turnId")
        if record.get("activeTurnId") != turn_id:
            return {}
        await self._interrupt(record, turn_id)
        return {}

    async def _interrupt(self, record: dict[str, Any], turn_id: str | None) -> None:
        thread_id = record["id"]
        task = self._tasks.get(thread_id)
        live = self._live.get(thread_id)
        if task is None or task.done():
            return
        if live is not None:
            try:
                await live.conn.notify("session/cancel", {"sessionId": live.session_id})
            except AcpError:
                pass
        done, _pending = await asyncio.wait({task}, timeout=_CANCEL_GRACE)
        if not done:
            # The harness did not end the prompt: its session is in an unknown state.
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await self._drop_live(thread_id, kill=True)
            if turn_id is not None and record.get("activeTurnId") == turn_id:
                await self._complete_turn(record, turn_id, "interrupted", None, None)

    async def _drive_turn(self, record: dict[str, Any], turn_id: str, prompt: str,
                          schema: dict[str, Any] | None) -> None:
        spec = acp_harness.HARNESSES[record["harness"]]
        tally = _Tally(trusted=spec.prompt_usage == "turn")
        try:
            live = await self._ensure_live(record)
            live.turn_id = turn_id
            # A new session for a thread with history starts from Bello's record of the work.
            text = acp_context.take_bootstrap(record.get("contextState")) or prompt
            if schema is not None:
                text = text + "\n\n" + _JSON_INSTRUCTION.format(schema=json.dumps(schema, ensure_ascii=False))
            while True:
                stop, reported = await self._prompt(record, live, turn_id, text)
                tally.add(reported)
                if stop == "cancelled" and live.checkpoint:
                    # Bello stopped the prompt at a tool boundary for No Need For Context.
                    live, text, summary_tally = await self._checkpoint(record, live, turn_id)
                    tally.merge(summary_tally)
                    continue
                if stop == "end_turn" and self._steer.get(record["id"]):
                    text = self._steer[record["id"]].pop(0)
                    continue
                break
            if stop == "cancelled":
                await self._complete_turn(record, turn_id, "interrupted", tally, None)
                return
            if stop == "refusal":
                await self._complete_turn(record, turn_id, "failed", tally, f"{spec.label} refused the request")
                return
            notice = self._limit_notice(spec, record, turn_id)
            if notice is not None:
                # The harness answered with its own subscription-limit notice instead of the model's reply.
                await self._complete_turn(record, turn_id, "failed", tally,
                                          f"{spec.label} reported a subscription limit: {notice[:400]}",
                                          route_failure="subscription_limit")
                return
            if schema is not None:
                answer = self._last_text(record, turn_id)
                value, reason = _parse_json(answer, schema)
                if reason is not None and stop == "end_turn":
                    repair = _JSON_REPAIR.format(reason=reason, schema=json.dumps(schema, ensure_ascii=False))
                    stop, reported = await self._prompt(record, live, turn_id, repair)
                    tally.add(reported)
                    value, reason = _parse_json(self._last_text(record, turn_id), schema)
                if reason is not None:
                    await self._complete_turn(
                        record, turn_id, "failed", tally,
                        f"{spec.label} did not return valid JSON for the required schema: {reason}",
                        output_schema_failure=True)
                    return
                value = fill_omitted_nullable(value, schema)
                await self._append_agent_item(record, turn_id, json.dumps(value, ensure_ascii=False,
                                                                          separators=(",", ":")))
            await self._complete_turn(record, turn_id, "completed", tally, None)
        except asyncio.CancelledError:
            if record.get("activeTurnId") == turn_id:
                tally.add(None)  # the prompt in flight reports nothing now
                await self._complete_turn(record, turn_id, "interrupted", tally, None)
            raise
        except AcpError as exc:
            tally.add(None)  # the failed prompt reported no usage
            kind = _route_failure(spec, exc)
            if not isinstance(exc.code, int):
                # The connection itself failed; a harness that answered with an error keeps its session.
                await self._drop_live(record["id"], kill=True)
            await self._complete_turn(record, turn_id, "failed", tally, _acp_failure_text(spec, exc),
                                      route_failure=kind)
        except AppServerError as exc:
            kind = "sign_in" if "not signed in" in str(exc) or "no subscription sign-in" in str(exc) else None
            await self._complete_turn(record, turn_id, "failed", tally, str(exc), route_failure=kind)
        except Exception as exc:  # never leave a turn open
            await self._drop_live(record["id"], kill=True)
            tally.add(None)
            await self._complete_turn(record, turn_id, "failed", tally,
                                      f"{spec.label} session failed ({type(exc).__name__})")
        finally:
            live = self._live.get(record["id"])
            if live is not None:
                live.turn_id = None
            self._steer.pop(record["id"], None)
            if not self._closing:
                await self._close_idle_processes()

    async def _close_idle_processes(self) -> None:
        idle = sorted(((thread_id, live) for thread_id, live in self._live.items()
                       if not live.shared and not (self._threads.get(thread_id) or {}).get("activeTurnId")),
                      key=lambda pair: pair[1].last_used)
        for thread_id, _live in idle[:max(0, len(idle) - MAX_IDLE_PROCESSES)]:
            await self._drop_live(thread_id)

    async def _prompt(self, record: dict[str, Any], live: _Live, turn_id: str, text: str) -> tuple[str, Any]:
        blocks: list[dict[str, Any]] = []
        if not live.system_prompt_sent:
            preamble = self._preamble(record, live)
            if preamble:
                blocks.append({"type": "text", "text": preamble})
            live.system_prompt_sent = True
        if text.startswith("/"):
            # A leading slash would be read as a harness command (OpenCode drops unknown ones).
            text = " " + text
        blocks.append({"type": "text", "text": text})
        live.estimate += acp_context.estimate_tokens(blocks)
        live.prompts += 1
        live.last_used = asyncio.get_running_loop().time()
        state = record.get("contextState")
        try:
            result = await live.conn.request("session/prompt", {"sessionId": live.session_id, "prompt": blocks})
        finally:
            await self._flush_message(record, live)
        stop = result.get("stopReason")
        if stop not in {"end_turn", "max_tokens", "max_turn_requests", "refusal", "cancelled"}:
            stop = "end_turn"
        if state is not None:
            acp_context.finish_round(state, turn_id)
            self._persist()
        return stop, result.get("usage")

    def _preamble(self, record: dict[str, Any], live: _Live) -> str:
        """Bello's instructions, sent in the first prompt when the harness cannot append a system prompt."""
        if live.conn.initialize_result.get("agentCapabilities", {}).get("sessionCapabilities", {}).get("systemPrompt") \
                is not None:
            return ""
        return "<bello-instructions>\n" + self._instructions(record) + "\n</bello-instructions>"

    def _instructions(self, record: dict[str, Any]) -> str:
        parts = [_SYSTEM_PROMPT if record.get("tools") else _NO_TOOLS_PROMPT]
        spec = acp_harness.HARNESSES.get(record.get("harness", ""))
        if spec is not None and record.get("tools") and record.get("cwd") and (
                spec.private_workspace or self._session_outside(spec, record)):
            parts.append(_PRIVATE_WORKSPACE_NOTE.format(workspace=record["cwd"]))
        if record.get("developerInstructions"):
            parts.append(record["developerInstructions"])
        return "\n\n".join(parts)

    # ----------------------------------------------------------- sessions

    async def _ensure_live(self, record: dict[str, Any]) -> _Live:
        live = self._live.get(record["id"])
        if live is not None and live.conn.alive:
            return live
        if live is not None:
            await self._drop_live(record["id"], keep_context=True)
        spec = acp_harness.HARNESSES[record["harness"]]
        await self._require_sign_in(spec, record["model"])
        uses_tools = bool(record["tools"])
        if record.get("short") and (not uses_tools or spec.mcp_per_session):
            conn = await self._warm_connection(spec)
            shared = True
        else:
            spare = self._spare.pop(record["id"], None)
            if spare is not None and spare.alive:
                conn = spare
            else:
                conn = await self._start_connection(spec, Path(record["cwd"]), model=record["model"],
                                                    compaction_off=bool(record["noNeedForContext"].get("enabled")))
            shared = False
        token = None
        tools = None
        if uses_tools:
            await self._bridge.start()
            token = self._bridge.register(record["tools"], lambda call, tid=record["id"]: self._tool_call(tid, call))
            tools = self._bridge.mcp_server(token)
        try:
            session = await conn.request("session/new",
                                         self._session_params(spec, conn,
                                                              self._session_cwd(spec, Path(record["cwd"]), record),
                                                              tools=tools, short=bool(record.get("short")),
                                                              record=record),
                                         timeout=_SESSION_TIMEOUT)
            session_id = session.get("sessionId")
            if not isinstance(session_id, str) or not session_id:
                raise AcpError(f"{spec.label} returned no session id")
            options = session.get("configOptions") if isinstance(session.get("configOptions"), list) else []
            await self._configure_session(spec, conn, session_id, options, record)
        except BaseException:
            if token is not None:
                self._bridge.unregister(token)
            if not shared:
                await conn.close()
            raise
        live = _Live(conn=conn, session_id=session_id, shared=shared, token=token,
                     tool_names=frozenset(tool["name"] for tool in record["tools"]))
        live.system_prompt_sent = False
        self._live[record["id"]] = live
        self._sessions[session_id] = record["id"]
        if spec.id in self._settings_refused and record["id"] not in self._settings_warned:
            self._settings_warned.add(record["id"])
            await self._warn(record, record.get("activeTurnId"), "settings_not_accepted")
        return live

    def _session_cwd(self, spec: HarnessSpec, default: Path, record: dict[str, Any] | None = None) -> Path:
        """Where a session runs: the role's workspace, or Bello's private workspace for this harness."""
        if spec.private_workspace:
            home = acp_harness.private_config_home(self.state_dir, spec)
            workspace, _extra = acp_harness.prepare_antigravity(home, sys.executable)
            self._private_workspaces[spec.id] = workspace
            return workspace
        if self._session_outside(spec, record):
            folder = self._outside_folder(spec) / "session"
            folder.mkdir(mode=0o700, exist_ok=True)
            return folder
        return default

    @staticmethod
    def _session_outside(spec: HarnessSpec, record: dict[str, Any] | None) -> bool:
        """Whether a session of a repository-marking harness runs outside its workspace: when the workspace is
        the user's own project (Ask reads it), not one of Bello's copies, which the harness may mark."""
        return spec.marks_repository and (record or {}).get("role") in _USER_PROJECT_ROLES

    def _outside_folder(self, spec: HarnessSpec) -> Path:
        folder = self._outside_folders.get(spec.id)
        if folder is None or not folder.is_dir():
            folder = Path(tempfile.mkdtemp(prefix=f"bello-acp-{spec.id}-")).resolve()
            self._outside_folders[spec.id] = folder
        return folder

    def _session_params(self, spec: HarnessSpec, conn: AcpConnection, cwd: Path, *, tools: dict[str, Any] | None,
                        short: bool, record: dict[str, Any] | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"cwd": str(cwd), "mcpServers": [tools] if tools else []}
        capabilities = conn.initialize_result.get("agentCapabilities", {})
        if record is not None and isinstance(capabilities.get("sessionCapabilities"), dict) \
                and capabilities["sessionCapabilities"].get("systemPrompt") is not None:
            # Appended, never an override: the harness keeps its own system prompt.
            params["systemPrompt"] = {"mode": "append",
                                      "content": [{"type": "text", "text": self._instructions(record)}]}
        if spec.id == "claude":
            names = [] if tools is None else [f"mcp__bello__{tool['name']}" for tool in (record or {}).get("tools", [])]
            options: dict[str, Any] = {"tools": [], "settingSources": [], "plugins": [], "allowedTools": names,
                                       "disallowedTools": ["Agent", "Task", "Bash", "Read", "Write", "Edit", "Glob",
                                                           "Grep", "WebFetch", "WebSearch", "NotebookEdit",
                                                           "TodoWrite", "Skill"]}
            params["_meta"] = {"claudeCode": {"options": options}}
        elif spec.id == "antigravity" and tools is not None:
            # Antigravity loads session MCP servers lazily unless asked; Bello's tools must be visible at once
            # (reading a lazy tool's schema would need Antigravity's own file tool, which Bello refuses).
            params["_meta"] = {"antigravity": {"eagerMcpServers": [tools["name"]]}}
        return params

    async def _configure_session(self, spec: HarnessSpec, conn: AcpConnection, session_id: str,
                                 options: list[dict[str, Any]], record: dict[str, Any]) -> None:
        model_option = _option(options, "model")
        if model_option is None:
            raise AcpError(f"{spec.label} did not offer a model choice over ACP")
        values = [value for value, _name in _option_values(model_option)]
        if record["model"] not in values:
            raise AppServerError(f"{spec.label} did not offer model {record['model']!r} for the signed-in subscription")
        if model_option.get("currentValue") != record["model"]:
            result = await conn.request("session/set_config_option",
                                        {"sessionId": session_id, "configId": model_option["id"],
                                         "value": record["model"]}, timeout=_SESSION_TIMEOUT)
            options = result.get("configOptions") if isinstance(result.get("configOptions"), list) else options
            current = _option(options, "model")
            if current is None or current.get("currentValue") != record["model"]:
                raise AppServerError(f"{spec.label} did not switch the session to model {record['model']!r}")
        effort = record.get("effort")
        if effort is not None:
            effort_option = _option(options, "thought_level")
            choices = {value.lower(): value for value, _name in _option_values(effort_option or {})}
            if effort_option is None or effort.lower() not in choices:
                raise AppServerError(f"{spec.label} model {record['model']!r} does not offer effort {effort!r}; "
                                     "Bello will not substitute an effort")
            if effort_option.get("currentValue") != choices[effort.lower()]:
                await conn.request("session/set_config_option",
                                   {"sessionId": session_id, "configId": effort_option["id"],
                                    "value": choices[effort.lower()]}, timeout=_SESSION_TIMEOUT)
        mode = _option(options, "mode")
        wanted = {"claude": "default", "antigravity": "default"}.get(spec.id)
        if mode is not None and wanted is not None and mode.get("currentValue") != wanted \
                and wanted in {value for value, _name in _option_values(mode)}:
            # "auto" modes approve or classify tool use on their own; Bello decides every permission instead.
            await conn.request("session/set_config_option",
                               {"sessionId": session_id, "configId": mode["id"], "value": wanted},
                               timeout=_SESSION_TIMEOUT)

    async def _start_connection(self, spec: HarnessSpec, cwd: Path, *, model: str | None,
                                compaction_off: bool) -> AcpConnection:
        command = self._harness_command(spec)
        if command is None:
            raise AppServerError(f"{spec.label} is not installed ({spec.executable} not found). "
                                 f"Install it: {spec.install_hint}")
        env = self._harness_env(spec, compaction_off=compaction_off)
        if spec.id == "opencode":
            status = self._auth.get(spec.id)
            providers = sorted(status.subscription_providers) if status is not None else []
            env["OPENCODE_CONFIG_CONTENT"] = json.dumps(acp_harness.opencode_config(model, providers=providers))
        extra: list[str] = []
        if spec.private_workspace:
            home = acp_harness.private_config_home(self.state_dir, spec)
            cwd, extra = acp_harness.prepare_antigravity(home, sys.executable)
            self._private_workspaces[spec.id] = cwd
        if spec.marks_repository:
            # The process opens its own directory as a project at start: never one inside the user's project.
            cwd = self._outside_folder(spec)
        if spec.id in self._settings_refused:
            extra = []
        try:
            return await self._connect([*command, *extra], cwd, env)
        except AcpError:
            if not extra:
                raise
        # `agy acp` did not start with --settings (the flag is documented for agy, not listed for acp):
        # start it without them; the PreToolUse hook in Bello's private workspace still denies every tool
        # but Bello's, and each thread's run log says so once.
        conn = await self._connect(command, cwd, env)
        self._settings_refused.add(spec.id)
        return conn

    async def _connect(self, command: list[str], cwd: Path, env: dict[str, str]) -> AcpConnection:
        conn = AcpConnection(command, cwd=cwd, env=env, on_notification=self._on_notification,
                             on_request=self._on_request)
        try:
            await conn.start()
            await conn.initialize(_CLIENT_CAPABILITIES, _CLIENT_INFO, timeout=_STARTUP_TIMEOUT)
        except BaseException:
            await conn.close()
            raise
        return conn

    async def _warm_connection(self, spec: HarnessSpec) -> AcpConnection:
        async with self._warm_lock:
            conn = self._warm.get(spec.id)
            if conn is not None and conn.alive:
                return conn
            if conn is not None:
                await conn.close()
            home = acp_harness.private_config_home(self.state_dir, spec)
            conn = await self._start_connection(spec, home, model=None, compaction_off=True)
            self._warm[spec.id] = conn
            return conn

    async def _close_session(self, conn: AcpConnection, session_id: Any) -> None:
        if not isinstance(session_id, str):
            return
        self._sessions.pop(session_id, None)
        capabilities = conn.initialize_result.get("agentCapabilities", {}).get("sessionCapabilities", {})
        if isinstance(capabilities, dict) and capabilities.get("close") is not None and conn.alive:
            try:
                await conn.request("session/close", {"sessionId": session_id}, timeout=10)
            except AcpError:
                pass

    async def _drop_live(self, thread_id: str, *, kill: bool = False, keep_context: bool = True,
                         keep_process: bool = False) -> None:
        live = self._live.pop(thread_id, None)
        if live is None:
            return
        record = self._threads.get(thread_id)
        if record is not None and isinstance(record.get("contextState"), dict):
            # The harness session is gone: the next session starts from Bello's record of the work.
            acp_context.mark_session_lost(record["contextState"])
        if live.token is not None:
            self._bridge.unregister(live.token)
        if (live.shared or keep_process) and not kill and live.conn.alive:
            await self._close_session(live.conn, live.session_id)
            if keep_process and not live.shared:
                self._spare[thread_id] = live.conn
        else:
            self._sessions.pop(live.session_id, None)
            if live.shared:
                # A shared process whose session hangs is replaced for every later call.
                self._warm = {key: conn for key, conn in self._warm.items() if conn is not live.conn}
            await live.conn.close()

    # ----------------------------------------------- No Need For Context

    async def _checkpoint(self, record: dict[str, Any], live: _Live,
                          turn_id: str) -> tuple[_Live, str, "_Tally | None"]:
        """Summarize the older rounds and continue the turn in a new session; keep the old one on failure."""
        state, policy = record["contextState"], record["noNeedForContext"]
        threshold, previous = policy["thresholdTokens"], live.checkpoint_tokens
        older, retained = acp_context.partition_rounds(state, policy)
        live.checkpoint = False
        self._observe("compaction.start", {"engine": ENGINE, "thread": record["id"], "turn": turn_id,
                                           "tokens": previous, "own": False})
        attempts: list[dict[str, Any]] = []
        usage: _Tally | None = None
        try:
            if not older:
                raise _CheckpointFailure("nothing_to_summarize")
            summary, form, usage = await self._summarize(record, state, older, attempts)
            state["summary"] = summary
            state["rounds"] = retained
            state["generation"] = int(state.get("generation") or 0) + 1
            state["bootstrapPending"] = True
            fresh = acp_context.estimate_tokens(acp_context.bootstrap_preview(state))
            acp_context.note_checkpoint_commit(state, threshold, fresh, before_tokens=previous)
            self._persist()
            await self._drop_live(record["id"], keep_context=True, keep_process=True)
            new_live = await self._ensure_live(record)
            new_live.turn_id = turn_id
            new_live.measure_fresh = True
            text = acp_context.take_bootstrap(state) or acp_context.CONTINUE_PROMPT
            self._persist()
            await self.emit({"method": "thread/contextCompacted", "params": {
                "threadId": record["id"], "engine": ENGINE, "generation": state["generation"],
                "retainedRounds": len(retained), "summarizedRounds": len(older),
                "previousTokens": previous, "freshTokens": fresh,
                "configuredThresholdTokens": threshold, "effectiveThresholdTokens": threshold,
                "historyRepresentation": "quoted-transcript", "trigger": "threshold", "summaryFormat": form,
                "summaryChars": len(summary), "attempts": attempts,
            }})
            return new_live, text, usage
        except (AcpError, AppServerError, _CheckpointFailure) as error:
            if attempts and usage is None:
                # Summary attempts ran, but their usage is not known here: the turn's sum is a lower bound.
                usage = _Tally(trusted=False)
                usage.missing = len(attempts)
            category = error.category if isinstance(error, _CheckpointFailure) else "summary_failed"
            schedule = acp_context.note_checkpoint_failure(state, threshold, previous)
            self._persist()
            await self.emit({"method": "thread/contextCompactionFailed", "params": {
                "threadId": record["id"], "engine": ENGINE,
                "message": "Context checkpoint failed; the original session continues.",
                "generation": state.get("generation", 0), "trigger": "threshold", "stage": "summary",
                "category": category, "attempts": attempts, "previousTokens": previous, "projectedTokens": previous,
                "summarizedRounds": len(older), "retainedRounds": len(retained),
                "configuredThresholdTokens": threshold, **schedule, "originalContextContinues": True,
            }})
            return live, acp_context.CONTINUE_PROMPT, usage

    async def _summarize(self, record: dict[str, Any], state: dict[str, Any], older: list,
                         attempts: list[dict[str, Any]]) -> tuple[str, str, "_Tally"]:
        """A tool-less short call on the thread's own harness, model and effort (the same subscription)."""
        spec = acp_harness.HARNESSES[record["harness"]]
        total = _Tally(trusted=spec.prompt_usage == "turn")
        note = None
        for attempt in range(1, acp_context.SUMMARY_ATTEMPTS + 1):
            prompt = acp_context.summary_prompt(state, older, note=note)
            text_prompt = prompt if isinstance(prompt, str) else "\n".join(
                block.get("text", "") for block in prompt if isinstance(block, dict))
            answer, reported = await self.short_call(spec, record["model"], record.get("effort"),
                                                     acp_context.SUMMARY_SYSTEM, text_prompt, owner=record)
            total.add(reported)
            try:
                summary, form = acp_context.inspect_handoff(answer)
            except AppServerError as exc:
                category = getattr(exc, "category", "rejected")
                attempts.append({"attempt": attempt, "outcome": "rejected", "category": category})
                note = acp_context.retry_note(category)
                continue
            attempts.append({"attempt": attempt, "outcome": "accepted"})
            return summary, form, total
        raise _CheckpointFailure("summary_rejected")

    async def short_call(self, spec: HarnessSpec, model: str, effort: str | None, system_text: str,
                         prompt: str, *, timeout: float = 500,
                         owner: dict[str, Any] | None = None) -> tuple[str, Any]:
        """One tool-less prompt in a new session of the harness's warm process; returns (text, reported usage).

        Used for NNC summaries, which run without tools on every engine. ``owner`` is the thread a tool call
        of the harness's own is reported for.
        """
        conn = await self._warm_connection(spec)
        workdir = tempfile.mkdtemp(prefix="bello-acp-call-")
        record = {"id": "", "harness": spec.id, "model": model, "effort": effort, "short": True, "tools": [],
                  "developerInstructions": system_text}
        session_id: str | None = None
        chunks: list[str] = []
        try:
            session = await conn.request("session/new", self._session_params(
                spec, conn, self._session_cwd(spec, Path(workdir)), tools=None, short=True, record=record),
                timeout=_SESSION_TIMEOUT)
            session_id = session.get("sessionId")
            if not isinstance(session_id, str):
                raise AcpError(f"{spec.label} returned no session id")
            self._collectors[session_id] = chunks
            options = session.get("configOptions") if isinstance(session.get("configOptions"), list) else []
            await self._configure_session(spec, conn, session_id, options, record)
            blocks = []
            capabilities = conn.initialize_result.get("agentCapabilities", {}).get("sessionCapabilities", {})
            if not (isinstance(capabilities, dict) and capabilities.get("systemPrompt") is not None):
                blocks.append({"type": "text", "text": "<bello-instructions>\n" + self._instructions(record)
                               + "\n</bello-instructions>"})
            blocks.append({"type": "text", "text": prompt})
            result = await conn.request("session/prompt", {"sessionId": session_id, "prompt": blocks},
                                        timeout=timeout)
            if result.get("stopReason") not in (None, "end_turn", "max_tokens"):
                raise AcpError(f"{spec.label} ended the call with {result.get('stopReason')!r}")
            ran = self._collector_violations.pop(session_id, None)
            if ran:
                if owner is not None:
                    await self._warn(owner, owner.get("activeTurnId"), "tool_outside_bello", tool=ran[0])
                raise AcpError(f"{spec.label} used its own tool during a tool-less call; its answer is not used")
            return "".join(chunks), result.get("usage")
        finally:
            if session_id is not None:
                self._collectors.pop(session_id, None)
                self._collector_violations.pop(session_id, None)
                await self._close_session(conn, session_id)
            _remove_tree(workdir)

    # ------------------------------------------------ harness -> Bello calls

    async def _on_notification(self, method: str, params: dict[str, Any]) -> None:
        if method != "session/update":
            return
        collector = self._collectors.get(params.get("sessionId"))
        if collector is not None:
            update = params.get("update") if isinstance(params.get("update"), dict) else {}
            content = update.get("content") if isinstance(update.get("content"), dict) else {}
            if update.get("sessionUpdate") == "agent_message_chunk" and content.get("type") == "text" \
                    and isinstance(content.get("text"), str):
                collector.append(content["text"])
            elif update.get("sessionUpdate") in {"tool_call", "tool_call_update"} and update.get("kind") != "think" \
                    and update.get("status") in {"in_progress", "completed"}:
                # A tool-less call during which the harness ran a tool of its own: its answer is not used.
                self._collector_violations.setdefault(params["sessionId"], []).append(
                    _tool_call_name(update) or "a tool of the harness")
            return
        thread_id = self._sessions.get(params.get("sessionId"))
        record = self._threads.get(thread_id) if thread_id else None
        live = self._live.get(thread_id) if thread_id else None
        update = params.get("update") if isinstance(params.get("update"), dict) else {}
        if record is None or live is None:
            return
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            content = update.get("content") if isinstance(update.get("content"), dict) else {}
            message_id = update.get("messageId") if isinstance(update.get("messageId"), str) else None
            if message_id is not None and live.message_id is not None and message_id != live.message_id:
                await self._flush_message(record, live)
            live.message_id = message_id or live.message_id
            if content.get("type") == "text" and isinstance(content.get("text"), str):
                live.chunks.append(content["text"])
        elif kind in {"tool_call", "tool_call_update"}:
            await self._flush_message(record, live)
            call_id = update.get("toolCallId") if isinstance(update.get("toolCallId"), str) else ""
            known = live.tool_calls.get(call_id, ("", None, None))
            name = _tool_call_name(update) or known[0]
            tool_kind = update.get("kind", known[1])
            raw = update.get("rawInput", known[2])
            if call_id:
                live.tool_calls[call_id] = (name, tool_kind, raw)
            # A harness tool (not Bello's) that runs or ran: it had no Bello sandbox, approval, distiller,
            # Smart Execution or evidence. Never silent. ("think" items are the harness's own bookkeeping.)
            if (name and tool_kind != "think" and update.get("status") in {"in_progress", "completed"}
                    and call_id not in live.warned and not self._is_bello_tool(record, name, raw)):
                live.warned.add(call_id)
                await self._warn(record, live.turn_id, "tool_outside_bello", tool=name,
                                 status=update.get("status"))
        elif kind == "usage_update":
            used, size = update.get("used"), update.get("size")
            if isinstance(used, int) and not isinstance(used, bool):
                live.used = used
                state = record.get("contextState")
                if state is not None:
                    acp_context.observe_usage(state, used, size if isinstance(size, int) else None)
                    if "harnessOverhead" not in state and live.estimate:
                        # The harness's own prompt and tool schemas: what it reports beyond Bello's text.
                        state["harnessOverhead"] = max(0, used - live.estimate)
                    if live.measure_fresh:
                        live.measure_fresh = False
                        policy = record.get("noNeedForContext") or {}
                        if policy.get("enabled"):
                            acp_context.note_checkpoint_commit(state, policy["thresholdTokens"], used)
                            acp_context.observe_size(state, used)
                            self._persist()
            if isinstance(size, int) and not isinstance(size, bool):
                live.size = size
            cost = update.get("cost") if isinstance(update.get("cost"), dict) else None
            if cost and isinstance(cost.get("amount"), (int, float)) and cost.get("currency") == "USD":
                live.cost = float(cost["amount"])

    async def _on_request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "session/request_permission":
            return self._permission(params)
        # No client file system or terminal is advertised; anything else is not offered.
        raise AcpError(f"method not supported: {method}", code=-32601)

    def _permission(self, params: dict[str, Any]) -> dict[str, Any]:
        thread_id = self._sessions.get(params.get("sessionId"))
        record = self._threads.get(thread_id) if thread_id else None
        options = [option for option in params.get("options", []) if isinstance(option, dict)]
        tool_call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
        name = _tool_call_name(tool_call)
        allowed = bool(record is not None and record.get("tools") and name
                       and self._is_bello_tool(record, name, tool_call.get("rawInput")))
        wanted = ("allow_once", "allow_always") if allowed else ("reject_once", "reject_always")
        for kind in wanted:
            for option in options:
                if option.get("kind") == kind and isinstance(option.get("optionId"), str):
                    return {"outcome": {"outcome": "selected", "optionId": option["optionId"]}}
        return {"outcome": {"outcome": "cancelled"}}

    async def _warn(self, record: dict[str, Any], turn_id: str | None, kind: str, *, tool: str | None = None,
                    status: str | None = None) -> None:
        """A run-log warning about the harness (RuntimeClient -> controller: terminal, PROGRESS, log.jsonl)."""
        spec = acp_harness.HARNESSES[record["harness"]]
        params: dict[str, Any] = {"threadId": record["id"], "harness": spec.id, "harnessLabel": spec.label,
                                  "kind": kind}
        if turn_id:
            params["turnId"] = turn_id
        if tool:
            params["tool"] = tool[:120]
        if status:
            params["status"] = status
        try:
            await self.emit({"method": "thread/harnessWarning", "params": params})
        except Exception:
            pass

    def _is_bello_tool(self, record: dict[str, Any], name: str, raw: Any = None) -> bool:
        """Whether a harness's tool call or permission request is a call of Bello's own MCP server.

        Harnesses name MCP tools differently (mcp__bello__x, bello_x, mcp_bello_x, "mcp(bello/x)"); a generic
        "call an MCP tool" built-in is recognized by its input naming the server and the tool.
        """
        tools = {tool["name"] for tool in record.get("tools", [])}
        if name in tools:
            return True
        lowered = name.lower().strip()
        for tool in tools:
            if lowered.rstrip(")").endswith(tool):
                head = lowered.rstrip(")")[: -len(tool)]
                if "bello" in head and len(head) <= 24:
                    return True
        if isinstance(raw, dict):
            server = next((raw.get(key) for key in ("server", "serverName", "server_name", "mcpServer")
                           if isinstance(raw.get(key), str)), None)
            tool = next((raw.get(key) for key in ("tool", "toolName", "tool_name", "name")
                         if isinstance(raw.get(key), str)), None)
            if server == "bello" and tool in tools:
                return True
        return False

    async def _tool_call(self, thread_id: str, call: dict[str, Any]) -> dict[str, Any]:
        record = self._threads.get(thread_id)
        if record is None or not record.get("activeTurnId"):
            return {"content": [{"type": "text", "text": "No active Bello turn; the call was not run."}],
                    "isError": True}
        live = self._live.get(thread_id)
        name = call.get("name")
        if not isinstance(name, str) or name not in {tool["name"] for tool in record["tools"]}:
            return {"content": [{"type": "text", "text": "Unknown Bello tool."}], "isError": True}
        arguments = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
        turn_id = record["activeTurnId"]
        identity = call.get("requestId")
        if identity is None:
            return {"content": [{"type": "text", "text": "The call has no request id; it was not run."}],
                    "isError": True}
        call_id = "acp:" + hashlib.sha256(json.dumps(
            [ENGINE, thread_id, live.session_id if live else None, turn_id, call.get("connection"), identity],
            sort_keys=True, default=str).encode()).hexdigest()
        if live is not None:
            await self._flush_message(record, live)
            if live.checkpoint:
                return {"content": [{"type": "text", "text": "Bello is checkpointing this conversation's context; "
                                     "the call was not run. Repeat it after the checkpoint if it is still needed."}],
                        "isError": True}
        state = record.get("contextState")
        try:
            result = await self.tool_handler({"threadId": thread_id, "turnId": turn_id, "callId": call_id,
                                              "name": name, "arguments": arguments})
        except Exception:
            result = {"content": [{"type": "text", "text": "Bello tool host rejected the call."}], "isError": True}
        policy = record.get("noNeedForContext") or {}
        if state is not None:
            acp_context.observe_tool(state, turn_id, name, arguments, result)
            if policy.get("enabled"):
                self._persist()
            else:
                # Without NNC the record only serves a new session's or a fallback's handoff: its newest rounds.
                acp_context.trim_rounds(state)
        if live is not None:
            live.estimate += acp_context.estimate_tokens({"name": name, "arguments": arguments,
                                                          "content": result.get("content")})
            projected = max(live.used or 0, live.estimate)
            if state is not None:
                acp_context.observe_size(state, projected)
            if state is not None and policy.get("enabled") and acp_context.checkpoint_due(
                    state, policy["thresholdTokens"], projected, required=False):
                fresh = int(state.get("harnessOverhead") or 0) + acp_context.fresh_estimate(state, policy)
                loop = acp_context.pause_after_loop(state)
                if loop is not None:
                    self._persist()
                    await self.emit({"method": "thread/contextCompactionFailed", "params": {
                        "threadId": thread_id, "engine": ENGINE,
                        "message": "Context compaction paused: the last compaction did not make the context "
                                   "meaningfully smaller, so another would only repeat it.",
                        "generation": state.get("generation", 0), "trigger": "threshold", "stage": "schedule",
                        "attempts": [], "previousTokens": projected, "projectedTokens": projected,
                        "configuredThresholdTokens": policy["thresholdTokens"], **loop,
                        "originalContextContinues": True}})
                elif fresh >= 0.9 * policy["thresholdTokens"]:
                    # A new session would start at the threshold again (the harness's own prompt is large
                    # against it): no checkpoint, the schedule backs off like any failed one.
                    schedule = acp_context.note_checkpoint_failure(state, policy["thresholdTokens"], projected)
                    self._persist()
                    await self.emit({"method": "thread/contextCompactionFailed", "params": {
                        "threadId": thread_id, "engine": ENGINE,
                        "message": "Context checkpoint skipped: a new session would not be smaller.",
                        "generation": state.get("generation", 0), "trigger": "threshold", "stage": "summary",
                        "category": "not_reducing", "attempts": [], "previousTokens": projected,
                        "projectedTokens": fresh, "configuredThresholdTokens": policy["thresholdTokens"], **schedule,
                        "originalContextContinues": True}})
                else:
                    # The result is in Bello's record; the harness is asked to stop so the thread continues
                    # in a new session that holds the summary and the retained rounds.
                    live.checkpoint, live.checkpoint_tokens = True, projected
                    try:
                        await live.conn.notify("session/cancel", {"sessionId": live.session_id})
                    except AcpError:
                        pass
        return {"content": result.get("content") or [], "isError": result.get("isError") is True}

    # ---------------------------------------------------------- items/turns

    async def _flush_message(self, record: dict[str, Any], live: _Live) -> None:
        if not live.chunks:
            live.message_id = None
            return
        text = "".join(live.chunks)
        live.chunks = []
        live.message_id = None
        turn_id = live.turn_id or record.get("activeTurnId")
        if not text.strip() or not turn_id:
            return
        if record.get("contextState") is not None:
            acp_context.observe_text(record["contextState"], text)
        live.estimate += acp_context.estimate_tokens(text)
        await self._append_agent_item(record, turn_id, text)

    async def _append_agent_item(self, record: dict[str, Any], turn_id: str, text: str) -> None:
        item = {"id": str(uuid4()), "type": "agentMessage", "text": text}
        try:
            self._turn(record, turn_id)["items"].append(item)
        except AppServerError:
            return
        self._persist()
        await self.emit({"method": "item/completed",
                         "params": {"threadId": record["id"], "turnId": turn_id, "itemId": item["id"],
                                    "item": deepcopy(item)}})

    def _limit_notice(self, spec: HarnessSpec, record: dict[str, Any], turn_id: str) -> str | None:
        """The harness's subscription-limit notice, when it is the whole last reply of the turn."""
        if not spec.limit_notice:
            return None
        text = self._last_text(record, turn_id).strip()
        return text if text and re.fullmatch(spec.limit_notice, text, re.IGNORECASE) else None

    def _last_text(self, record: dict[str, Any], turn_id: str) -> str:
        for item in reversed(self._turn(record, turn_id)["items"]):
            if item.get("type") == "agentMessage" and isinstance(item.get("text"), str):
                return item["text"]
        return ""

    async def _complete_turn(self, record: dict[str, Any], turn_id: str, status: str, tally: "_Tally | None",
                             error: str | None, *, output_schema_failure: bool = False,
                             route_failure: str | None = None) -> None:
        turn = self._turn(record, turn_id)
        if turn.get("status") != "inProgress":
            return
        turn["status"] = status
        if tally is None or not tally.reported:
            # The harness reported no token usage for this turn; never estimated.
            turn["usage"] = {}
            turn["usageUnavailable"] = True
        else:
            turn["usage"] = dict(tally.numbers)
            if tally.missing:
                # Some of the turn's model work reported no usage: the sum is a lower bound.
                turn["usageIncomplete"] = True
        live = self._live.get(record["id"])
        if live is not None and live.used is not None:
            turn["context"] = {"used": live.used, **({"size": live.size} if live.size else {})}
        if error:
            turn["error"] = {"message": error, "belloFullText": True}
            if output_schema_failure:
                turn["error"]["belloFailureKind"] = "output_schema_validation"
            if route_failure:
                # Adapter-owned classification: the subscription route could not serve the turn.
                turn["error"]["belloRouteFailure"] = route_failure
        if record.get("activeTurnId") == turn_id:
            record.pop("activeTurnId", None)
        self._persist()
        await self.emit({"method": "turn/completed",
                         "params": {"threadId": record["id"], "turnId": turn_id, "turn": deepcopy(turn)}})

    def _observe(self, kind: str, payload: dict[str, Any]) -> None:
        observer = self.activity_observer
        if observer is None:
            return
        try:
            observer(kind, payload)
        except Exception:
            pass

    # -------------------------------------------------------------- state

    def _prepare_state_directory(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.state_dir.is_symlink() or not self.state_dir.is_dir():
            raise AppServerError("ACP state directory must be a private directory, not a symlink")
        if os.name != "nt":
            os.chmod(self.state_dir, 0o700)
        if self._state_file.is_symlink():
            raise AppServerError("ACP state file cannot be a symbolic link")

    def _load_state(self) -> None:
        if not self._state_file.exists():
            return
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AppServerError("ACP thread state is corrupt") from exc
        if not isinstance(data, dict) or data.get("version") != _STATE_VERSION or not isinstance(data.get("threads"), dict):
            raise AppServerError("ACP thread state has an unsupported format")
        for thread_id, record in data["threads"].items():
            required = ("id", "harness", "model", "cwd", "tools", "turns", "closed")
            if not isinstance(record, dict) or record.get("id") != thread_id or any(key not in record for key in required):
                raise AppServerError("ACP thread state is corrupt")
            if record["harness"] not in acp_harness.HARNESSES:
                raise AppServerError("ACP thread state names an unknown harness")
            active = record.pop("activeTurnId", None)
            if isinstance(active, str):
                for turn in record["turns"]:
                    if isinstance(turn, dict) and turn.get("id") == active and turn.get("status") == "inProgress":
                        turn["status"] = "interrupted"
                        turn["usage"] = {}
                        turn["usageUnavailable"] = True
                        turn["error"] = {"message": "Bello restarted before the ACP harness reported completion"}
            state = record.get("contextState")
            if isinstance(state, dict):
                # The harness session lived in the previous process: the next turn starts a new
                # session that carries Bello's own record of the work.
                acp_context.mark_session_lost(state)
            self._threads[thread_id] = record

    def _persist(self) -> None:
        payload = {"version": _STATE_VERSION, "threads": self._threads}
        descriptor, temporary = tempfile.mkstemp(prefix=".threads-", suffix=".json", dir=self.state_dir)
        try:
            if os.name != "nt":
                os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                descriptor = -1
                json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self._state_file)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            try:
                Path(temporary).unlink()
            except FileNotFoundError:
                pass

    def _public_thread(self, record: dict[str, Any], *, include_turns: bool) -> dict[str, Any]:
        spec = acp_harness.HARNESSES[record["harness"]]
        status = "archived" if record.get("closed") else "active" if record.get("activeTurnId") else "idle"
        qualified = f"{spec.provider}/{record['model']}"
        result: dict[str, Any] = {
            "id": record["id"], "model": qualified, "qualifiedModel": qualified, "provider": spec.provider,
            "cwd": record["cwd"], "status": {"type": status}, "reasoningEffort": record.get("effort"),
        }
        if record.get("parentThreadId") is not None:
            result["parentThreadId"] = record["parentThreadId"]
        if include_turns:
            result["turns"] = deepcopy(record["turns"])
        return result

    def _record(self, thread_id: Any) -> dict[str, Any]:
        if not isinstance(thread_id, str) or thread_id not in self._threads:
            raise AppServerError("unknown ACP thread")
        return self._threads[thread_id]

    @staticmethod
    def _turn(record: dict[str, Any], turn_id: str) -> dict[str, Any]:
        for turn in record["turns"]:
            if turn.get("id") == turn_id:
                return turn
        raise AppServerError("unknown ACP turn")

    @staticmethod
    def _model(value: Any) -> str:
        if not isinstance(value, str) or not _MODEL_RE.fullmatch(value) or value.startswith("-"):
            raise AppServerError("invalid ACP model id")
        return value


# ------------------------------------------------------------------ helpers

def recovery_command() -> list[str]:
    import sys
    from supervisor.runtime.acp_bridge import MCP_SCRIPT
    return [sys.executable, "-I", str(MCP_SCRIPT)]


def _identifier(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 256 or any(ord(char) < 32 for char in value):
        raise AppServerError(f"ACP request requires a valid {name}")
    return value


def _validate_tools(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise AppServerError("ACP tools must be a list")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in value:
        if not isinstance(entry, dict):
            raise AppServerError("invalid ACP tool definition")
        name, description, parameters = entry.get("name"), entry.get("description"), entry.get("parameters")
        if not isinstance(name, str) or not _TOOL_RE.fullmatch(name) or name in seen:
            raise AppServerError("invalid or duplicate ACP tool name")
        if not isinstance(description, str) or not isinstance(parameters, dict):
            raise AppServerError("invalid ACP tool definition")
        try:
            Draft202012Validator.check_schema(parameters)
        except SchemaError as exc:
            raise AppServerError(f"invalid JSON Schema for ACP tool {name}") from exc
        seen.add(name)
        result.append({"name": name, "description": description, "parameters": deepcopy(parameters)})
    return result


def _input_text(value: Any) -> str:
    if not isinstance(value, list) or not value:
        raise AppServerError("ACP turns require non-empty text input")
    parts: list[str] = []
    for item in value:
        if not isinstance(item, dict) or item.get("type") != "text" or not isinstance(item.get("text"), str):
            raise AppServerError("the ACP backend supports text input only; no unsupported input is dropped")
        parts.append(item["text"])
    text = "\n\n".join(parts)
    if not text.strip():
        raise AppServerError("ACP turns require non-empty text input")
    return text


def _page(items: list[dict[str, Any]], params: dict[str, Any]) -> dict[str, Any]:
    cursor = params.get("cursor")
    if cursor is None:
        offset = 0
    elif isinstance(cursor, str) and cursor.isdigit():
        offset = int(cursor)
    else:
        raise AppServerError("invalid pagination cursor")
    limit = params.get("limit", len(items) or 100)
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 1000:
        raise AppServerError("pagination limit must be an integer from 1 to 1000")
    page = items[offset: offset + limit]
    return {"data": page, "nextCursor": str(offset + limit) if offset + limit < len(items) else None}


def _option(options: list[dict[str, Any]], category: str) -> dict[str, Any] | None:
    for option in options:
        if isinstance(option, dict) and option.get("category") == category and option.get("type", "select") == "select":
            return option
    for option in options:
        if isinstance(option, dict) and option.get("id") == {"thought_level": "effort"}.get(category, category) \
                and option.get("type", "select") == "select":
            return option
    return None


def _option_values(option: dict[str, Any]) -> list[tuple[str, str]]:
    values: list[tuple[str, str]] = []
    for entry in option.get("options", []) if isinstance(option.get("options"), list) else []:
        if not isinstance(entry, dict):
            continue
        group = entry.get("options")
        for item in group if isinstance(group, list) else [entry]:
            if isinstance(item, dict) and isinstance(item.get("value"), str):
                values.append((item["value"], item.get("name") if isinstance(item.get("name"), str) else item["value"]))
    return values


def _catalog_entry(spec: HarnessSpec, value: str, name: str, efforts: list[str]) -> dict[str, Any]:
    qualified = f"{spec.provider}/{value}"
    return {
        "id": qualified, "model": value, "qualifiedId": qualified, "provider": spec.provider,
        "name": f"{name} ({spec.label})", "displayName": f"{name} ({spec.label})", "harness": spec.id,
        "available": True, "configured": True, "reasoning": bool(efforts),
        "supportedEfforts": list(efforts), "supportedReasoningEfforts": list(efforts),
        "supportsServiceTier": False, "billingRoute": "subscription", "engine": ENGINE,
    }


def _tool_call_name(update: dict[str, Any]) -> str:
    for key in ("name", "title"):
        value = update.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _parse_json(text: str, schema: dict[str, Any]) -> tuple[Any, str | None]:
    candidate = text.strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", candidate, re.DOTALL)
    if fence:
        candidate = fence.group(1)
    if not candidate.startswith("{"):
        start, end = candidate.find("{"), candidate.rfind("}")
        if start >= 0 and end > start:
            candidate = candidate[start:end + 1]
    try:
        value = json.loads(candidate)
    except json.JSONDecodeError:
        return None, "the reply is not JSON"
    errors = sorted(Draft202012Validator(schema).iter_errors(value), key=lambda error: list(error.path))
    if errors:
        location = "/".join(str(part) for part in errors[0].path) or "(root)"
        return None, f"{location}: {errors[0].message[:300]}"
    return value, None


def _add_usage(total: dict[str, Any], reported: Any) -> bool:
    """Add one prompt's reported usage (Pi spelling) to ``total``; False when it reported none."""
    if not isinstance(reported, dict):
        return False
    mapping = {"inputTokens": "input", "outputTokens": "output", "cachedReadTokens": "cacheRead",
               "cachedWriteTokens": "cacheWrite", "thoughtTokens": "reasoning", "totalTokens": "totalTokens"}
    if not all(isinstance(reported.get(key), int) and not isinstance(reported.get(key), bool)
               for key in ("inputTokens", "outputTokens", "totalTokens")):
        return False
    for source, target in mapping.items():
        value = reported.get(source)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            total[target] = total.get(target, 0) + value
    return True


def _route_failure(spec: HarnessSpec, exc: AcpError) -> str | None:
    """Classify a failure as the subscription route's (sign-in or limit) using codes first."""
    if exc.code == AUTH_REQUIRED:
        return "sign_in"
    if exc.code == QUOTA_EXCEEDED:
        return "subscription_limit"
    text = str(exc)
    data = exc.data
    if isinstance(data, dict):
        text += " " + " ".join(str(value) for value in data.values() if isinstance(value, (str, int)))
    if _LIMIT_TEXT.search(text):
        return "subscription_limit"
    if _SIGN_IN_TEXT.search(text):
        return "sign_in"
    return None


def _acp_failure_text(spec: HarnessSpec, exc: AcpError) -> str:
    kind = _route_failure(spec, exc)
    if kind == "sign_in":
        return (f"{spec.label} is not signed in to a subscription (ACP error {exc.code}). "
                f"Sign in with: bello runtime login {spec.provider}")
    if kind == "subscription_limit":
        return f"{spec.label} reported a subscription limit (ACP error {exc.code}): {str(exc)[:400]}"
    if exc.code is None:
        return f"{spec.label} stopped: {exc}"
    return f"{spec.label} failed (ACP error {exc.code}): {str(exc)[:400]}"


def _remove_tree(path: str) -> None:
    import shutil
    shutil.rmtree(path, ignore_errors=True)
