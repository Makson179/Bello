"""API list prices of the models a run may use: what the stats screens (``stats.py``) count a run and its savings in.

Dollars per million tokens, from the providers' own price pages as of ``AS_OF``:
https://platform.claude.com/docs/en/about-claude/pricing, https://developers.openai.com/api/docs/pricing and
https://ai.google.dev/gemini-api/docs/pricing. A subscription is not billed by these prices: they only compare
models with one another. A model that is not listed has no price, and nothing is guessed for it. Google's page no
longer names gemini-4-argon: its price here is the last one it gave.
"""
from __future__ import annotations

import re
from typing import Any

AS_OF = "2026-12-26"

# model: (fresh input, cache read, cache write, output). The cache write is the short-lived one (Claude 5 minutes,
# GPT 30 minutes); where a provider names no price for it, it is the price of fresh input.
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-fable-5-2": (8, 0.2, 10, 40), "claude-fable-5-1": (10, 0.25, 12.5, 50), "claude-fable-5": (10, 1, 12.5, 50),
    "claude-opus-5-6": (4, 0.2, 5, 20), "claude-sonnet-5-6": (2, 0.1, 2.5, 10),
    "claude-opus-5-5": (4, 0.2, 5, 20), "claude-opus-5": (5, 0.5, 6.25, 25), "claude-opus-4-8": (5, 0.5, 6.25, 25),
    "claude-opus-4-7": (5, 0.5, 6.25, 25), "claude-opus-4-6": (5, 0.5, 6.25, 25),
    "claude-sonnet-5-5": (2, 0.1, 2.5, 10), "claude-sonnet-5": (2, 0.2, 2.5, 10), "claude-sonnet-4-6": (3, 0.3, 3.75, 15),
    "claude-haiku-5-5": (0.1, 0.01, 0.125, 0.5), "claude-haiku-4-5": (1, 0.1, 1.25, 5),
    "gpt-6-3-astra": (8, 0.4, 10, 40), "gpt-6-2-astra": (8, 0.4, 10, 40), "gpt-6-astra": (10, 1, 12.5, 50),
    "gpt-6-2-sol": (2, 0.1, 2.5, 10), "gpt-6-1-sol": (2, 0.1, 2.5, 10), "gpt-6-sol": (2, 0.2, 2.5, 10),
    "gpt-6-1-terra": (1, 0.05, 1.25, 5), "gpt-6-luna": (0.1, 0.01, 0.125, 0.5),
    "gpt-5-6-sol": (5, 0.5, 6.25, 30), "gpt-5-6-terra": (2, 0.2, 2.5, 12), "gpt-5-6-luna": (0.2, 0.02, 0.25, 1.2),
    "gpt-5-5": (5, 0.5, 5, 30),
    "gemini-4-carbon": (4, 0.2, 4, 20), "gemini-4-argon": (4, 0.2, 4, 20), "gemini-4-neon": (3, 0.15, 3, 15),
    "gemini-4-hydrogen": (1.5, 0.075, 1.5, 7.5), "gemini-3-8-flash": (1.5, 0.15, 1.5, 7.5),
}
# An introductory price and the moment it ends (epoch seconds): a request made before it is priced by it.
INTRODUCTORY: dict[str, tuple[float, tuple[float, float, float, float]]] = {
    "gemini-3-8-flash": (1_798_761_600, (0.75, 0.075, 0.75, 3.75)),  # through 2026-12-31
}
# A request with a longer prompt pays more for all of its tokens: (prompt tokens, times the input prices, times the output price).
LONG_PROMPT: dict[str, tuple[int, float, float]] = {"claude-haiku-5-5": (100_000, 5, 5)}
LONG_PROMPT.update({name: (272_000, 2, 1.5) for name in PRICES if name.startswith("gpt-")})


def price_key(model: Any) -> str:
    """``claude-code/claude-sonnet-5-5``, ``openrouter/anthropic/claude-sonnet-5.5`` and a dated id are one model."""

    name = str(model or "").rsplit("/", 1)[-1].strip().lower().replace(".", "-")
    return re.sub(r"(\[[^\]]*\]|-20\d{6})+$", "", name)


def list_price(model: Any, when: float | None = None) -> tuple[float, float, float, float] | None:
    """A model's price at a moment (epoch seconds; today's regular price without one); None for a model without a price."""

    key = price_key(model)
    if key not in PRICES:
        return None
    until, introductory = INTRODUCTORY.get(key, (0, PRICES[key]))
    return introductory if when is not None and when < until else PRICES[key]


def request_cost(model: Any, request: dict[str, Any]) -> float | None:
    """What one request's tokens cost at this model's list price, in dollars; None for a model without a price."""

    key = price_key(model)
    price = list_price(key, request.get("t"))
    if price is None:
        return None
    fresh, read, write, out = price
    inputs = request["fresh"] * fresh + request["read"] * read + request["write"] * write
    outputs = request["out"] * out
    limit, more_in, more_out = LONG_PROMPT.get(key, (0, 1, 1))
    # (a row that stands for a whole turn sums many prompts, so it says nothing about the length of one)
    if limit and request["input"] > limit and not request.get("wholeTurn"):
        inputs, outputs = inputs * more_in, outputs * more_out
    return (inputs + outputs) / 1e6
