"""Native subscription Codex engine, without replacing its prompt or tool host.

Bello owns public thread/turn identities; Codex owns its persisted conversations,
native tools and agent loop. Only configured cross-engine delegation uses dynamic
tools. Notifications are queued away from the app-server reader, so replies and
approval RPCs cannot deadlock that reader. Uncertain turns are never replayed.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from collections import OrderedDict
import inspect
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
from typing import Any
from uuid import uuid4

from jsonschema import ValidationError

from supervisor.appserver import (AppServerClient, AppServerError, AppServerMessage,
    AppServerTimeoutError, _private_owned_directory, _codex_home_from_environment)
from supervisor.runtime.journal import RuntimeJournal
from supervisor.runtime.bello_plugin import BELLO_SKILL_IDS, find_bello_plugin, is_bello_plugin_id, is_bello_skill
from supervisor.quiescence import execution_queue_clear
from supervisor.runtime.context_policy import context_policies_match
from supervisor.runtime.codex_permissions import native_permission_params, validate_windows_native_scope
from supervisor.runtime.codex_toolchains import native_toolchain_read_paths
from supervisor.filesystem_safety import is_link_or_reparse, remove_path_tree


_DELEGATION = frozenset({"spawn_agent", "send_message", "wait_agent", "close_agent"})
_THREAD_FIELDS = frozenset({"cwd", "approvalPolicy", "approvalsReviewer", "sandbox", "personality",
    "serviceTier", "ephemeral", "experimentalRawEvents", "persistExtendedHistory", "developerInstructions"})
_TURN_FIELDS = frozenset({"input", "cwd", "approvalPolicy", "approvalsReviewer", "sandboxPolicy",
    "effort", "summary", "outputSchema", "serviceTier", "personality"})
_APPROVALS = frozenset({"item/commandExecution/requestApproval", "item/fileChange/requestApproval",
    "item/permissions/requestApproval", "execCommandApproval", "applyPatchApproval"})
_IDENTITY_FIELDS = {"threadId", "parentThreadId", "senderThreadId", "receiverThreadId"}
_IS_WINDOWS = os.name == "nt"
_ASYNC_TOOLS_UNSUPPORTED = (
    "Smart Execution (async tools) requires a native Codex build with bello_async_tools support. "
    "It is on by default for new configurations and this native Codex cannot run it; no engine "
    "or API fallback was used. Run with --no-async-tools, set async_tools to false in "
    "`bello config`, or point BELLO_CODEX_BINARY at a compatible build."
)
_CONTEXT_COMPACTION_UNSUPPORTED = (
    "No Need For Context requires a native Codex build with bello_context_compaction support; "
    "the published Smart Execution helper does not include it. No engine or API fallback was used "
    "and no model turn was started. Turn No Need For Context off (--no-no-need-for-context, or "
    "no_need_for_context.enabled in `bello config`), or point BELLO_CODEX_BINARY at a rebuilt helper."
)
_CONTEXT_RETAIN_TOKENS_UNSUPPORTED = (
    "Absolute No Need For Context retention requires a native Codex build with "
    "bello_context_retain_tokens support. This helper cannot preserve the requested absolute tail; "
    "No engine or API fallback was used and no model turn was started. Point BELLO_CODEX_BINARY "
    "at a rebuilt helper, or keep an explicit legacy retain_percent policy."
)


def _scratch_directory_identity(path: Path) -> tuple[int, int]:
    metadata = path.lstat()
    if (is_link_or_reparse(path, stat_result=metadata) or not stat.S_ISDIR(metadata.st_mode)
            or not metadata.st_ino or path.resolve(strict=True) != path):
        raise AppServerError("native scratch requires stable ordinary directories")
    return metadata.st_dev, metadata.st_ino


def _delegation_tools(params: dict[str, Any]) -> list[dict[str, Any]]:
    if not (params.get("config") or {}).get("agents", {}).get("enabled"):
        return []
    return [tool for tool in params.get("tools", []) if tool.get("name") in _DELEGATION]


def _identifier(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise AppServerError(f"Codex {name} must be a nonempty identifier")
    return value


def _model(value: Any) -> str:
    value = _identifier(value, "model")
    if value.startswith("openai-codex/"):
        value = value.split("/", 1)[1]
    if "/" in value or any(c.isspace() for c in value):
        raise AppServerError("native Codex accepts only an exact openai-codex subscription model")
    return value


def _effort(params: dict[str, Any]) -> str | None:
    config = params.get("config") or {}
    return params.get("effort") or config.get("model_reasoning_effort")


def _tier(value: Any) -> str:
    return "fast" if value in {"priority", "fast"} else value or "default"


# `-c` splits its key on every dot: an id with one is turned off by thread config only.
_DOTLESS_PLUGIN_ID = re.compile(r"[A-Za-z0-9_-]+(?:@[A-Za-z0-9_-]+)?")


def _bello_plugin_flags(plugin_ids: tuple[str, ...]) -> list[str]:
    """App-server overrides that turn Bello's own plugin and its skills off."""
    if not plugin_ids:
        return []
    flags = [flag for plugin_id in plugin_ids if _DOTLESS_PLUGIN_ID.fullmatch(plugin_id)
             for flag in ("-c", f"plugins.{plugin_id}.enabled=false")]
    rules = ",".join(f'{{name="{name}",enabled=false}}' for name in BELLO_SKILL_IDS)
    return [*flags, "-c", f"skills.config=[{rules}]"]


def _config_table(config: dict[str, Any], root: str) -> dict[str, Any]:
    """``config[root]`` with its dotted ``root.*`` keys folded in, split as Codex
    splits them. Codex applies a thread's keys in no fixed order, and a table
    replaces the dotted keys below it, so host-owned entries need one table."""
    table = config.setdefault(root, {})
    if not isinstance(table, dict):
        raise AppServerError(f"native Codex {root} settings must be an object")
    for key in [key for key in config if key.startswith(root + ".")]:
        node, (*parents, leaf) = table, key.split(".")[1:]
        for part in parents:
            node = node.setdefault(part, {}) if isinstance(node, dict) else None
        if not isinstance(node, dict):
            raise AppServerError(f"native Codex {root} settings must be objects")
        node[leaf] = config.pop(key)
    return table


def _disable_bello_plugin(config: dict[str, Any], plugin_ids: tuple[str, ...]) -> None:
    """Turn Bello's own plugin and its skills off for one thread. Applied after
    the caller's config, so no caller entry can turn them back on."""
    if not plugin_ids:
        return
    plugins = _config_table(config, "plugins")
    for plugin_id in [plugin_id for plugin_id in plugins if is_bello_plugin_id(plugin_id)]:
        plugins.pop(plugin_id)
    plugins.update({plugin_id: {"enabled": False} for plugin_id in plugin_ids})
    skills = _config_table(config, "skills")
    rules = skills.setdefault("config", [])
    if not isinstance(rules, list):
        raise AppServerError("native Codex skills.config must be a list")
    # Later rules win, so the caller's path rules cannot re-enable these names.
    skills["config"] = [*(rule for rule in rules if not (isinstance(rule, dict)
                          and isinstance(rule.get("name"), str) and is_bello_skill(rule["name"]))),
                        *({"name": name, "enabled": False} for name in BELLO_SKILL_IDS)]


