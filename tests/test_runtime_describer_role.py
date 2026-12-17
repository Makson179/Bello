"""Bello's runtime gives the run map's describer a thread with no tools at all."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest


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


def test_the_asker_makes_at_most_8_reads_a_turn_and_no_other_role_is_limited(tmp_path):
    from supervisor.appserver import AppServerError
    from supervisor.asker import READS
    from supervisor.runtime.client import ASK_READ_LIMIT, RuntimeClient
    from supervisor.runtime.tools import tool_result

    assert ASK_READ_LIMIT == 8 and f"at most {ASK_READ_LIMIT} reads" in READS, "the prompt says the limit that is kept"
    work = tmp_path / "work"
    work.mkdir()
    ran: list[str] = []

    class Backend:
        async def stop(self):
            return None

        async def request(self, method, params, timeout=30):
            if method == "thread/start":
                return {"thread": {"id": params["threadId"], "reasoningEffort": params.get("effort")}}
            if method == "turn/start":
                return {"turn": {"id": params["turnId"], "status": "inProgress"}}
            return {}

    async def main() -> None:
        client = RuntimeClient(cwd=work, state_dir=tmp_path / "state", backends={"claude-code": Backend()})
        client.configure_run(runtime_enabled=True, async_tools=False)
        await client.start()

        async def host_call(params):  # the tool host: its own check of the turn, then an ordinary result
            client._scope_for(params["threadId"], params["turnId"])
            ran.append(params["callId"])
            return tool_result("text read")

        client._host.call = host_call
        try:
            threads = {}
            for role in ("asker", "runtime", "coder"):
                started = await client.thread_start({"belloRole": role, "cwd": str(work), "runtimeWorkspaceRoots": [str(work)],
                                                     "sandbox": "read-only", "approvalPolicy": "never",
                                                     "model": "claude-code/claude-sonnet-5-5", "effort": "medium",
                                                     "config": {"agents": {"enabled": False}}})
                threads[role] = started["thread"]["id"]

            async def turn(role):
                return (await client.turn_start({"threadId": threads[role], "input": []}))["turn"]["id"]

            async def read(role, turn_id, index):
                return await client._call_tool({"threadId": threads[role], "turnId": turn_id, "callId": f"call-{index}",
                                                "name": ("read_file", "search", "list_directory")[index % 3],
                                                "arguments": {"path": "."}})

            first = await turn("asker")
            results = [await read("asker", first, index) for index in range(1, 11)]
            assert ran == [f"call-{index}" for index in range(1, 9)], "reads 1-8 go to the host, the 9th and 10th do not"
            assert results[:8] == [tool_result("text read")] * 8
            refused = results[8]
            assert refused == tool_result(refused["content"][0]["text"], error=True), "an ordinary failed tool call"
            assert "read limit of 8 is reached" in refused["content"][0]["text"]
            assert "Answer from what you have read" in refused["content"][0]["text"] and results[9] == refused
            ran.clear()
            assert await read("asker", first, 2) == tool_result("text read") and ran == ["call-2"], "read 2 sent again: the same read"

            # A new turn: the count starts again, and the first turn's call ids are new reads in it. A late call of the
            # ended turn is refused by the host and counts for nothing.
            await client._emit({"method": "turn/completed", "params": {
                "threadId": threads["asker"], "turn": {"id": first, "status": "completed"}}}, engine="claude-code")
            second = await turn("asker")
            ran.clear()
            results = [await read("asker", second, index) for index in (1, 2, 3, 4)]
            with pytest.raises(AppServerError, match="inactive or stale"):
                await read("asker", first, 20)
            results += [await read("asker", second, index) for index in (11, 12, 13, 14, 15)]
            assert ran == ["call-1", "call-2", "call-3", "call-4", "call-11", "call-12", "call-13", "call-14"]
            assert results[:8] == [tool_result("text read")] * 8 and results[8] == refused

            for role in ("runtime", "coder"):
                ran.clear()
                turn_id = await turn(role)
                results = [await read(role, turn_id, index) for index in range(1, 25)]
                assert len(ran) == 24 and not any(result["isError"] for result in results), f"the {role} has no read limit"
        finally:
            await client.stop()

    asyncio.run(main())
