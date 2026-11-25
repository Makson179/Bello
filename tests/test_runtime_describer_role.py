"""Bello's runtime gives the run map's describer a thread with no tools at all."""
from __future__ import annotations

import asyncio
from typing import Any


def test_the_describer_role_gets_no_tools_no_async_tools_and_no_context_compaction(tmp_path):
    from supervisor.runtime.client import RuntimeClient

    work = tmp_path / "work"
    work.mkdir()
    seen: list[dict[str, Any]] = []

    class Backend:
        async def stop(self):
            return None

        async def request(self, method, params, timeout=30):
            seen.append({"method": method, **params})
            if method == "thread/start":
                return {"thread": {"id": params["threadId"], "reasoningEffort": params.get("effort")}}
            return {}

    async def main() -> list[dict[str, Any]]:
        client = RuntimeClient(cwd=work, state_dir=tmp_path / "state", backends={"claude-code": Backend()})
        client.configure_run(runtime_enabled=True, async_tools=True)
        await client.start()
        try:
            for role in ("describer", "runtime"):
                await client.thread_start({"belloRole": role, "cwd": str(work), "sandbox": "read-only",
                                           "approvalPolicy": "never", "model": "claude-code/claude-haiku-5-5", "effort": "low",
                                           "config": {"agents": {"enabled": False}}})
        finally:
            await client.stop()
        return seen

    starts = [entry for entry in asyncio.run(main()) if entry["method"] == "thread/start"]
    describer, runtime = starts
    assert describer["tools"] == [] and describer["asyncTools"] is False
    assert describer["noNeedForContext"]["enabled"] is False and describer["networkAccess"] is False
    assert runtime["tools"], "the runtime supervisor keeps its read-only tools"


def test_the_asker_role_reads_the_project_and_does_nothing_else(tmp_path):
    from supervisor.runtime.client import RuntimeClient

    work = tmp_path / "work"
    work.mkdir()
    seen: list[dict[str, Any]] = []

    class Backend:
        async def stop(self):
            return None

        async def request(self, method, params, timeout=30):
            seen.append({"method": method, **params})
            if method == "thread/start":
                return {"thread": {"id": params["threadId"], "reasoningEffort": params.get("effort")}}
            return {}

    async def main() -> None:
        client = RuntimeClient(cwd=work, state_dir=tmp_path / "state", backends={"claude-code": Backend()})
        client.configure_run(runtime_enabled=True, async_tools=True)
        await client.start()
        try:
            for role in ("asker", "asker_at_moment"):
                await client.thread_start({"belloRole": role, "cwd": str(work), "runtimeWorkspaceRoots": [str(work)],
                                           "sandbox": "read-only", "approvalPolicy": "never",
                                           "model": "claude-code/claude-sonnet-5-5", "effort": "medium",
                                           "config": {"agents": {"enabled": False}}})
        finally:
            await client.stop()

    asyncio.run(main())
    start, at_moment = [entry for entry in seen if entry["method"] == "thread/start"]
    assert sorted(tool["name"] for tool in start["tools"]) == ["list_directory", "read_file", "search"]
    assert start["asyncTools"] is False and start["networkAccess"] is False
    assert at_moment["tools"] == [], "a replay before its end: its files hold the future, so nothing to read"
