"""Per-LLM-call usage metering (Lift 1, ADR-048). One row per model invocation —
the raw material for Lift 3 quotas/billing/BYOK attribution.

Best-effort BY DESIGN in Lift 1: a metering failure logs a warning and the
conversation continues; hardening to billing-grade is a Lift 3 decision.

Latency note (INF-030, Lift 2 Stage 4): this INSERT is synchronous, so its call sites run
it off the event loop via asyncio.to_thread (agents/metering.UsageMeteringPlugin) — to_thread copies
the context, so the user identity still resolves in the worker thread."""

from __future__ import annotations

import logging
import numbers
import operator
from decimal import Decimal
from uuid import UUID

from agentic_librarian.core.turn_context import get_turn
from agentic_librarian.core.user_context import get_required_user_id
from agentic_librarian.db.models import Usage
from agentic_librarian.db.session import DatabaseManager

logger = logging.getLogger(__name__)

db_manager = DatabaseManager()


def set_db_manager(new_manager: DatabaseManager):
    """Override the global db_manager (primarily for testing) — mcp/server.py pattern."""
    global db_manager
    db_manager = new_manager


# The largest value a Postgres INTEGER column holds.
_INTEGER_MAX = 2**31 - 1


def _column_count(value: object) -> int | None:
    """The value as a plain ``int`` for an INTEGER column, or None when it is not a count (``record_llm_call``'s rule).

    Never raises, whatever the value's type does: every step, the range check included, is inside the ``try``, and
    an int subclass (an ``IntEnum``, say) is made a plain ``int`` first, so its own comparisons are never called.
    """
    try:
        if isinstance(value, bool):
            return None
        if isinstance(value, str):
            digits = value.strip()
            if not (digits.isascii() and digits.isdigit()):
                return None  # int() would also take "+5", "1_000" and other spellings of a number
            number = int(digits)
        elif isinstance(value, numbers.Integral):
            number = int(operator.index(value))
        elif isinstance(value, (float, Decimal, numbers.Rational)):
            # Compared as itself, not through float, which would round a tiny fraction away.
            whole = int(value)  # raises on nan and inf
            if whole != value:
                return None
            number = whole
        else:
            return None  # bytes, numpy's bool and anything else are no count
        return number if 0 <= number <= _INTEGER_MAX else None
    except Exception:  # noqa: BLE001 - a count that cannot be read is left out, never raised
        return None


def record_llm_call(
    vendor: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    conversation_id: UUID | None = None,
    key_source: str = "app",
    cache_read_input_tokens: int | None = None,
    cache_creation_input_tokens: int | None = None,
    web_search_requests: int | None = None,
) -> None:
    """Write one usage row for the current context user. ``key_source`` is whose key paid: 'app' for any key
    Shelfwright or its operator supplies, 'reader' for a reader's own (GH #190, #192). Never raises.

    ``input_tokens`` is every input token; the cache counts say how many of them were read from or written to the
    prompt cache, and ``web_search_requests`` how many searches the call ran. Each is set only when given; the model
    maps them with ``FetchedValue`` and no eager defaults, so a row without them (every Gemini row) is written by an
    INSERT that names none of them, and works on the schema before migration d7e8f9a0b1c2.

    A count is written, as a plain ``int``, only when it is a whole number from 0 to 2**31 - 1 (the range of its
    INTEGER column) given as an ``int`` or other integral number (not a bool), as a string of ASCII digits (surrounding
    spaces allowed: " 12 " is 12), or as a ``float``, ``Decimal`` or ``Fraction`` exactly equal to a whole number
    (7.0), compared as itself. Anything else (a fraction such as 2.9, "5.0" or Decimal("5.0000000000000000001"), a
    negative, nan, inf, 2**31 or more, a bool or numpy's bool, bytes, any other type) is logged by name, never its
    value, and left out (NULL: not reported, which the eval prices at the dearest input rate); the row is still written
    with the rest, so a value Postgres would refuse never costs the whole row."""
    counts: dict[str, int] = {}
    for name, value in (
        ("cache_read_input_tokens", cache_read_input_tokens),
        ("cache_creation_input_tokens", cache_creation_input_tokens),
        ("web_search_requests", web_search_requests),
    ):
        if value is None:
            continue
        count = _column_count(value)
        if count is None:
            # The name only: the value came from a provider's response.
            logger.warning(
                "usage metering: %s is not a whole number from 0 to 2**31 - 1; the row is written without it", name
            )
        else:
            counts[name] = count
    # GH #192 (the daily cap): a row paid by a reader's own key names its turn, so the cap counts turns, not calls. Only
    # such rows set it, so every other row's INSERT names no `turn_id` and stays as it was.
    if key_source == "reader":
        turn_id = get_turn()[1]
        if turn_id is not None:
            counts["turn_id"] = turn_id  # type: ignore[assignment]
    try:
        user_id = get_required_user_id()
        with db_manager.get_session() as session:
            session.add(
                Usage(
                    user_id=user_id,
                    key_source=key_source,
                    vendor=vendor,
                    model=model,
                    input_tokens=int(input_tokens or 0),
                    output_tokens=int(output_tokens or 0),
                    conversation_id=conversation_id,
                    **counts,
                )
            )
            session.flush()
    except Exception:
        logger.warning("usage metering failed (conversation continues)", exc_info=True)
