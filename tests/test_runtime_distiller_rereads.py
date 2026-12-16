"""A file the coder reads again passes whole; no model, process or network."""

from __future__ import annotations

import asyncio
import os

import pytest

from supervisor.runtime.distiller_policy import single_file_read
from supervisor.runtime.journal import RuntimeJournal
from supervisor.runtime.sandbox import SandboxResult
from supervisor.runtime.tools import ToolHost
from tests.test_runtime_distiller_exclusions import harness  # shared fake runner only


def real(path):
    return os.path.normcase(os.path.realpath(path))


@pytest.mark.parametrize("command", [
    "cat notes.txt", "cat -n notes.txt", "/bin/cat 'notes.txt'", "head -n 50 notes.txt", "head -20 notes.txt",
    "head --lines=5 notes.txt", "head -n -5 notes.txt", "tail -n +10 notes.txt", "tail -c 100 notes.txt",
    "nl -ba notes.txt", "nl -b a notes.txt", "sed -n '1,40p' notes.txt", "sed -n -e 5p -e '/def /p' notes.txt",
    "sed -ne 1,5p notes.txt", "sed --quiet --expression=3p notes.txt", "less notes.txt", "more notes.txt",
    "Get-Content notes.txt", "gc -Path notes.txt -TotalCount 20", "Get-Content -LiteralPath notes.txt -Tail 5",
    "Get-Content notes.txt -First 3 -Raw", "Get-Content -Head 3 notes.txt",
    "cat notes.txt 2>&1", "cat notes.txt 2>/dev/null", "cat notes.txt 2> /dev/null",
    "bash -lc 'cat notes.txt'", "sh -c \"head -n 5 notes.txt 2>&1\"", "zsh -c 'tail -n 3 notes.txt'",
    "pwsh -NoProfile -Command Get-Content notes.txt", "powershell -Command \"Get-Content -Path notes.txt\"",
    "pwsh.exe -c 'gc notes.txt'",
])
def test_one_plain_reader_of_one_file_is_a_file_read(tmp_path, command):
    assert single_file_read("exec_command", {"command": command}, workspace=tmp_path) == real(tmp_path / "notes.txt")


@pytest.mark.parametrize("command", [
    "cat notes.txt | head", "cat notes.txt; ls", "cat notes.txt && ls", "cat notes.txt || true", "cat notes.txt &",
    "cat notes.txt > copy.txt", "cat notes.txt >> copy.txt", "cat < notes.txt", "cat notes.txt 2>&1 > copy.txt",
    "cat *.txt", "cat note?.txt", "cat notes.[tx]xt", "cat {notes,other}.txt", "cat $FILE",
    "cat \"$HOME/notes.txt\"", "cat `ls`", "cat $(ls)", "cat ~/notes.txt", "cat <<EOF\nnotes\nEOF",
    "cat notes.txt other.txt", "cat", "cat -", "head -n 5", "tail -f notes.txt", "tail -F notes.txt",
    "tail --follow=name notes.txt", "sed -i -n 1p notes.txt", "sed -n 'w copy.txt' notes.txt",
    "sed -n 's/a/b/p' notes.txt", "sed '1,40p' notes.txt", "grep x notes.txt", "python -c 'print(1)'",
    "Get-Content -Wait notes.txt", "gc notes.txt,other.txt", "bash -lc 'cat notes.txt' extra",
    "bash -lc 'cat notes.txt | head'", "pwsh -Command 'Get-Content notes.txt | Select-Object -First 3'",
    "cd src && cat notes.txt", "cat notes.txt # note", "cat notes\\ copy.txt", "less +F notes.txt",
])
def test_shell_syntax_several_files_and_writers_are_not_a_file_read(tmp_path, command):
    assert single_file_read("exec_command", {"command": command}, workspace=tmp_path) is None


def test_a_read_resolves_from_its_cwd_or_the_workspace(tmp_path):
    (tmp_path / "src").mkdir()
    expected = real(tmp_path / "notes.txt")
    assert single_file_read("read_file", {"path": "notes.txt"}, workspace=tmp_path) == expected
    assert single_file_read("read_file", {"path": str(tmp_path / "notes.txt")}) == expected
    assert single_file_read("exec_command", {"command": "cat ../notes.txt", "cwd": "src"}, workspace=tmp_path) == expected
    # A poll has no command or cwd of its own: the original exec's are given.
    assert single_file_read("poll_command", {"session_id": "1", "cwd": "src"}, command="head -n 5 ../notes.txt",
                            workspace=tmp_path) == expected
    assert single_file_read("poll_command", {"session_id": "1"}, workspace=tmp_path) is None
    assert single_file_read("exec_command", {"command": "cat notes.txt"}) is None  # relative, no workspace
    assert single_file_read("search", {"path": "notes.txt", "pattern": "x"}, workspace=tmp_path) is None


@pytest.mark.skipif(os.name == "nt", reason="creating a symbolic link may need privileges on Windows")
def test_a_symbolic_link_and_its_target_are_the_same_file(tmp_path):
    (tmp_path / "notes.txt").write_text("notes\n", encoding="utf-8")
    (tmp_path / "link.txt").symlink_to(tmp_path / "notes.txt")
    assert (single_file_read("exec_command", {"command": "cat link.txt"}, workspace=tmp_path)
            == single_file_read("read_file", {"path": "notes.txt"}, workspace=tmp_path))


