"""How the eval shows dollars (GH #190): small sums honestly, a dollar or more as it always read."""

from __future__ import annotations

import pytest

from agentic_librarian.evals.money import usd


@pytest.mark.parametrize(
    ("amount", "shown"),
    [
        # The first Claude smoke turn: two decimals showed "$0.00".
        (0.0043377, "$0.0043"),
        (0.08, "$0.0800"),
        (0.5, "$0.5000"),
        (0.9949, "$0.9949"),
        # A dollar or more reads as it did before.
        (0.996, "$1.00"),
        (1.0, "$1.00"),
        (1.5, "$1.50"),
        (4.2449, "$4.24"),
        (59.99, "$59.99"),
        (60.0, "$60.00"),
        (1234.5, "$1234.50"),
        # Nothing is nothing.
        (0.0, "$0.00"),
        # Too small for four decimals is said, never "$0.0000".
        (0.00004, "under $0.0001"),
        # A shortfall keeps its sign.
        (-0.05, "$-0.0500"),
        (-2.5, "$-2.50"),
        (-0.00004, "-under $0.0001"),
    ],
)
def test_amounts_are_shown_with_enough_decimals_to_be_honest(amount: float, shown: str) -> None:
    assert usd(amount) == shown
