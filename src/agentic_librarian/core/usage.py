"""Per-LLM-call usage metering (Lift 1, ADR-048). One row per model invocation —
the raw material for Lift 3 quotas/billing/BYOK attribution.

Best-effort BY DESIGN in Lift 1: a metering failure logs a warning and the
conversation continues; hardening to billing-grade is a Lift 3 decision.

Latency note (INF-030, Lift 2 Stage 4): this INSERT is synchronous, so its call sites run
it off the event loop via asyncio.to_thread (agents/metering.UsageMeteringPlugin) — to_thread copies
the context, so the user identity still resolves in the worker thread."""

from __future__ import annotations

import logging
from uuid import UUID

from agentic_librarian.core.user_context import get_required_user_id
from agentic_librarian.db.models import Usage
from agentic_librarian.db.session import DatabaseManager

logger = logging.getLogger(__name__)

db_manager = DatabaseManager()


def set_db_manager(new_manager: DatabaseManager):
    """Override the global db_manager (primarily for testing) — mcp/server.py pattern."""
    global db_manager
    db_manager = new_manager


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

    A count that is not a whole number is logged by name and left out (NULL: not reported, which the eval prices at
    the dearest input rate); the row is still written with the rest."""
    counts: dict[str, int] = {}
    for name, value in (
        ("cache_read_input_tokens", cache_read_input_tokens),
        ("cache_creation_input_tokens", cache_creation_input_tokens),
        ("web_search_requests", web_search_requests),
    ):
        if value is None:
            continue
        try:
            counts[name] = int(value)
        except (TypeError, ValueError):
            # The name only: the value came from a provider's response.
            logger.warning("usage metering: %s is not a whole number; the row is written without it", name)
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
