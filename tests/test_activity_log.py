"""The UI-only activity log: bounded, private-filtered, O_APPEND, never raising."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from supervisor import activity as activity_module
from supervisor.activity import ActivityLog, iter_records


def _records(path: Path) -> list[dict]:
    return list(iter_records(path.read_text(encoding="utf-8").splitlines()))


def _armed(tmp_path: Path, **kwargs) -> ActivityLog:
    log = ActivityLog(tmp_path / "activity.jsonl", enabled=True, **kwargs)
    log.arm(run_id="run-1", mode="fresh", generation=0, first_seq=0)
    return log


def test_nothing_is_written_before_arm_and_the_switch_turns_it_off(tmp_path, monkeypatch):
    log = ActivityLog(tmp_path / "activity.jsonl", enabled=True)
    log.write("mark", {"what": "ready"})
    assert not (tmp_path / "activity.jsonl").exists()

    monkeypatch.setenv("BELLO_ACTIVITY_LOG", "0")
    off = ActivityLog(tmp_path / "off.jsonl")
    off.arm(run_id="r", mode="fresh", generation=0, first_seq=0)
    off.write("mark", {"what": "ready"})
    assert not off.enabled
    assert not (tmp_path / "off.jsonl").exists()


def test_first_line_identifies_run_version_and_schema(tmp_path):
    log = _armed(tmp_path)
    meta = _records(tmp_path / "activity.jsonl")[0]
    assert meta["kind"] == "run.meta"
    assert meta["schema"] == 1
    assert meta["run_id"] == "run-1"
    assert meta["mode"] == "fresh"
    assert meta["pid"] == os.getpid()
    from supervisor import __version__
    assert meta["bello_version"] == __version__
    assert log.records_written == 1


def test_writes_are_appends_of_whole_lines(tmp_path):
    log = _armed(tmp_path)
    path = tmp_path / "activity.jsonl"
    inode = path.stat().st_ino

    def worker(index: int) -> None:
        for step in range(50):
            log.mark("deliver", text="x" * (index * 37 % 500), chars=step)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 + 8 * 50
    assert all(json.loads(line)["v"] == 1 for line in lines)
    # O_APPEND: the same file grows, it is never replaced.
    assert path.stat().st_ino == inode


def test_command_item_is_bounded_and_keeps_numbers(tmp_path):
    log = _armed(tmp_path)
    long_command = "npm test -- " + "x" * 5000
    output = "\n".join(f"line {n}" for n in range(2000))
    log.notification("item/completed", {
        "threadId": "t1", "turnId": "u1",
        "item": {"id": "i1", "type": "commandExecution", "command": long_command, "cwd": "/w",
                 "status": "failed", "exitCode": 255, "durationMs": 1234, "aggregatedOutput": output,
                 "commandActions": [{"type": "read", "path": "a.txt", "name": "a.txt"}]},
    }, seq=7, thread_id="t1", turn_id="u1", item_id="i1")
    record = _records(tmp_path / "activity.jsonl")[-1]
    assert record["kind"] == "item" and record["type"] == "commandExecution"
    assert record["seq"] == 7 and record["item"] == "i1" and record["phase"] == "completed"
    assert len(record["command"]) <= activity_module.COMMAND_LIMIT
    assert record["exit"] == 255 and record["duration_ms"] == 1234
    assert len(record["output_tail"]) <= 400 and record["output_chars"] == len(output)
    assert record["actions"] == [{"type": "read", "path": "a.txt", "name": "a.txt"}]


def test_file_tools_never_copy_file_contents(tmp_path):
    log = _armed(tmp_path)
    secret_body = "BODY-THAT-MUST-NOT-LEAK " * 50
    log.notification("item/completed", {
        "item": {"id": "w", "type": "fileChange", "tool": "write_file",
                 "arguments": {"path": "a.py", "content": secret_body},
                 "changes": [{"path": f"/w/f{n}.py", "kind": {"type": "update"}} for n in range(25)],
                 "aggregatedOutput": secret_body},
    }, seq=1, thread_id="t", turn_id="u", item_id="w")
    log.notification("item/completed", {
        "item": {"id": "r", "type": "fileRead", "tool": "search", "paths": ["/w/src"],
                 "arguments": {"pattern": "loadState", "old_text": secret_body},
                 "aggregatedOutput": secret_body},
    }, seq=2, thread_id="t", turn_id="u", item_id="r")
    text = (tmp_path / "activity.jsonl").read_text(encoding="utf-8")
    assert "BODY-THAT-MUST-NOT-LEAK" not in text
    write, read = _records(tmp_path / "activity.jsonl")[-2:]
    assert len(write["changes"]) == activity_module.LIST_LIMIT and write["changes_total"] == 25
    assert write["changes"][0] == {"path": "/w/f0.py", "kind": "update"}
    assert read["query"] == "loadState" and read["output_chars"] == len(secret_body)


def test_messages_reasoning_plan_and_usage(tmp_path):
    log = _armed(tmp_path)
    log.notification("item/completed", {"item": {"id": "m", "type": "agentMessage", "text": "A" * 2000}},
                     seq=3, thread_id="t", turn_id="u", item_id="m")
    log.notification("item/completed", {"item": {"id": "r", "type": "reasoning", "summary": ["Plan the tests", {"text": "then run"}]}},
                     seq=4, thread_id="t", turn_id="u", item_id="r")
    log.notification("turn/plan/updated", {"threadId": "t", "explanation": "why", "plan": [
        {"step": f"step {n}", "status": "completed" if n < 3 else "pending"} for n in range(30)]},
        seq=5, thread_id="t", turn_id="u", item_id=None)
    usage = {"threadId": "t", "tokenUsage": {"total": {"inputTokens": 900, "cachedInputTokens": 100, "outputTokens": 50,
                                                       "reasoningOutputTokens": 7, "totalTokens": 950},
                                             "last": {"inputTokens": 400, "outputTokens": 20}, "modelContextWindow": 272000}}
    log.notification("thread/tokenUsage/updated", usage, seq=6, thread_id="t", turn_id="u", item_id=None)
    log.notification("thread/tokenUsage/updated", usage, seq=7, thread_id="t", turn_id="u", item_id=None)
    limits = {"rateLimits": {"primary": {"usedPercent": 12.5, "windowDurationMins": 300, "resetsAt": 1789500000}}}
    log.notification("account/rateLimits/updated", limits, seq=8, thread_id=None, turn_id=None, item_id=None)
    log.notification("account/rateLimits/updated", limits, seq=9, thread_id=None, turn_id=None, item_id=None)
    records = _records(tmp_path / "activity.jsonl")
    message, reasoning, plan, usage_record, limit_record = records[1:]
    assert len(message["text"]) <= activity_module.TEXT_PREVIEW and message["text_chars"] == 2000
    assert reasoning["text"] == "Plan the tests\nthen run"
    assert len(plan["steps"]) == activity_module.PLAN_STEPS
    assert usage_record["total"] == {"input": 900, "cached_input": 100, "output": 50, "reasoning": 7, "total": 950}
    assert usage_record["context"] == 420 and usage_record["window"] == 272000
    assert limit_record["primary"] == {"used_pct": 12.5, "window_min": 300, "resets_at": 1789500000.0}
    # Identical repeats are not written again.
    assert len(records) == 6


def test_turn_usage_from_claude_and_pi_shapes(tmp_path):
    log = _armed(tmp_path)
    log.notification("turn/completed", {"turn": {"id": "u", "status": "completed", "usage": {
        "input_tokens": 12, "cache_read_input_tokens": 3000, "cache_creation_input_tokens": 70,
        "output_tokens": 500, "output_tokens_details": {"thinking_tokens": 40}}}},
        seq=1, thread_id="c", turn_id="u", item_id=None)
    log.notification("turn/completed", {"turn": {"id": "v", "status": "completed", "usage": {
        "input": 10, "output": 20, "cacheRead": 30, "cacheWrite": 5, "totalTokens": 65, "cost": {"total": 0.0123}}}},
        seq=2, thread_id="p", turn_id="v", item_id=None)
    claude, pi = _records(tmp_path / "activity.jsonl")[1:]
    assert claude["usage"] == {"input": 12, "cached_input": 3000, "cache_write": 70, "output": 500, "reasoning": 40}
    assert pi["usage"]["cost_usd"] == 0.012 and pi["usage"]["cached_input"] == 30


def test_compaction_receipts_and_native_codex_context_before(tmp_path):
    log = _armed(tmp_path)
    log.notification("thread/tokenUsage/updated", {"tokenUsage": {"last": {"inputTokens": 30000, "outputTokens": 4000}}},
                     seq=1, thread_id="x", turn_id="u", item_id=None)
    log.notification("item/started", {"item": {"id": "cc", "type": "contextCompaction"}},
                     seq=2, thread_id="x", turn_id="u", item_id="cc")
    log.notification("thread/contextCompaction", {"status": "completed", "tokensBefore": 50000, "tokensAfter": 9000,
                                                  "requestedThresholdTokens": 48000, "contextWindow": 200000, "attempts": 1},
                     seq=3, thread_id="p", turn_id="u", item_id=None)
    log.notification("thread/contextCompacted", {"previousTokens": 28410, "freshTokens": 7260, "summarizedRounds": 5,
                                                 "retainedRounds": 2, "effectiveThresholdTokens": 16000, "trigger": "threshold"},
                     seq=4, thread_id="c", turn_id=None, item_id=None)
    _, _, native, pi, claude = _records(tmp_path / "activity.jsonl")
    assert native["type"] == "contextCompaction" and native["ctx_before"] == 34000
    assert pi == {**pi, "engine": "pi", "status": "completed", "before": 50000, "after": 9000, "threshold": 48000}
    assert claude["before"] == 28410 and claude["after"] == 7260 and claude["summarized_rounds"] == 5


def test_private_input_filter_removes_free_text_but_keeps_shape(tmp_path):
    log = _armed(tmp_path, private_filter=lambda value: "PLAN.md" in json.dumps(value))
    log.notification("item/completed", {"item": {"id": "i", "type": "commandExecution", "command": "cat PLAN.md",
                                                 "cwd": "/w", "exitCode": 0, "aggregatedOutput": "plan text"}},
                     seq=9, thread_id="t", turn_id="u", item_id="i")
    record = _records(tmp_path / "activity.jsonl")[-1]
    assert record["redacted"] is True
    assert "command" not in record and "output_tail" not in record and "cwd" not in record
    assert record["exit"] == 0 and record["seq"] == 9
    assert "PLAN.md" not in (tmp_path / "activity.jsonl").read_text(encoding="utf-8")


def test_filter_errors_redact_instead_of_leaking(tmp_path):
    def broken(_value):
        raise RuntimeError("cannot decide")

    log = _armed(tmp_path, private_filter=broken)
    log.mark("deliver", text="maybe private")
    assert "maybe private" not in (tmp_path / "activity.jsonl").read_text(encoding="utf-8")


def test_write_failures_disable_the_log_without_raising(tmp_path):
    target = tmp_path / "activity.jsonl"
    target.mkdir()
    log = ActivityLog(target, enabled=True)
    log.arm(run_id="r", mode="fresh", generation=0, first_seq=0)
    for _ in range(5):
        log.mark("ready")
    assert not log.enabled


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_a_symlinked_log_is_never_followed(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("", encoding="utf-8")
    link = tmp_path / "activity.jsonl"
    link.symlink_to(outside)
    log = ActivityLog(link, enabled=True)
    log.arm(run_id="r", mode="fresh", generation=0, first_seq=0)
    log.mark("ready")
    assert outside.read_text(encoding="utf-8") == ""


def test_runtime_host_events_spawn_result_distill_and_jobs(tmp_path):
    log = _armed(tmp_path)
    log.client_event("spawn", {"parent": "p", "child": "c", "model": "claude-code/claude-sonnet-5", "effort": "medium",
                               "message": "Survey table renderers\n" + "detail " * 400})
    log.client_event("child.result", {"parent": "p", "child": "c", "findings": ["Done.", "Summary"]})
    log.client_event("distill", {"engine": "host", "thread": "p", "item": "tool-1", "outcome": "changed",
                                 "in_bytes": 27280, "out_bytes": 3760})
    log.client_event("job", {"state": "queued", "thread": "p", "item": "tool-2"})
    spawn, result, distill, job = _records(tmp_path / "activity.jsonl")[1:]
    assert spawn["child"] == "c" and spawn["message"].startswith("Survey table renderers")
    assert len(spawn["message"]) <= activity_module.TEXT_PREVIEW and spawn["message_chars"] > 2000
    assert result["messages"] == 2 and result["text"] == "Done.\n\nSummary"
    assert distill["in_bytes"] == 27280 and distill["out_bytes"] == 3760
    assert job["state"] == "queued"


def test_lines_never_exceed_the_limit(tmp_path):
    log = _armed(tmp_path)
    log.write("mark", {"what": "x", "blob": "y" * (activity_module.LINE_LIMIT * 2)})
    line = (tmp_path / "activity.jsonl").read_text(encoding="utf-8").splitlines()[-1]
    assert len(line.encode("utf-8")) <= activity_module.LINE_LIMIT
    assert json.loads(line)["truncated"] is True


def test_a_command_keeps_its_whole_line_and_the_start_and_the_end_of_its_output(tmp_path):
    log = _armed(tmp_path)
    script = "python3 - <<'EOF'\n" + "\n".join(f"print({n})" for n in range(150)) + "\nEOF"
    listing = "\n".join(f"file{n}.py" for n in range(30)) + "\n" + "\n".join(f"line {n}" for n in range(300))
    log.notification("item/completed", {"threadId": "t", "turnId": "u", "item": {
        "id": "c", "type": "commandExecution", "command": script, "cwd": "/w", "status": "completed", "exitCode": 0,
        "aggregatedOutput": listing}}, seq=1, thread_id="t", turn_id="u", item_id="c")
    log.notification("item/completed", {"threadId": "t", "turnId": "u", "item": {
        "id": "s", "type": "commandExecution", "command": "true", "cwd": "/w", "status": "completed", "exitCode": 0,
        "aggregatedOutput": "ok\n"}}, seq=2, thread_id="t", turn_id="u", item_id="s")
    long_run, short_run = _records(tmp_path / "activity.jsonl")[-2:]
    # the whole command line, the script fed through stdin included
    assert len(script) > 1000 and long_run["command"] == script
    # the start of the output (what a listing showed) as well as its end
    assert long_run["output_head"].splitlines()[:3] == ["file0.py", "file1.py", "file2.py"]
    assert long_run["output_tail"].endswith("line 299") and len(long_run["output_head"]) <= activity_module.OUTPUT_EDGE
    # a short output is kept once, as its end
    assert short_run["output_tail"] == "ok" and "output_head" not in short_run


def test_a_write_or_an_edit_records_the_lines_it_added_and_removed(tmp_path):
    log = _armed(tmp_path)
    log.notification("item/completed", {"item": {"id": "w", "type": "fileChange", "tool": "write_file", "changes": [
        {"path": "/w/a.py", "kind": {"type": "update"}, "added": 42, "removed": 7},
        {"path": "/w/new.py", "kind": {"type": "update"}, "added": 12, "removed": 0, "created": True}]}},
        seq=1, thread_id="t", turn_id="u", item_id="w")
    # an engine that gives a unified diff instead: the lines are counted from it
    log.notification("item/completed", {"item": {"id": "d", "type": "fileChange", "changes": [
        {"path": "/w/b.py", "kind": {"type": "update"}, "diff": "--- a/b.py\n+++ b/b.py\n@@ -1 +1,2 @@\n-old\n+new\n+more\n"}]}},
        seq=2, thread_id="t", turn_id="u", item_id="d")
    write, diffed = _records(tmp_path / "activity.jsonl")[-2:]
    assert write["changes"] == [{"path": "/w/a.py", "kind": "update", "added": 42, "removed": 7},
                                {"path": "/w/new.py", "kind": "update", "added": 12, "removed": 0, "created": True}]
    assert diffed["changes"] == [{"path": "/w/b.py", "kind": "update", "added": 2, "removed": 1}]