def text(name, result):
    return result["details"]["output"] if name in {"exec_command", "poll_command"} else result["content"][0]["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("first,again", [
    (("read_file", {"path": "notes.txt"}), ("exec_command", {"command": "cat notes.txt"})),
    (("exec_command", {"command": "cat notes.txt"}), ("read_file", {"path": "./notes.txt"})),
    (("exec_command", {"command": "head -n 50 notes.txt"}), ("exec_command", {"command": "sed -n '1,40p' notes.txt"})),
    (("read_file", {"path": "notes.txt", "offset": 2}), ("read_file", {"path": "notes.txt"})),
    (("read_file", {"path": "notes.txt"}), ("exec_command", {"command": "bash -lc 'cat ../notes.txt'", "cwd": "src"})),
])
async def test_a_file_read_again_passes_whole(harness, first, again):
    (harness.root / "src").mkdir()
    observed = []
    harness.host.observer = lambda kind, payload: observed.append(payload["outcome"]) if kind == "distill" else None
    distilled = await harness.call(first[0], {**first[1], "focus": "Read notes"}, "first")
    assert text(first[0], distilled) == "short\n"
    assert harness.selector_options == [{"file_read": True}]
    passed = await harness.call(again[0], {**again[1], "focus": "Read notes"}, "again")
    assert not passed["isError"]
    assert text(again[0], passed) == harness.output
    assert len(harness.selector_calls) == 1
    assert observed == ["changed", "reread"]


@pytest.mark.asyncio
async def test_other_commands_and_other_threads_are_still_distilled(harness):
    harness.scopes[("other", "turn")] = harness.scopes[("coder", "turn")]
    await harness.call("read_file", {"path": "notes.txt", "focus": "Read notes"}, "first")
    for call_id in ("tests-1", "tests-2"):
        result = await harness.call("exec_command", {"command": "pytest -q", "focus": "Check tests"}, call_id)
        assert result["details"]["output"] == "short\n"
    other = await harness.host.call({"threadId": "other", "turnId": "turn", "callId": "first", "name": "exec_command",
                                     "arguments": {"command": "cat notes.txt", "focus": "Read notes"}})
    assert other["details"]["output"] == "short\n"
    assert len(harness.selector_calls) == 4
    assert harness.selector_options == [{"file_read": True}, {}, {}, {"file_read": True}]


@pytest.mark.asyncio
async def test_a_read_without_focus_is_remembered_and_a_failed_read_is_not(harness):
    await harness.call("read_file", {"path": "notes.txt"}, "no-focus")
    again = await harness.call("read_file", {"path": "notes.txt", "focus": "Read notes"}, "again")
    assert again["content"][0]["text"] == harness.output
    assert not harness.selector_calls
    harness.exit_code = 1
    failed = await harness.call("exec_command", {"command": "cat missing.txt", "focus": "Read"}, "missing")
    assert failed["isError"] and failed["details"]["output"] == "short\n"
    harness.exit_code = 0
    created = await harness.call("exec_command", {"command": "cat missing.txt", "focus": "Read"}, "created")
    assert created["details"]["output"] == "short\n"
    assert len(harness.selector_calls) == 2


@pytest.mark.asyncio
async def test_a_poll_continues_its_command_read_and_is_not_a_reread(harness):
    release = asyncio.Event()
    tail = "first line of the notes\nsecond line of the notes\n"

    class Runner:
        def __init__(self, policy):
            pass

        async def run(self, command, cwd, timeout, on_output=None, *, cancel_event=None):
            await release.wait()
            await on_output(tail)
            return SandboxResult(tail, 0, .25)

    harness.host.runner_factory = Runner
    try:
        initial = await harness.call("exec_command", {
            "command": "cat notes.txt", "yield_time_ms": 0, "focus": "Read notes"}, "initial")
        assert initial["details"]["status"] == "running"
        release.set()
        polled = await harness.call("poll_command", {
            "session_id": initial["details"]["sessionId"], "yield_time_ms": 1000, "focus": "Read notes"}, "poll")
        assert polled["details"]["output"] == "short\n"
        assert harness.selector_options == [{"file_read": True}]
        again = await harness.call("exec_command", {"command": "cat notes.txt", "focus": "Read notes"}, "again")
        assert again["details"]["output"] == tail
        assert len(harness.selector_calls) == 1
    finally:
        release.set()
        await harness.host.close()


@pytest.mark.asyncio
async def test_the_read_files_survive_a_new_tool_host_and_journal(harness):
    first = await harness.call("read_file", {"path": "notes.txt", "focus": "Read notes"}, "first")
    assert first["content"][0]["text"] == "short\n"
    old = harness.host
    old.journal.close()
    journal = RuntimeJournal(old.journal.directory)
    harness.scopes[("coder", "resumed")] = harness.scopes[("coder", "turn")]
    try:
        resumed = ToolHost(journal, old.scope_for, old.approve, old.emit, old.delegate,
                           runner_factory=old.runner_factory, distill=old.distill)
        again = await resumed.call({"threadId": "coder", "turnId": "resumed", "callId": "again",
                                    "name": "exec_command", "arguments": {"command": "cat notes.txt", "focus": "Read"}})
        assert again["details"]["output"] == harness.output
        assert len(harness.selector_calls) == 1
        await resumed.close()
    finally:
        journal.close()
