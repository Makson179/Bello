"""Pi compaction receipts are journalled with the same bounded counters as Claude's."""
from __future__ import annotations

from supervisor.controller_parts.event_protocol import _bounded_subagent_event_payload

PRIVATE_SUMMARY = "SUMMARY TEXT THAT MUST NOT BE JOURNALLED"


def test_completed_pi_compaction_maps_to_claude_counters() -> None:
    payload = _bounded_subagent_event_payload("thread/contextCompaction", {
        "threadId": "pi-thread", "turnId": "turn", "status": "completed", "attempts": 1,
        "tokensBefore": 52000, "tokensAfter": 9100, "retainedTokens": 8000, "nextCheckTokens": 57000,
        "requestedThresholdTokens": 48000, "effectiveThresholdTokens": 48000, "contextWindow": 200000,
        "model": "openrouter/qwen", "provider": "openrouter", "usage": [{"input": 1}], "transactionId": "tx-1",
        "summary": PRIVATE_SUMMARY,
    })
    assert payload == {
        "status": "completed",
        "configured_threshold_tokens": 48000,
        "effective_threshold_tokens": 48000,
        "previous_tokens": 52000,
        "fresh_tokens": 9100,
        "trigger": "threshold",
    }


def test_failed_pi_compaction_keeps_the_failure_shape() -> None:
    payload = _bounded_subagent_event_payload("thread/contextCompaction", {
        "status": "failed", "tokensBefore": 61000, "tokensAfter": 61000, "nextCheckTokens": 65800,
        "requestedThresholdTokens": 48000, "effectiveThresholdTokens": 48000, "failureReason": "summary_timeout",
        "checkpointRolledBack": True, "message": PRIVATE_SUMMARY,
    })
    assert payload == {
        "status": "failed",
        "configured_threshold_tokens": 48000,
        "effective_threshold_tokens": 48000,
        "previous_tokens": 61000,
        "projected_tokens": 61000,
        "retry_at_tokens": 65800,
        "original_context_continues": True,
        "stage": "replacement",
        "category": "timeout",
        "trigger": "threshold",
    }
    assert PRIVATE_SUMMARY not in repr(payload)


def test_unknown_or_malformed_pi_receipts_stay_empty_and_bounded() -> None:
    assert _bounded_subagent_event_payload("thread/contextCompaction", {"status": "bogus"}) == {}
    payload = _bounded_subagent_event_payload("thread/contextCompaction", {
        "status": "completed", "tokensBefore": -5, "tokensAfter": "lots", "requestedThresholdTokens": 10**15})
    assert payload == {"status": "completed", "trigger": "threshold"}


def test_claude_receipts_are_unchanged() -> None:
    params = {"generation": 1, "retainedRounds": 1, "summarizedRounds": 3, "previousTokens": 28410,
              "freshTokens": 7260, "configuredThresholdTokens": 12000, "effectiveThresholdTokens": 12000,
              "historyRepresentation": "quoted-transcript", "trigger": "threshold"}
    assert _bounded_subagent_event_payload("thread/contextCompacted", params) == {
        "generation": 1, "retained_rounds": 1, "summarized_rounds": 3, "previous_tokens": 28410,
        "fresh_tokens": 7260, "configured_threshold_tokens": 12000, "effective_threshold_tokens": 12000,
        "history_representation": "quoted-transcript", "trigger": "threshold",
    }
