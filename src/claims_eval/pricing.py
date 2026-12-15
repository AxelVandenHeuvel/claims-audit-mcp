"""Rough cost estimate from token usage. Estimates only: check your Console for real billing.

Rates are USD per million tokens (first-party API list prices). Cache writes are
billed at 1.25x input and cache reads at the listed read rate.
"""

from __future__ import annotations

from claims_eval.models import TokenUsage

# model: (input, output, cache_read)
_PRICES_PER_MTOK: dict[str, tuple[float, float, float]] = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}
_CACHE_WRITE_MULTIPLIER = 1.25


def estimate_cost_usd(model: str, usage: TokenUsage) -> float | None:
    """Estimated cost, or None for a model without a known price."""
    prices = _PRICES_PER_MTOK.get(model)
    if prices is None:
        return None
    input_rate, output_rate, cache_read_rate = prices
    cost = (
        usage.input_tokens * input_rate
        + usage.cache_creation_input_tokens * input_rate * _CACHE_WRITE_MULTIPLIER
        + usage.cache_read_input_tokens * cache_read_rate
        + usage.output_tokens * output_rate
    ) / 1_000_000
    return round(cost, 4)
