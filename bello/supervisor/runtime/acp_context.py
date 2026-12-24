"""Bello's own record of an ACP thread's work, for No Need For Context and handoffs.

An ACP harness keeps its conversation private, but every tool call of a Bello
session passes through Bello's tool host and every reply arrives as
``session/update``.  This module keeps those as *rounds* in the same persisted
shape as the Claude Code engine (``claude_context``), so the same policy,
partition, summary prompt and bootstrap are reused:

- NNC: the older rounds are summarized by a tool-less call on the same
  subscription, and the thread continues in a new ACP session that receives the
  summary and the retained rounds;
- a lost session (Bello restarted, the harness exited) continues in a new
  session seeded the same way, without a summary;
- an explicit API fallback receives the same plain-text handoff.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from supervisor.runtime import claude_context
from supervisor.runtime.claude_context import (  # noqa: F401  (re-exported for the ACP engine)
    CHECKPOINT_RETRY_LIMIT, CONTINUE_PROMPT, DEFAULT_RETAIN_TOKENS, DEFAULT_THRESHOLD, SUMMARY_ATTEMPTS,
    SUMMARY_SYSTEM, checkpoint_due, estimate_tokens, inspect_handoff, note_checkpoint_commit,
    note_checkpoint_failure, observe_size, partition_rounds, pause_after_loop, retry_note, summary_prompt,
)


# Tool results are kept whole in the record of rounds, but a single huge result is cut so one
# round cannot dominate a handoff; the full output stays in Bello's evidence and journal.
_RESULT_CHARS = 24_000
_HANDOFF_RETAIN_TOKENS = DEFAULT_RETAIN_TOKENS


def context_policy(value: Any) -> dict[str, Any]:
    return claude_context.context_policy(value)


def new_context() -> dict[str, Any]:
    state = claude_context.new_context()
    state["used"] = None
    state["size"] = None
    return state


def begin_request(state: dict[str, Any], prompt: str) -> None:
    claude_context.begin_request(state, prompt)


def append_input(state: dict[str, Any], text: str) -> None:
    claude_context.append_input(state, text, steering=True)


def observe_text(state: dict[str, Any], text: str) -> None:
    state["pending"].append({"role": "assistant", "content": [{"type": "text", "text": text}]})


def observe_tool(state: dict[str, Any], turn_id: str | None, name: str, arguments: dict[str, Any],
                 result: dict[str, Any]) -> None:
    """One tool call and its result close a round (the model needed the result to continue)."""
    text = "\n".join(block.get("text", "") for block in result.get("content", [])
                     if isinstance(block, dict) and block.get("type") == "text")
    if len(text) > _RESULT_CHARS:
        text = text[:_RESULT_CHARS // 2] + "\n[... cut in Bello's record ...]\n" + text[-_RESULT_CHARS // 2:]
    state["pending"].append({"role": "assistant", "content": [{"type": "tool_use", "name": name,
                                                               "input": deepcopy(arguments)}]})
    state["pending"].append({"role": "tool", "content": [{"type": "tool_result", "is_error": result.get("isError") is True,
                                                          "content": text}]})
    claude_context.finish_round(state, turn_id or "")


def trim_rounds(state: dict[str, Any], keep_tokens: int = 4 * DEFAULT_RETAIN_TOKENS) -> None:
    """Keep only the newest whole rounds within ``keep_tokens`` (threads without No Need For Context)."""
    rounds = state["rounds"]
    size, start = 0, len(rounds)
    while start > 0 and size < keep_tokens:
        start -= 1
        size += estimate_tokens(rounds[start])
    if start > 0:
        del rounds[:start]


def finish_round(state: dict[str, Any], turn_id: str | None) -> None:
    claude_context.finish_round(state, turn_id or "")


def observe_usage(state: dict[str, Any], used: int, size: int | None) -> None:
    state["used"] = used
    if size is not None:
        state["size"] = size


def mark_session_lost(state: dict[str, Any]) -> None:
    """The harness session is gone: the next session must start from Bello's record."""
    if state.get("rounds") or state.get("summary") or state.get("pending"):
        state["bootstrapPending"] = True


# What a summary is expected to take in a new session (its target length is SUMMARY_TARGET_CHARS).
SUMMARY_ALLOWANCE_TOKENS = 2_000


def fresh_estimate(state: dict[str, Any], policy: dict[str, Any]) -> int:
    """Bello's size estimate of a new session after a checkpoint: the retained rounds (by the policy), the task,
    the pending input and a summary allowance. The harness's own prompt is added by the caller."""
    _older, retained = partition_rounds(state, policy)
    return (estimate_tokens({"rounds": retained, "pending": state.get("pending") or []})
            + estimate_tokens([state.get("originalRequest") or "", state.get("activeRequest") or ""])
            + min(SUMMARY_ALLOWANCE_TOKENS, int(policy.get("thresholdTokens") or 0) // 8))


def bootstrap_preview(state: dict[str, Any]) -> str:
    """The text a new session would start from (for sizing)."""
    return claude_context.bootstrap_prompt(_bounded(state))


def take_bootstrap(state: dict[str, Any] | None) -> str | None:
    if not isinstance(state, dict) or not state.get("bootstrapPending"):
        return None
    state["bootstrapPending"] = False
    return claude_context.bootstrap_prompt(_bounded(state))


def _bounded(state: dict[str, Any]) -> dict[str, Any]:
    """The state with only the newest rounds that fit the retained budget (older ones are on disk)."""
    copy = deepcopy(state)
    _older, retained = partition_rounds(copy, {"enabled": True, "thresholdTokens": DEFAULT_THRESHOLD,
                                               "retainTokens": _HANDOFF_RETAIN_TOKENS})
    copy["rounds"] = retained
    return copy


def handoff_text(state: dict[str, Any] | None, turns: list[dict[str, Any]], developer: str) -> str | None:
    """Plain-text handoff for an API fallback; None when the thread has no history to carry."""
    if not isinstance(state, dict) or not (state.get("rounds") or state.get("pending") or state.get("summary")):
        return None
    return (
        "The earlier part of this task ran on another model, which stopped (its subscription could not "
        "continue). Continue the same task from where it stopped. The workspace on disk already contains its "
        "changes.\n\n" + claude_context.bootstrap_prompt(_bounded(state))
    )
