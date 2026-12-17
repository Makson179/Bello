"""The run map and the stats with the ACP engine: harness names, the visible billing switch, unknown usage.

Made-up runs written with Bello's own writers (tests/support/real_run.py).
"""

from __future__ import annotations

from pathlib import Path

from supervisor.ui.mapbuilder import engine_name
from supervisor.ui.stats import StatsLedger
from tests.support.real_run import CODER, RealRun
from tests.test_ui_truthfix import build, one

ACP_MODEL = "acp-claude/sonnet"
FALLBACK = "anthropic/claude-sonnet-4-6"


def switch(run: RealRun, *, reason: str = "subscription_limit") -> None:
    """RuntimeClient._switch_to_fallback's notification, as the controller records it."""
    run.note("thread/billingRouteChanged", {
        "threadId": CODER, "turnId": run.turn, "reason": reason, "message": "made-up limit text",
        "from": {"engine": "acp", "provider": "acp-claude", "model": ACP_MODEL, "route": "subscription"},
        "to": {"engine": "pi", "provider": "anthropic", "model": FALLBACK, "route": "provider-api"},
    }, thread=CODER, turn=run.turn)


def test_acp_harnesses_have_their_own_names():
    assert engine_name("acp", "acp-claude/haiku") == "Claude Agent (ACP)"
    assert engine_name("acp", "acp-opencode/openai/gpt-5.5") == "OpenCode (ACP)"
    assert engine_name(None, "acp-antigravity/gemini-made-up") == "Antigravity (ACP)"
    assert engine_name(None, "opencode/big-pickle") == "Pi"  # Pi's API-key provider stays Pi


def test_a_billing_switch_is_a_key_step_and_the_agent_shows_its_new_route(tmp_path: Path):
    run = RealRun(tmp_path / "proj", coder_model=ACP_MODEL, completion_review=False, adversary=False)
    run.at(2).command("python3 -m unittest -q", output="FAILED (failures=1)", exit_code=1)
    run.at(5)
    switch(run)
    run.at(8).command("python3 -m unittest -q", output="OK")
    _engine, builder = build(run.project)
    row = one(builder, "^Switch to the API fallback anthropic/claude-sonnet-4-6")
    assert row["k"] == "billing" and row.get("key") == 1
    assert ["API fallback", "warn"] in row.get("p", [])
    coder = builder.agents["coder"].wire()
    assert coder["model"] == FALLBACK and coder["engine"] == "Pi"
    details = builder.node_details(row["id"])
    assert "billed to the API provider" in details["text"] and ACP_MODEL in details["text"]
    [route] = [block for block in details["blocks"] if block.get("label") == "Billing route"]
    assert f"To: {FALLBACK} (API billing" in route["text"] and "subscription limit" in route["text"]


def test_turns_without_reported_usage_are_counted_beside_the_totals():
    ledger = StatsLedger()
    base = {"actor": {"thread": "t1"}, "ts": 10.0}
    ledger._turn_finished({**base, "data": {"turn": "u1", "usage": {}, "usage_unknown": True}})
    ledger._turn_finished({**base, "data": {"turn": "u2", "usage": None, "usage_unknown": True}})
    assert set(ledger.unknown_turns) == {("t1", "u1"), ("t1", "u2")}
    assert ledger.requests == [], "no zero rows: totals and savings stay as they were"
