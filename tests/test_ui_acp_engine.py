"""The run map and the stats with the ACP engine: harness names, unknown usage.

Made-up runs written with Bello's own writers (tests/support/real_run.py).
"""

from __future__ import annotations

from supervisor.ui.mapbuilder import engine_name
from supervisor.ui.stats import StatsLedger

def test_acp_harnesses_have_their_own_names():
    assert engine_name("acp", "acp-claude/haiku") == "Claude Agent (ACP)"
    assert engine_name("acp", "acp-opencode/openai/gpt-5.5") == "OpenCode (ACP)"
    assert engine_name(None, "acp-antigravity/gemini-made-up") == "Antigravity (ACP)"
    assert engine_name(None, "opencode/big-pickle") == "Pi"  # Pi's API-key provider stays Pi


def test_turns_without_reported_usage_are_counted_beside_the_totals():
    ledger = StatsLedger()
    base = {"actor": {"thread": "t1"}, "ts": 10.0}
    ledger._turn_finished({**base, "data": {"turn": "u1", "usage": {}, "usage_unknown": True}})
    ledger._turn_finished({**base, "data": {"turn": "u2", "usage": None, "usage_unknown": True}})
    assert set(ledger.unknown_turns) == {("t1", "u1"), ("t1", "u2")}
    assert ledger.requests == [], "no zero rows: totals and savings stay as they were"
