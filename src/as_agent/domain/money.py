"""Money helpers. All amounts are integer cents; rounding is ROUND_HALF_UP."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal


def div_round_half_up(numerator: int, denominator: int) -> int:
    """Integer division rounded half-up (ROUND_HALF_UP) to the nearest integer."""
    if denominator <= 0:
        raise ValueError("denominator must be positive")
    return int((Decimal(numerator) / Decimal(denominator)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def allocate_cents(total_cents: int, weights: list[int]) -> list[int]:
    """Allocate `total_cents` across lines by weight.

    Each share is rounded half-up to the cent; the rounding tail difference is
    added to the last item (spec: 尾差计入最后一件商品).
    """
    if not weights:
        return []
    weight_sum = sum(weights)
    if weight_sum <= 0:
        raise ValueError("weights must sum to a positive value")
    shares = [div_round_half_up(total_cents * w, weight_sum) for w in weights]
    shares[-1] += total_cents - sum(shares)
    return shares


def yuan(cents: int) -> str:
    """Format cents as a yuan string with two decimals, e.g. 12345 -> '123.45'."""
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100}.{cents % 100:02d}"