class CodexBackend:
    def __init__(self, *, state_dir: Path, emit, tool_handler=None, client_factory=None,
                 on_error=None, command: list[str] | None = None, distiller=None,
                 selection_manifest: Path | None = None, private_read_roots: tuple[Path, ...] = ()):
        self.state_dir = Path(state_dir).absolute()
        self.emit, self.tool_handler, self.on_error = emit, tool_handler, on_error
        self._factory = client_factory or AppServerClient
        self._command = list(command) if command else None
        self._distiller = distiller
        self._bridge = None
        # UI-only observer set by RuntimeClient (supervisor/activity.py).
        self.activity_observer = None
        self._selection_verified = False
        self._selection_manifest = selection_manifest
        self._selection_lock = asyncio.Lock()
        self._async_tools_verified = False
        self._async_tools_checked = False
        self._context_compaction_verified = False
        self._context_retain_tokens_verified = False
        self._native_command = None
        self._runtime_read_paths: tuple[Path, ...] = ()
        self._private_read_roots = tuple(Path(path).absolute() for path in private_read_roots)
        self._source_codex_home: Path | None = None
        self._bello_plugin_ids: tuple[str, ...] = ()
        self._windows_scratch: dict[str, Path] = {}
        self._windows_scratch_owned: dict[Path, tuple[tuple[Path, tuple[int, int]], ...]] = {}
        self._toolchain_read_paths: dict[str, tuple[Path, ...]] = {}
        self._client = None
        self._journal = RuntimeJournal(self.state_dir)
        self._tool_tmp = self.state_dir / "codex-tmp"
        self._tool_tmp.mkdir(mode=0o700, exist_ok=True)
        _private_owned_directory(self._tool_tmp)
        self._threads = self._journal.threads()
        self._native_threads: dict[str, str] = {}
        self._native_turns: dict[tuple[str, str], str] = {}
        self._execution_epochs: dict[str, int] = {}
        for host_id, record in self._threads.items():
            if record.get("id") != host_id or not isinstance(record.get("nativeId"), str):
                raise AppServerError("invalid persisted native Codex identity mapping")
            self._native_threads[record["nativeId"]] = host_id
            for native, host in record.get("turnIds", {}).items():
                self._native_turns[(record["nativeId"], native)] = host
            if record.pop("activeTurnId", None):
                self._journal.save_thread(host_id, record)
        self._loaded: set[str] = set()
        self._catalog = None
        self._auth = None
        self._closing = False
        self._initialized = False
        self._failure: BaseException | None = None
        self._start_lock = asyncio.Lock()
        self._thread_start_lock = asyncio.Lock()
        self._thread_locks: dict[str, asyncio.Lock] = {}
        self._pending_turns: dict[str, str] = {}
        self._starting_thread = False
        self._deferred: list[dict[str, Any]] = []
        self._queue: asyncio.Queue = asyncio.Queue()
        self._pump = None
        self._tasks: set[asyncio.Task] = set()
        self._requests: dict[str, int | str] = {}
        self._request_history: OrderedDict[int | str, str] = OrderedDict()

    async def request(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 30) -> dict[str, Any]:
        if timeout <= 0:
            raise AppServerTimeoutError("native Codex request deadline expired before dispatch")
        try:
            async with asyncio.timeout(timeout):
                if _IS_WINDOWS:
                    scope = params or {}
                    if method == "thread/start":
                        validate_windows_native_scope(scope)
                    elif method in {"thread/resume", "turn/start"}:
                        record = self._threads.get(scope.get("threadId"))
                        if record is not None:
                            if ("windowsNativeRootRead" in scope and
                                    (type(scope["windowsNativeRootRead"]) is not bool or
                                     scope["windowsNativeRootRead"] != record["params"].get("windowsNativeRootRead", False))):
                                raise AppServerError("native resume/turn cannot change Windows root-read consent")
                            # A turn inherits its thread's permissions; only
                            # cwd is a native turn-level filesystem override.
                            overrides = scope if method == "thread/resume" else {
                                "cwd": scope.get("cwd", record["params"]["cwd"])}
                            validate_windows_native_scope({**record["params"], **overrides})
                await self._ensure_initialized(timeout)
                return await self._request(method, deepcopy(params or {}), timeout)
        except TimeoutError as exc:
            raise AppServerTimeoutError(f"native Codex {method} timed out; uncertain actions are not replayed") from exc

    async def _ensure_initialized(self, timeout: float) -> None:
        if self._closing:
            raise AppServerError("native Codex backend is stopped")
        if self._failure is not None:
            raise AppServerError("native Codex transport failed; explicitly resume with a new backend") from self._failure
        if self._initialized:
            return
        async with self._start_lock:
            if self._initialized:
                return
            environment = {"OPENAI_API_KEY": None, "CODEX_API_KEY": None, "OPENAI_BASE_URL": None}
            # A helper belongs to this run only. Never inherit another run's
            # selector address/credential from the launching shell.
            environment.update({key: None for key in (
                "BELLO_SELECTOR_SOCKET", "BELLO_SELECTOR_TCP", "BELLO_SELECTOR_TOKEN",
            )})
            environment.update({key: str(self._tool_tmp) for key in ("TMPDIR", "TMP", "TEMP")})
            # Git must work without opening the user's private global config
            # (or invoking its credential helpers) outside the assigned scope.
            environment.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            command = self._command or [os.environ.get("BELLO_CODEX_BINARY", "codex"), "app-server", "--listen", "stdio://"]
            self._native_command = list(command)
            # Deployment-owned capability files are host settings, not thread
            # configuration and not instructions supplied by the coder.
            manifest = os.environ.get("BELLO_CODEX_SELECTION_MANIFEST", "").strip()
            if self._selection_manifest is None and manifest:
                self._selection_manifest = Path(manifest).expanduser().absolute()
            if self._selection_manifest is not None:
                from supervisor.runtime.native_codex_layout import validate_native_package
                await validate_native_package(command, self._selection_manifest)
            executable = shutil.which(command[0])
            if executable is not None:
                launcher = Path(executable).absolute()
                self._runtime_read_paths = tuple(dict.fromkeys((launcher, launcher.resolve(strict=True))))
            if self._distiller is not None:
                from supervisor.runtime.codex_distiller import CodexDistillerBridge
                self._bridge = CodexDistillerBridge(self._distiller, state_dir=self.state_dir / "selector")
                self._bridge.observer = self._observe_activity
                await self._bridge.start()
                environment.update(self._bridge.environment)
            # Overrides apply only to the child, never the user's global config.
            command = [*command, "-c", 'forced_login_method="chatgpt"', "-c", 'model_provider="openai"',
                       "-c", "features.multi_agent=false", "-c", "features.multi_agent_v2=false",
                       "-c", "features.code_mode_interrupt=true",
                       "-c", "agents.enabled=false"]
            # Bello's own plugin, if installed for the user's Codex, must not
            # reach any role (it could start Bello inside Bello). The per-run
            # home hides its files; this turns it and its skills off as well.
            self._bello_plugin_ids = tuple(sorted({
                *find_bello_plugin(_codex_home_from_environment(os.environ)).ids,
                *find_bello_plugin(self.state_dir / "codex-home").ids}))
            command += _bello_plugin_flags(self._bello_plugin_ids)
            if _IS_WINDOWS:
                # Bind the exact source home used by AppServerClient, without
                # enumerating it or changing the user's environment.
                self._source_codex_home = _codex_home_from_environment(os.environ)
                environment["CODEX_HOME"] = str(self._source_codex_home)
            self._client = self._factory(command=command, cwd=self.state_dir,
                notification_handler=self._receive, server_request_handler=self._receive,
                transport_error_handler=self._transport_error, environment_overrides=environment,
                persistent_isolated_home=self.state_dir / "codex-home")
            self._pump = asyncio.create_task(self._events())
            try:
                await self._client.start()
                await self._client.initialize(timeout=timeout)
                self._auth = await self._subscription(timeout)
                self._initialized = True
            except BaseException:
                await self.stop()
                raise

    async def _subscription(self, timeout: float) -> dict[str, Any]:
        response = await self._client.request("account/read", {"refreshToken": False}, timeout=timeout)
        account = response.get("account")
        if not isinstance(account, dict) or account.get("type") != "chatgpt":
            raise AppServerError("native Codex requires a ChatGPT subscription login; API-key fallback is forbidden")
        return {"provider": "openai-codex", "billingRoute": "subscription", "authMethod": "chatgpt",
                **({"planType": account["planType"]} if isinstance(account.get("planType"), str) else {})}

    async def _models(self, timeout: float) -> list[dict[str, Any]]:
        if self._catalog is None:
            catalog, cursor, seen = [], None, set()
            while True:
                params = {"includeHidden": True, "limit": 100}
                if cursor:
                    params["cursor"] = cursor
                response = await self._client.request("model/list", params, timeout=timeout)
                for raw in response.get("data", []):
                    model = _model(raw.get("model") or raw.get("id"))
                    efforts = raw.get("supportedReasoningEfforts", [])
                    normalized = [e.get("reasoningEffort") if isinstance(e, dict) else e for e in efforts]
                    catalog.append({**deepcopy(raw), "id": model, "model": model, "provider": "openai-codex",
                        "qualifiedId": "openai-codex/" + model, "engine": "codex", "billingRoute": "subscription",
                        "supportedReasoningEfforts": [e for e in normalized if isinstance(e, str)],
                        "supportedEfforts": [e for e in normalized if isinstance(e, str)]})
                cursor = response.get("nextCursor")
                if not cursor:
                    break
                if cursor in seen:
                    raise AppServerError("native Codex model catalog cursor repeated")
                seen.add(cursor)
            self._catalog = catalog
        return deepcopy(self._catalog)

    def _account_offer(self, catalog: list[dict[str, Any]]) -> str:
        """Why a model may be missing: the catalog is the signed-in ChatGPT account's own, and it depends on the plan
        (a free plan is offered fewer models). Names the plan and what the account is offered; no account detail else."""

        plan = (self._auth or {}).get("planType")
        offered = [m["id"] for m in catalog if not m.get("hidden")][:6]
        said = ([f"plan: {plan}"] if isinstance(plan, str) and plan else []) + ([f"it is offered {', '.join(offered)}"] if offered else [])
        return f" to this ChatGPT account ({'; '.join(said)})" if said else ""

    async def _validate(self, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        if params.get("provider", "openai-codex") != "openai-codex":
            raise AppServerError("native Codex cannot change the requested provider/billing route")
        model = _model(params.get("model"))
        catalog = await self._models(timeout)
        descriptor = next((m for m in catalog if m["id"] == model), None)
        if descriptor is None:
            raise AppServerError(f"native Codex did not advertise model {model!r}{self._account_offer(catalog)}; "
                                 "no substitution is allowed")
        effort = _effort(params)
        if effort is not None and effort not in descriptor["supportedReasoningEfforts"]:
            raise AppServerError(f"native Codex model {model!r} does not support effort {effort!r}")
        if params.get("serviceTier") not in (None, "default", "priority", "fast"):
            raise AppServerError("unsupported native Codex service tier")
        if params.get("distillerEnabled"):
            await self._validate_selection()
        context_policy = params.get("noNeedForContext", {})
        if context_policy.get("enabled"):
            await self._validate_context_compaction(timeout, require_retain_tokens="retainPercent" not in context_policy)
        if params.get("asyncTools"):
            await self._validate_async_tools(timeout)
        elif not self._async_tools_checked:
            # Read-only capability discovery lets OFF mask a global experimental
            # override without sending unknown flags to stock binaries.
            try:
                await self._validate_async_tools(timeout)
            except AppServerError:
                self._async_tools_checked = True
        return {"valid": True, "model": descriptor,
                "requested": {"effort": effort, "serviceTier": params.get("serviceTier")},
                "execution": {"engine": "codex", "effort": effort}}

    async def _validate_async_tools(self, timeout: float) -> None:
        """Stock app-server silently ignores unknown flags: require capability."""
        if self._async_tools_verified:
            return
        if self._async_tools_checked:
            raise AppServerError(_ASYNC_TOOLS_UNSUPPORTED)
        cursor, seen = None, set()
        while True:
            params = {"limit": 100}
            if cursor:
                params["cursor"] = cursor
            response = await self._client.request("experimentalFeature/list", params, timeout=timeout)
            if any(f.get("name") == "bello_context_compaction" for f in response.get("data", []) if isinstance(f, dict)):
                self._context_compaction_verified = True
            if any(f.get("name") == "bello_context_retain_tokens" for f in response.get("data", []) if isinstance(f, dict)):
                self._context_retain_tokens_verified = True
            if any(feature.get("name") == "bello_async_tools" for feature in response.get("data", [])
                   if isinstance(feature, dict)):
                self._async_tools_verified = True
                self._async_tools_checked = True
                return
            cursor = response.get("nextCursor")
            if not cursor or cursor in seen:
                break
            seen.add(cursor)
        self._async_tools_checked = True
        raise AppServerError(_ASYNC_TOOLS_UNSUPPORTED)

    async def _validate_context_compaction(self, timeout: float, *, require_retain_tokens: bool = False) -> None:
        # Compatibility discovery only: older helpers silently ignore unknown
        # config fields. Never turn an absolute target into their 10% fallback.
        if self._context_compaction_verified and (not require_retain_tokens or self._context_retain_tokens_verified):
            return
        cursor, seen = None, set()
        while True:
            request = {"limit": 100}
            if cursor:
                request["cursor"] = cursor
            response = await self._client.request("experimentalFeature/list", request, timeout=timeout)
            if any(f.get("name") == "bello_context_compaction" for f in response.get("data", []) if isinstance(f, dict)):
                self._context_compaction_verified = True
            if any(f.get("name") == "bello_context_retain_tokens" for f in response.get("data", []) if isinstance(f, dict)):
                self._context_retain_tokens_verified = True
            if self._context_compaction_verified and (not require_retain_tokens or self._context_retain_tokens_verified):
                return
            cursor = response.get("nextCursor")
            if not cursor or cursor in seen:
                break
            seen.add(cursor)
        if not self._context_compaction_verified:
            raise AppServerError(_CONTEXT_COMPACTION_UNSUPPORTED)
        raise AppServerError(_CONTEXT_RETAIN_TOKENS_UNSUPPORTED)

    async def _validate_selection(self) -> None:
        if self._bridge is None:
            raise AppServerError("native log distiller requested without a native selection bridge")
        async with self._selection_lock:
            if not self._selection_verified:
                from supervisor.runtime.codex_distiller import validate_native_selection
                await validate_native_selection(
                    self._native_command, manifest_path=self._selection_manifest,
                )
                self._selection_verified = True

    async def read_execution_status(self, host_thread: str, *, timeout: float = 10) -> dict[str, Any]:
        """Read live metadata for an owned thread, without adopting native turns.

        Host turn completion alone is insufficient: native autonomous work may
        have a successor which is deliberately not in Bello's authority map.
        Missing/ambiguous metadata is not evidence of quiescence. Detached jobs
        whose tools already returned are outside this protocol's visibility.
        """
        unknown = {"state": "unknown"}
        record = self._threads.get(host_thread)
        if (record is None or record.get("closed") or host_thread not in self._loaded or self._closing or self._failure
                or not self._initialized or self._client is None):
            return unknown
        native_id = record.get("nativeId")
        if not isinstance(native_id, str) or self._native_threads.get(native_id) != host_thread:
            return unknown
        identity = (native_id, record.get("activeTurnId"), tuple(record.get("turnIds", {}).items()))
        client = self._client
        epoch = self._execution_epochs.get(native_id, 0)
        if native_id in self._pending_turns:
            return {"state": "unknown", "activity_observed": True}
        if not execution_queue_clear(self._queue):
            return unknown
        try:
            raw = await client.request("thread/read", {
                "threadId": native_id, "includeTurns": True,
            }, timeout=timeout)
        except (AppServerError, TimeoutError):
            return unknown
        if (self._threads.get(host_thread) is not record or record.get("closed") or host_thread not in self._loaded
                or self._client is not client
                or self._closing or self._failure or self._native_threads.get(native_id) != host_thread
                or identity != (record.get("nativeId"), record.get("activeTurnId"),
                                tuple(record.get("turnIds", {}).items()))
                or not execution_queue_clear(self._queue)):
            return unknown
        if (epoch != self._execution_epochs.get(native_id, 0)
                or native_id in self._pending_turns):
            return {"state": "unknown", "activity_observed": True}
        thread = raw.get("thread") if isinstance(raw, dict) else None
        if not isinstance(thread, dict) or thread.get("id") != native_id:
            return unknown
        status = thread.get("status")
        status = status.get("type") if isinstance(status, dict) else status
        turns = thread.get("turns")
        if (not isinstance(status, str) or status not in {"idle", "active"} or not isinstance(turns, list)
                or any(obj.get(key) not in (None, False, "")
                       for obj in (raw, thread) for key in ("nextCursor", "hasMore", "truncated"))):
            return unknown
        active = status == "active"
        pending_tools = False
        unowned_active = False
        seen: set[str] = set()
        terminal = {"completed", "failed", "interrupted"}
        tool_types = {"commandExecution", "fileChange", "mcpToolCall", "dynamicToolCall",
                      "collabAgentToolCall"}
        for turn in turns:
            if not isinstance(turn, dict):
                return unknown
            turn_id, turn_status, items = turn.get("id"), turn.get("status"), turn.get("items")
            if (not isinstance(turn_id, str) or not turn_id or turn_id in seen
                    or not isinstance(turn_status, str) or turn_status not in terminal | {"inProgress"}
                    or not isinstance(items, list)):
                return unknown
            seen.add(turn_id)
            if turn_status == "inProgress":
                active = True
                unowned_active |= (native_id, turn_id) not in self._native_turns
            for item in items:
                if not isinstance(item, dict) or not isinstance(item.get("type"), str):
                    return unknown
                item_status = item.get("status")
                if item_status == "inProgress":
                    pending_tools = True
                elif item.get("type") in tool_types and (not isinstance(item_status, str)
                                                         or item_status not in terminal | {"declined"}):
                    return unknown
        if active or pending_tools:
            return {"state": "busy", "pending_tools": pending_tools, "unowned_active_turn": unowned_active}
        # A host-active turn absent from the returned inventory cannot be proved
        # terminal by an idle thread flag. Nor can a truncated history containing
        # no turn that this backend has actually dispatched.
        mapped = record.get("turnIds", {})
        if (not seen or not set(mapped).issubset(seen)
                or turns[-1]["id"] not in mapped):
            return unknown
        return {"state": "quiescent", "pending_tools": False, "unowned_active_turn": False}

    async def _request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        if method == "initialize":
            return {"engine": "codex", "protocolVersion": 1, "nativeTools": True}
        if method == "account/read":
            return await self._subscription(timeout)
        if method == "model/list":
            return {"data": await self._models(timeout)}
        if method == "model/validate":
            return await self._validate(params, timeout)
        if method in {"account/rateLimits/read", "configRequirements/read"}:
            return await self._client.request(method, params, timeout=timeout)
        if method == "thread/start":
            return await self._thread_start(params, timeout)
        if method == "thread/list":
            return {"data": [self._public(r) for r in self._threads.values() if not r.get("closed")]}
        host = _identifier(params.get("threadId"), "threadId")
        record = self._threads.get(host)
        if record is None:
            raise AppServerError("unknown native Codex thread")
        if method == "turn/start":
            return await self._turn_start(record, params, timeout)
        if method == "thread/resume":
            async with self._lock(host):
                return await self._resume(record, params, timeout)
        if method == "thread/read":
            raw = await self._client.request(method, {"threadId": record["nativeId"],
                "includeTurns": params.get("includeTurns", True)}, timeout=timeout)
            return self._rewrite(raw, record["nativeId"])
        if method in {"thread/turns/list", "thread/items/list"}:
            forwarded = {k: v for k, v in params.items() if k in {"threadId", "turnId", "cursor", "limit", "itemsView", "sortDirection"}}
        elif method in {"thread/archive", "thread/unsubscribe"}:
            forwarded = {"threadId": host}
        elif method == "turn/interrupt":
            host_turn = params.get("turnId")
            if host_turn not in record.get("turnIds", {}).values():
                return {}
            forwarded = {"threadId": host, "turnId": host_turn}
        elif method == "turn/steer":
            forwarded = {k: v for k, v in params.items() if k in {"threadId", "expectedTurnId", "input"}}
        else:
            raise AppServerError(f"unsupported native Codex method: {method}")
        forwarded = self._to_native(record, forwarded)
        try:
            response = await self._client.request(method, forwarded, timeout=timeout)
        except AppServerError as exc:
            missing_rollout = str({"code": -32600,
                "message": f"no rollout found for thread id {record['nativeId']}"})
            if (method != "thread/archive" or record.get("turnIds") or record.get("activeTurnId")
                    or str(exc) != missing_rollout):
                raise
            # Native Codex does not persist a rollout until the first turn.
            # Release only this known, owned, never-started native subscription.
            response = await self._client.request("thread/unsubscribe",
                {"threadId": record["nativeId"]}, timeout=timeout)
        if method in {"thread/archive", "thread/unsubscribe"}:
            record["closed"] = True
            self._loaded.discard(host)
            self._save(record)
        return self._rewrite(response, record["nativeId"])

    def _lock(self, host: str) -> asyncio.Lock:
        return self._thread_locks.setdefault(host, asyncio.Lock())

    def _thread_params(self, params: dict[str, Any]) -> dict[str, Any]:
        # Automatic scratch is backend-owned transient state, not a persisted
        # caller grant. A resumed backend allocates its own fresh directory.
        params = deepcopy(params)
        if _IS_WINDOWS:
            validate_windows_native_scope(params)
        root_read = _IS_WINDOWS and params.get("windowsNativeRootRead", False)
        private_read_roots: tuple[Path, ...] = ()
        context_policy = params.get("noNeedForContext", {})
        context_enabled = context_policy.get("enabled", False)
        if "retainTokens" in context_policy and "retainPercent" in context_policy:
            raise AppServerError("noNeedForContext must select retainTokens or retainPercent, not both")
        if context_enabled:
            # Context compaction is a conversation-history policy only: it adds
            # no sandbox, readable-root, network or approval restriction.
            from supervisor.project_config import NoNeedForContextConfig
            if ("retainTokens" in context_policy and context_policy["retainTokens"] is None
                    or "retainPercent" in context_policy and context_policy["retainPercent"] is None):
                raise AppServerError("noNeedForContext retention target must be a number")
            selected_context = NoNeedForContextConfig(
                enabled=context_enabled, threshold_tokens=context_policy.get("thresholdTokens", 244800),
                retain_percent=context_policy.get("retainPercent"), retain_tokens=context_policy.get("retainTokens"))
            if not self._context_compaction_verified:
                raise AppServerError("native context compaction requested without verified capability")
            if selected_context.retain_tokens is not None and not self._context_retain_tokens_verified:
                raise AppServerError(_CONTEXT_RETAIN_TOKENS_UNSUPPORTED)
        if root_read:
            # Host-derived directories only. Never create a missing deny path:
            # the native deny resolver would turn it into a directory.
            source_home = self._source_codex_home or _codex_home_from_environment(os.environ)
            private_read_roots = tuple(dict.fromkeys((
                *self._private_read_roots, self.state_dir, self.state_dir / "codex-home",
                *((source_home,) if source_home.exists() else ()),
            )))
            for path in private_read_roots:
                _private_owned_directory(path)
            # Validate overlap before creating scratch or dispatching a thread.
            native_permission_params(params, windows_root_read=True, private_read_roots=private_read_roots)
        if root_read and params.get("sandbox", "workspace-write") == "workspace-write" and params.get("runtimeScratchRoot") is None:
            # Native tool TMP must not live inside the now-denied controller
            # state. Assign one exact scratch within the existing write scope.
            workspace = Path(params["cwd"]).resolve(strict=True)
            if not workspace.is_dir() or workspace == Path(workspace.anchor):
                raise AppServerError("native Windows requires an existing non-root workspace")
            key = str(workspace)
            if key not in self._windows_scratch:
                workspace_identity = _scratch_directory_identity(workspace)
                # Reuse the existing generated-artifact exclusion namespace.
                # Do not alter existing parent contents, modes, or user files.
                cache = workspace / "__pycache__"
                cache.mkdir(mode=0o700, exist_ok=True)
                cache_identity = _scratch_directory_identity(cache)
                scratch = Path(tempfile.mkdtemp(prefix="bello-native-", dir=cache))
                identities = ((workspace, workspace_identity), (cache, cache_identity),
                              (scratch, _scratch_directory_identity(scratch)))
                if any(_scratch_directory_identity(path) != identity for path, identity in identities):
                    raise AppServerError("native scratch directory changed during allocation")
                self._windows_scratch[key] = scratch
                self._windows_scratch_owned[scratch] = identities
            scratch = self._windows_scratch[key]
            if any(_scratch_directory_identity(path) != identity
                   for path, identity in self._windows_scratch_owned[scratch]):
                raise AppServerError("native scratch directory identity changed")
            _private_owned_directory(scratch)
            params["runtimeScratchRoot"] = str(scratch)
        model = _model(params.get("model"))
        if params.get("provider", "openai-codex") != "openai-codex" or params.get("baseInstructions") is not None:
            raise AppServerError("native Codex retains its native provider and base instructions")
        config = deepcopy(params.get("config") or {})
        if isinstance(config.get("features"), dict):
            config["features"].pop("bello_context_compaction", None)
        config.pop("features.bello_context_compaction", None)
        config.pop("bello_context_retain_percent", None)
        config.pop("bello_context_retain_tokens", None)
        if self._context_compaction_verified:
            config["features.bello_context_compaction"] = context_enabled
        if context_enabled:
            config.update(model_auto_compact_token_limit=selected_context.threshold_tokens,
                          model_auto_compact_token_limit_scope="total",
                          model_post_turn_compact_threshold_percent=0)
            if selected_context.retain_tokens is not None:
                config["bello_context_retain_tokens"] = selected_context.retain_tokens
            else:
                config["bello_context_retain_percent"] = selected_context.retain_percent
        if params.get("asyncTools") and not self._async_tools_verified:
            raise AppServerError("native Async tools requested without verified capability")
        if isinstance(config.get("features"), dict):
            config["features"].pop("bello_async_tools", None)
        config.pop("features.bello_async_tools", None)
        if self._async_tools_verified:
            config["features.bello_async_tools"] = bool(params.get("asyncTools", False))
        config.pop("agents", None)  # Bello's profile schema is not Codex's agent config.
        for key in list(config):
            if key == "model_providers" or key.startswith("model_providers."):
                raise AppServerError("native Codex provider overrides are not permitted")
            if key.startswith("agents.") or key.startswith("features.multi_agent_v2."):
                config.pop(key)
        # In Codex 0.153, multi_agent=false only disables the legacy fallback:
        # model metadata can still select native collaboration. agents.enabled
        # is the hard off switch, provided multi_agent_v2 is also disabled.
        # Delegation stays exclusively in Bello's policy-checked dynamic tools.
        # Code Mode delegates own cancellation tokens independently of the
        # outer turn. Native 0.155.1 leaves them running on turn/interrupt unless
        # this feature is enabled. Pin it for both start and resume, including
        # Smart Execution OFF; cancellation must stay scoped to this session.
        config.update({"model_provider": "openai", "forced_login_method": "chatgpt",
                       "features.multi_agent": False, "features.multi_agent_v2": False,
                       "features.code_mode_interrupt": True,
                       "agents": {"enabled": False}})
        if isinstance(config.get("features"), dict):
            config["features"]["multi_agent"] = False
            config["features"]["multi_agent_v2"] = False
            config["features"]["code_mode_interrupt"] = True
        _disable_bello_plugin(config, self._bello_plugin_ids)
        tool_tmp = self._tool_tmp
        if params.get("runtimeScratchRoot") is not None:
            # The app-server is shared by every role. Assign review scratch in
            # this thread's shell policy, never in its process-wide environment.
            raw_scratch = params["runtimeScratchRoot"]
            try:
                if not isinstance(raw_scratch, str) or not Path(raw_scratch).is_absolute():
                    raise ValueError("scratch must be an absolute path")
                scratch = Path(raw_scratch).resolve(strict=True)
                workspace = Path(params["cwd"]).resolve(strict=True)
                if (params.get("sandbox", "workspace-write") != "workspace-write"
                        or not scratch.is_dir() or scratch == workspace or not scratch.is_relative_to(workspace)):
                    raise ValueError("scratch must be inside the writable workspace")
            except (KeyError, ValueError, OSError, RuntimeError) as error:
                raise AppServerError("native Codex scratch must be an existing directory inside its writable workspace") from error
            tool_tmp = scratch
            shell_policy = config.setdefault("shell_environment_policy", {})
            if not isinstance(shell_policy, dict):
                raise AppServerError("native Codex shell environment policy must be an object")
            environment = shell_policy.setdefault("set", {})
            if not isinstance(environment, dict):
                raise AppServerError("native Codex shell environment values must be an object")
            # Normalize the equivalent dotted representation before assigning
            # the trusted scratch values; preserve unrelated explicit values.
            dotted = config.pop("shell_environment_policy.set", {})
            if not isinstance(dotted, dict):
                raise AppServerError("native Codex shell environment values must be an object")
            environment.update(dotted)
            for key in list(config):
                if key.startswith("shell_environment_policy.set."):
                    environment[key.removeprefix("shell_environment_policy.set.")] = config.pop(key)
            environment.update({key: str(scratch) for key in ("TMPDIR", "TMP", "TEMP")})
        if _effort(params) is not None:
            config["model_reasoning_effort"] = _effort(params)
        if params.get("distillerEnabled"):
            if self._bridge is None or not self._selection_verified:
                raise AppServerError("native log distiller requested without a verified native selection bridge")
            # Goal mode's optional GOAL_MAP.md is output-selection metadata like the task path.
            goal_scope = {"goal_map_path": Path(params["runtimeGoalMapPath"])} if params.get("runtimeGoalMapPath") else {}
            self._bridge.register_scope(
                Path(params["cwd"]), Path(params["runtimeTaskPath"]) if params.get("runtimeTaskPath") else None,
                **goal_scope)
            config.update(self._bridge.thread_config)
        elif self._selection_verified:
            config["features.bello_native_selection"] = False
        else:
            config.pop("features.bello_native_selection", None)
            if isinstance(config.get("features"), dict):
                config["features"].pop("bello_native_selection", None)
        allowed = _delegation_tools(params)
        dynamic = [{"name": "bello_" + t["name"], "description": t["description"], "inputSchema": deepcopy(t["parameters"])} for t in allowed]
        native = {key: deepcopy(params[key]) for key in _THREAD_FIELDS if key in params}
        # Null means native default; use explicit default for usual/non-Fast runs.
        native["serviceTier"] = _tier(params.get("serviceTier"))
        if dynamic:
            mapping = "Use Bello's configured delegation tools: " + ", ".join(t["name"] for t in dynamic) + "."
            native["developerInstructions"] = ((native.get("developerInstructions") or "") + "\n" + mapping).strip()
        if params.get("asyncTools"):
            interactive = (
                "Finite non-TTY commands deliver their results automatically when they finish. "
                "For a server or command deliberately kept running, use exec_command with tty=true. "
                "That explicit interactive session retains write_stdin for necessary input or reading ongoing output; "
                "the no-poll rule does not prohibit those interactions. Do not repeatedly check unchanged interactive output."
            )
            native["developerInstructions"] = ((native.get("developerInstructions") or "") + "\n" + interactive).strip()
        native.update(model=model, modelProvider="openai", config=config, dynamicTools=dynamic)
        toolchain_paths: tuple[Path, ...] = ()
        if params.get("sandbox", "workspace-write") != "danger-full-access":
            cwd = params.get("cwd")
            if isinstance(cwd, str) and Path(cwd).is_absolute():
                if cwd not in self._toolchain_read_paths:
                    self._toolchain_read_paths[cwd] = native_toolchain_read_paths(Path(cwd))
                toolchain_paths = self._toolchain_read_paths[cwd]
        # Read-only tools receive no writable TMP; the native host itself
        # may still use its private per-backend temporary directory.
        permissions = native_permission_params(params,
            temp_dir=tool_tmp if params.get("sandbox", "workspace-write") == "workspace-write" else None,
            runtime_read_paths=(*self._runtime_read_paths, *toolchain_paths),
            windows_root_read=root_read, private_read_roots=private_read_roots)
        if "permissions" in permissions:
            native.pop("sandbox", None)
            # Retained session config must select exactly the host-owned
            # profile, including when Codex rebuilds it without typed request
            # overrides. Dotted caller entries can otherwise amend its rules.
            for key in list(config):
                if key.split(".", 1)[0] in {"permissions", "default_permissions", "sandbox_mode"}:
                    config.pop(key)
            config.pop("sandbox_workspace_write.network_access", None)
            if isinstance(config.get("sandbox_workspace_write"), dict):
                config["sandbox_workspace_write"].pop("network_access", None)
            config.update(permissions.pop("config"))
            if _IS_WINDOWS:
                # A permission profile does not enable the native Windows OS
                # sandbox. Its default is Disabled. Require the elevated
                # dedicated-user boundary per thread; unelevated does not
                # support this restricted profile. Windows read access still
                # depends on host ACLs: public files may remain readable.
                # Never fall back to unrestricted execution if setup fails.
                windows = config.setdefault("windows", {})
                if not isinstance(windows, dict):
                    raise AppServerError("native Codex Windows settings must be an object; restricted runs require the elevated Windows sandbox")
                for key in list(config):
                    if key == "windows.sandbox" or key.startswith("windows.sandbox."):
                        config.pop(key)
                for key in list(windows):
                    if key.startswith("sandbox."):
                        windows.pop(key)
                windows["sandbox"] = "elevated"
        native.update(permissions)
        return native

    @staticmethod
    def _confirm_profile(response: dict[str, Any], params: dict[str, Any]) -> None:
        expected_model = _model(params["model"])
        actual_model = response.get("model")
        if actual_model is not None and actual_model != expected_model:
            raise AppServerError("native Codex selected a different model than requested")
        if response.get("modelProvider") not in (None, "openai"):
            raise AppServerError("native Codex selected a different provider than requested")
        expected_effort = _effort(params)
        actual_effort = response.get("reasoningEffort", response.get("thread", {}).get("reasoningEffort"))
        if expected_effort is not None and actual_effort is not None and actual_effort != expected_effort:
            raise AppServerError("native Codex selected a different reasoning effort than requested")
        if "serviceTier" in response and _tier(response["serviceTier"]) != _tier(params.get("serviceTier")):
            raise AppServerError("native Codex selected a different service tier than requested")
        if params.get("sandbox", "workspace-write") != "danger-full-access" and "activePermissionProfile" in response:
            active = response["activePermissionProfile"]
            if not isinstance(active, dict) or active.get("id") != "bello-native" or active.get("extends") is not None:
                raise AppServerError("native Codex selected a different filesystem permission profile than requested")
        if actual_effort is not None:
            response["thread"]["reasoningEffort"] = actual_effort

    async def _thread_start(self, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        host = _identifier(params.get("threadId"), "threadId")
        async with self._thread_start_lock:
            if host in self._threads:
                raise AppServerError("duplicate native Codex thread id")
            await self._subscription(timeout)
            await self._validate(params, timeout)
            forwarded = self._thread_params(params)
            self._starting_thread = True
            try:
                response = await self._client.request("thread/start", forwarded, timeout=timeout)
                self._confirm_profile(response, params)
                native = _identifier(response.get("thread", {}).get("id"), "native threadId")
                if native in self._native_threads:
                    raise AppServerError("native Codex reused an owned thread identity")
                record = {"id": host, "nativeId": native, "turnIds": {}, "closed": False,
                    "params": deepcopy(params), "model": _model(params["model"]), "cwd": params["cwd"]}
                self._threads[host] = record
                self._native_threads[native] = host
                self._loaded.add(host)
                self._save(record)
                await self._flush_deferred()
                response = self._rewrite(response, native)
                return response
            except BaseException:
                # Thread creation may have reached Codex even when its reply was lost.
                await self._fail(AppServerError("native thread creation failed; no automatic replay"))
                raise
            finally:
                self._starting_thread = False

    async def _resume(self, record: dict[str, Any], params: dict[str, Any], timeout: float) -> dict[str, Any]:
        combined = {**record["params"], **params}
        self._validate_context_override(record, params)
        if "noNeedForContext" in record["params"]:
            # A compatible OFF override must not migrate inactive saved knobs.
            combined["noNeedForContext"] = deepcopy(record["params"]["noNeedForContext"])
        else:
            combined.pop("noNeedForContext", None)
        if bool(combined.get("asyncTools", False)) != bool(record["params"].get("asyncTools", False)):
            raise AppServerError("native resume cannot change Async tools mode; start a new run")
        if _model(combined["model"]) != record["model"] or str(Path(combined["cwd"]).resolve()) != str(Path(record["cwd"]).resolve()):
            raise AppServerError("native resume cannot change the assigned model or workspace")
        await self._subscription(timeout)
        await self._validate(combined, timeout)
        forwarded = {**self._thread_params(combined), "threadId": record["nativeId"]}
        # Codex resumes persisted dynamic tools; thread/resume does not take their schema.
        forwarded.pop("dynamicTools", None)
        response = await self._client.request("thread/resume", forwarded, timeout=timeout)
        self._confirm_profile(response, combined)
        if response.get("thread", {}).get("id") != record["nativeId"]:
            raise AppServerError("native Codex resumed an unexpected thread")
        record["params"] = combined
        record["closed"] = False
        self._loaded.add(record["id"])
        self._save(record)
        return self._rewrite(response, record["nativeId"])

    async def _turn_start(self, record: dict[str, Any], params: dict[str, Any], timeout: float) -> dict[str, Any]:
        async with self._lock(record["id"]):
            host_turn = _identifier(params.get("turnId"), "turnId")
            if record.get("closed") or record.get("activeTurnId") or host_turn in record["turnIds"].values():
                raise AppServerError("native Codex turn is closed, active or already dispatched")
            self._validate_context_override(record, params)
            if record["id"] not in self._loaded:
                await self._resume(record, {}, timeout)
            await self._subscription(timeout)
            if "asyncTools" in params and bool(params["asyncTools"]) != bool(record["params"].get("asyncTools", False)):
                raise AppServerError("native turn cannot change Async tools mode; start a new run")
            model = _model(params.get("model", record["model"]))
            if model != record["model"]:
                raise AppServerError("native Codex model changes require a new thread")
            await self._validate({**record["params"], **params, "model": model}, timeout)
            forwarded = {key: deepcopy(params[key]) for key in _TURN_FIELDS if key in params}
            if record["params"].get("sandbox", "workspace-write") != "danger-full-access":
                # Preserve the thread's scoped filesystem/network permission profile.
                forwarded.pop("sandboxPolicy", None)
            if _effort(params) is not None:
                forwarded["effort"] = _effort(params)
            if isinstance(forwarded.get("input"), str):
                forwarded["input"] = [{"type": "text", "text": forwarded["input"], "text_elements": []}]
            forwarded.update(threadId=record["nativeId"], model=model, serviceTier=_tier(params.get("serviceTier")))
            record["activeTurnId"] = host_turn
            self._pending_turns[record["nativeId"]] = host_turn
            self._save(record)
            try:
                response = await self._client.request("turn/start", forwarded, timeout=timeout)
                native_turn = _identifier(response.get("turn", {}).get("id"), "native turnId")
                self._bind_turn(record, native_turn, host_turn)
                await self._flush_deferred()
                return self._rewrite(response, record["nativeId"])
            except BaseException:
                # Stopping the native process also fences native commands, not just Bello tools.
                await self._fail(AppServerError("native turn/start outcome uncertain; request was not replayed"))
                raise
            finally:
                self._pending_turns.pop(record["nativeId"], None)

    @staticmethod
    def _validate_context_override(record: dict[str, Any], params: dict[str, Any]) -> None:
        from supervisor.project_config import NoNeedForContextConfig
        saved = record["params"].get("noNeedForContext", NoNeedForContextConfig().to_backend_data())
        if "noNeedForContext" in params and not context_policies_match(saved, params["noNeedForContext"]):
            raise AppServerError("native resume/turn cannot change context compaction policy; start a new run")

    def _bind_turn(self, record: dict[str, Any], native: str, host: str) -> None:
        existing = record["turnIds"].get(native)
        reverse = next((n for n, h in record["turnIds"].items() if h == host), None)
        if existing not in (None, host) or reverse not in (None, native):
            raise AppServerError("native Codex turn identity changed before acknowledgement")
        record["turnIds"][native] = host
        self._native_turns[(record["nativeId"], native)] = host
        self._save(record)

    def _save(self, record: dict[str, Any]) -> None:
        self._journal.save_thread(record["id"], record)

    def _public(self, record: dict[str, Any]) -> dict[str, Any]:
        return {"id": record["id"], "model": record["model"], "cwd": record["cwd"],
                "engine": "codex", "nativeThreadId": record["nativeId"], "turns": []}

    def reconcile_terminal_turn(self, thread_id: str, turn_id: str,
                                turn: dict[str, Any]) -> bool:
        """Fence only the active mapped turn after a controller-owned read probe."""
        if (self._closing or self._failure is not None or not isinstance(thread_id, str)
                or not isinstance(turn_id, str) or not turn_id or not isinstance(turn, dict)
                or turn.get("id") != turn_id
                or turn.get("status") not in ("completed", "failed", "interrupted")):
            return False
        record = self._threads.get(thread_id)
        if (record is None or record.get("closed") or record.get("activeTurnId") not in (None, turn_id)
                or turn_id not in record.get("turnIds", {}).values()):
            return False
        # The native completion event may have already cleared this exact mapped
        # turn while host cleanup awaited. A different active turn is never touched.
        record.pop("activeTurnId", None)
        self._save(record)
        return True

    def _to_native(self, record: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        result = deepcopy(params)
        result["threadId"] = record["nativeId"]
        reverse = {host: native for native, host in record["turnIds"].items()}
        for key in ("turnId", "expectedTurnId"):
            if key in result:
                if result[key] not in reverse:
                    raise AppServerError("unknown native Codex turn identity")
                result[key] = reverse[result[key]]
        return result

    def _observe_activity(self, kind: str, payload: dict[str, Any]) -> None:
        observer = getattr(self, "activity_observer", None)
        if observer is None:
            return
        try:
            observer(kind, payload)
        except Exception:
            pass

    def _rewrite(self, value: Any, native_thread: str | None = None, kind: str | None = None) -> Any:
        if isinstance(value, list):
            return [self._rewrite(v, native_thread, kind) for v in value]
        if not isinstance(value, dict):
            return deepcopy(value)
        thread = value.get("threadId", native_thread)
        if kind == "thread":
            thread = value.get("id", thread)
        result = {}
        for key, item in value.items():
            if key in _IDENTITY_FIELDS or key == "id" and kind == "thread":
                result[key] = self._native_threads.get(item, item) if isinstance(item, str) else item
            elif key in {"turnId", "expectedTurnId"} or key == "id" and kind == "turn":
                result[key] = self._native_turns.get((thread, item), item) if isinstance(item, str) else item
            elif key == "requestId":
                result[key] = self._request_history.get(item, item)
            elif key in {"thread", "turn", "turns"}:
                result[key] = self._rewrite(item, thread, "turn" if key == "turns" else key)
            elif isinstance(item, (dict, list)):
                result[key] = self._rewrite(item, thread)
            else:
                result[key] = item
        return result

    async def _receive(self, message: AppServerMessage) -> None:
        # Never await a handler/RPC from AppServerClient's sole reader task.
        params = message.raw.get("params", {})
        if isinstance(params, dict):
            thread = params.get("thread")
            native_id = params.get("threadId") or (thread.get("id") if isinstance(thread, dict) else None)
            if isinstance(native_id, str) and native_id in self._native_threads:
                # Includes unowned successor notifications, but gives them no
                # host identity or tool authority. Account heartbeats are not
                # thread activity and cannot invalidate a quiescence probe.
                self._execution_epochs[native_id] = self._execution_epochs.get(native_id, 0) + 1
        self._queue.put_nowait(deepcopy(message.raw))

    async def _events(self) -> None:
        try:
            while True:
                raw = await self._queue.get()
                try:
                    await self._event(raw)
                finally:
                    self._queue.task_done()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._spawn(self._fail(exc))

    async def _event(self, raw: dict[str, Any]) -> None:
        params = raw.get("params", {})
        native_thread = params.get("threadId") or params.get("thread", {}).get("id")
        if native_thread and native_thread not in self._native_threads:
            if self._starting_thread:
                if len(self._deferred) >= 2048:
                    raise AppServerError("native Codex pre-ack event queue exceeded its bound")
                self._deferred.append(raw)
            return
        host = self._native_threads.get(native_thread)
        record = self._threads.get(host)
        native_turn = params.get("turnId") or params.get("turn", {}).get("id")
        if record and native_turn and (native_thread, native_turn) not in self._native_turns:
            pending = self._pending_turns.get(native_thread)
            if not pending:
                return  # Unowned/historical native turns cannot acquire host authority.
            self._bind_turn(record, native_turn, pending)
        mapped = self._rewrite(raw, native_thread)
        if "id" in raw:
            self._spawn(self._server_request(raw, mapped, record))
            return
        if record and raw.get("method") == "turn/completed":
            completed = self._native_turns.get((native_thread, native_turn))
            if record.get("activeTurnId") == completed:
                record.pop("activeTurnId", None)
                self._save(record)
        if host:
            mapped.setdefault("params", {}).setdefault("threadId", host)
        await self.emit(mapped)
        if raw.get("method") == "serverRequest/resolved":
            self._request_history.pop(params.get("requestId"), None)

    async def _flush_deferred(self) -> None:
        deferred, self._deferred = self._deferred, []
        for raw in deferred:
            await self._event(raw)

    async def _server_request(self, raw: dict[str, Any], mapped: dict[str, Any], record: dict[str, Any] | None) -> None:
        if raw.get("method") == "item/tool/call":
            params = mapped.get("params", {})
            name = params.get("tool", "")
            allowed = {"bello_" + t["name"] for t in _delegation_tools((record or {}).get("params", {}))}
            if not record or name not in allowed or not self.tool_handler:
                result = {"contentItems": [{"type": "inputText", "text": "Bello rejected an unconfigured delegation tool."}], "success": False}
            else:
                try:
                    result = await self.tool_handler({"threadId": record["id"], "turnId": params["turnId"],
                        "callId": "codex:" + record["id"] + ":" + str(params.get("callId", raw["id"])),
                        "name": name.removeprefix("bello_"), "arguments": params.get("arguments", {})})
                    result = {"contentItems": [{"type": "inputText", "text": c["text"]} for c in result.get("content", []) if c.get("type") == "text"],
                              "success": not result.get("isError", False)}
                except ValidationError as error:
                    # Do not expose rejected argument values or schema internals.
                    # A common milliseconds/seconds mistake is recoverable by
                    # waiting on the same child with valid arguments, not by
                    # stopping it and starting the work again.
                    text = "Bello delegation failed."
                    if name == "bello_wait_agent" and list(error.path) == ["timeout"]:
                        text = (
                            "Invalid wait_agent timeout. Use seconds from 0 to 3600 "
                            "(default 60); use 120 for two minutes, not 120000. "
                            "The wait was not executed; this argument error did not stop the child."
                        )
                    result = {"contentItems": [{"type": "inputText", "text": text}], "success": False}
                except Exception:
                    result = {"contentItems": [{"type": "inputText", "text": "Bello delegation failed."}], "success": False}
            await self._client.respond(raw["id"], result)
            return
        request_id = "codex:" + str(uuid4())
        self._requests[request_id] = raw["id"]
        self._request_history[raw["id"]] = request_id
        while len(self._request_history) > 4096:
            self._request_history.popitem(last=False)
        mapped["id"] = request_id
        if record and record["params"].get("approvalPolicy") == "never" and raw.get("method") in _APPROVALS:
            # This should not be emitted by approvalPolicy=never. Do not grant an escalation.
            await self.respond(request_id, {"permissions": {}} if "permissions" in raw["method"] else {"decision": "decline"})
            return
        await self.emit(mapped)

    async def respond(self, request_id, result=None, *, error=None, timeout=15) -> bool:
        native = self._requests.get(request_id)
        if native is None:
            return False
        await self._client.respond(native, result, error=error, timeout=timeout)
        self._requests.pop(request_id, None)
        return True

    def _spawn(self, operation) -> None:
        task = asyncio.create_task(operation)
        self._tasks.add(task)
        def finished(done):
            self._tasks.discard(done)
            if not done.cancelled() and done.exception() is not None and self._failure is None and not self._closing:
                self._spawn(self._fail(done.exception()))
        task.add_done_callback(finished)

    async def _transport_error(self, error: BaseException) -> None:
        self._spawn(self._fail(error))

    async def _fail(self, error: BaseException) -> None:
        if self._failure is not None:
            return
        self._failure = error
        self._loaded.clear()
        if self._client:
            try:
                await asyncio.wait_for(self._client.stop(), 10)
            except Exception as cleanup_error:
                error.add_note(f"Native process cleanup also failed: {type(cleanup_error).__name__}")
        for record in self._threads.values():
            if record.pop("activeTurnId", None):
                self._save(record)
        if self.on_error:
            result = self.on_error(error)
            if inspect.isawaitable(result):
                await result

    async def stop(self) -> None:
        if self._closing:
            return
        self._closing = True
        current = asyncio.current_task()
        if self._pump and self._pump is not current:
            self._pump.cancel()
            await asyncio.gather(self._pump, return_exceptions=True)
        tasks = [t for t in self._tasks if t is not current]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            if self._client:
                await self._client.stop()
            # Never delete tool scratch until the exact native process has
            # stopped successfully. Do not follow or delete replaced paths.
            for scratch, identities in tuple(self._windows_scratch_owned.items()):
                try:
                    scratch.lstat()
                except FileNotFoundError:
                    # Snapshot disposal or the tool itself may already have
                    # removed this exact leaf. Nothing is adopted or deleted.
                    del self._windows_scratch_owned[scratch]
                    continue
                for path, identity in identities:
                    if _scratch_directory_identity(path) != identity:
                        raise AppServerError("refusing cleanup of replaced native scratch")
                metadata = scratch.lstat()
                if (metadata.st_dev, metadata.st_ino) != identities[-1][1]:
                    raise AppServerError("refusing cleanup of replaced native scratch")
                remove_path_tree(scratch, stat_result=metadata)
                del self._windows_scratch_owned[scratch]
            self._windows_scratch.clear()
        finally:
            if self._bridge:
                await self._bridge.close()
            self._requests.clear()
            self._request_history.clear()
            self._loaded.clear()
            self._journal.close()
