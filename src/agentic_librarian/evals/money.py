"""Dollar amounts as the eval shows them: one rule for the terminal, the reports and the refusals (GH #190).

Two decimals hide a small run: the first Claude smoke turn cost $0.0043 and read "$0.00". So an amount under a dollar
shows four decimals, and one under a hundredth of a cent says so; a dollar or more reads as it always did.
"""

from __future__ import annotations

# Under this the amount would round to a figure of a dollar or more at two decimals: shown with two, as it reads.
_WHOLE_DOLLAR = 0.995
_SMALLEST_SHOWN = 0.0001


def usd(amount: float) -> str:
    """The amount with a dollar sign: two decimals from a dollar up (and for exactly zero), four below.

    Args:
        amount: Dollars; negative for a shortfall.

    Returns:
        ``"$12.34"``, ``"$0.0043"``, ``"$0.00"``, or ``"under $0.0001"`` for a non-zero amount too small for four
        decimals (``"-"`` before it when negative).
    """
    size = abs(amount)
    if amount == 0 or size >= _WHOLE_DOLLAR:
        return f"${amount:.2f}"
    if size < _SMALLEST_SHOWN:
        return f"{'-' if amount < 0 else ''}under ${_SMALLEST_SHOWN:.4f}"
    return f"${amount:.4f}"
