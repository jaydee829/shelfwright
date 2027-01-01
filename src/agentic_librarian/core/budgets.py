"""Budget decisions for #100 — counting queries over existing tables (messages, usage);
no new counters, no Redis. Checks FAIL OPEN: a broken budget query logs and allows (the
budget protects cost, not correctness). Module-level db_manager + set_db_manager seam
mirrors core/usage.py."""

from __future__ import annotations

import logging
import random
from datetime import UTC, datetime, time, timedelta
from uuid import UUID

from agentic_librarian.core import tiers
from agentic_librarian.db.session import DatabaseManager

logger = logging.getLogger(__name__)

db_manager = DatabaseManager()

_DEFER_JITTER_MAX_SECONDS = 1800  # spread the next-midnight thundering herd over 30 min


def set_db_manager(new_manager: DatabaseManager):
    global db_manager
    db_manager = new_manager


def _utc_day_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    return datetime.combine(now.date(), time.min, tzinfo=UTC)


def chat_turns_today(session, user_id: UUID) -> int:
    from agentic_librarian.db.models import Conversation, Message

    return (
        session.query(Message.id)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .filter(
            Conversation.user_id == user_id,
            Message.role == "user",
            Message.created_at >= _utc_day_start(),
        )
        .count()
    )


def free_chat_turns_today(session, user_id: UUID) -> int:
    """Today's turns against the free daily limit while a reader's own key may be in use (GH #192, ADR-151): as
    `chat_turns_today`, leaving out the reader messages of turns on the reader's own key (`key_source = 'reader'`, set
    on the user message of such a turn). A turn the reader chose the standard model for counts as any. Only called while
    `CLAUDE_OWN_KEYS=enabled`, so with the gate off the count's SQL is today's (it names no label column)."""
    from sqlalchemy import or_  # noqa: PLC0415

    from agentic_librarian.db.models import Conversation, Message

    return (
        session.query(Message.id)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .filter(
            Conversation.user_id == user_id,
            Message.role == "user",
            Message.created_at >= _utc_day_start(),
            or_(Message.key_source.is_(None), Message.key_source != "reader"),
        )
        .count()
    )


# A turn on a reader's own key holds its place under the reader's daily cap with one usage row of its own, written when
# the turn is let through and before any call (GH #192, ADR-151): no tokens, the turn's id, and this vendor and model,
# which no provider writes, so every cost, token and call count that reads by vendor, model or key source leaves it out.
PLACEHOLDER_VENDOR = "shelfwright"
PLACEHOLDER_MODEL = "own_key_turn_hold"
# How long the hold's transaction may wait for the reader's advisory lock: while it waits it holds a pooled connection, so
# the wait is bounded (a lock timeout ends the hold as a stop, nothing written).
LOCK_TIMEOUT_MS = 5000


def own_key_lock_id(user_id: UUID) -> int:
    """The advisory lock key of one reader's own-key turns: the first 8 bytes of SHA-256 over a fixed prefix and the
    reader's 16 bytes, as a signed 64-bit integer (Postgres's bigint). Two readers sharing a key only wait for each
    other; they never share a count."""
    import hashlib  # noqa: PLC0415

    digest = hashlib.sha256(b"shelfwright/own_key_turns/v1/" + user_id.bytes).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def own_key_lock_timeout_statement():
    """`SET LOCAL lock_timeout`: for this transaction only, a wait for a lock longer than `LOCK_TIMEOUT_MS` fails."""
    from sqlalchemy import text  # noqa: PLC0415

    return text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT_MS}ms'")


def own_key_lock_statement(user_id: UUID):
    """`pg_advisory_xact_lock` on the reader's key: held until the transaction ends, however it ends."""
    from sqlalchemy import func, select  # noqa: PLC0415

    return select(func.pg_advisory_xact_lock(own_key_lock_id(user_id)))


def own_key_turns_statement(user_id: UUID):
    """How many turns the reader ran on their own key today (UTC): today's placeholders. Every turn let through writes
    one before any call and keeps it once a request was sent, so a turn counts once, on the day its place was taken,
    whatever its calls' own timestamps (a turn that crosses midnight is not counted on both days)."""
    from sqlalchemy import distinct, func, select  # noqa: PLC0415

    from agentic_librarian.db.models import Usage

    return select(func.count(distinct(Usage.turn_id))).where(
        Usage.user_id == user_id,
        Usage.key_source == "reader",
        Usage.vendor == PLACEHOLDER_VENDOR,
        Usage.created_at >= _utc_day_start(),
        Usage.turn_id.is_not(None),
    )


def hold_own_key_turn(user_id: UUID, turn_id: UUID, limit: int, *, manager: DatabaseManager | None = None) -> bool:
    """Let one turn on the reader's own key through, or not, exactly across instances (GH #192, the daily cap).

    One transaction: a lock timeout of `LOCK_TIMEOUT_MS` for it, the reader's advisory lock (both Postgres only; the
    lock ends with the transaction), today's turns, and under `limit` the placeholder row for `turn_id`, committed as the
    session ends. At the limit nothing is written; a lock timeout raises, rolls back and writes nothing.

    Args:
        user_id: The reader.
        turn_id: The turn's id.
        limit: The reader's cap, at most 200.
        manager: The pool to use; None is this module's (tests hand in two, as two instances would have).

    Returns:
        True when the turn holds its place; False at the limit.

    Raises:
        Exception: Whatever the database raised; the caller fails CLOSED (the cap protects the reader's money).
    """
    from agentic_librarian.db.models import Usage

    with (manager or db_manager).get_session() as session:
        if session.get_bind().dialect.name == "postgresql":
            session.execute(own_key_lock_timeout_statement())
            session.execute(own_key_lock_statement(user_id))
        if session.execute(own_key_turns_statement(user_id)).scalar_one() >= limit:
            return False
        session.add(
            Usage(
                user_id=user_id,
                key_source="reader",
                vendor=PLACEHOLDER_VENDOR,
                model=PLACEHOLDER_MODEL,
                input_tokens=0,
                output_tokens=0,
                turn_id=turn_id,
            )
        )
        session.flush()
    return True


def drop_statement(user_id: UUID, turn_id: UUID):
    """The placeholder of one turn, and nothing else (never a row of a real call)."""
    from sqlalchemy import delete  # noqa: PLC0415

    from agentic_librarian.db.models import Usage

    return (
        delete(Usage)
        .where(Usage.user_id == user_id, Usage.turn_id == turn_id, Usage.vendor == PLACEHOLDER_VENDOR)
        .execution_options(synchronize_session=False)
    )


def drop_own_key_turn_hold(user_id: UUID, turn_id: UUID) -> None:
    """Give back the place of a turn that sent nothing to the vendor: it then counts nothing. Raises on failure."""
    with db_manager.get_session() as session:
        session.execute(drop_statement(user_id, turn_id))


def grounded_calls_today(session, user_id: UUID | None) -> int:
    """App-key grounded-model usage rows today — per-user, or global when user_id is None."""
    from agentic_librarian.db.models import Usage

    q = session.query(Usage.id).filter(
        Usage.model.in_(tiers.grounded_model_names()),
        Usage.key_source == "app",
        Usage.created_at >= _utc_day_start(),
    )
    if user_id is not None:
        q = q.filter(Usage.user_id == user_id)
    return q.count()


def chat_turn_allowed(user_id: UUID, *, leave_out_own_key_turns: bool = False) -> tuple[bool, str]:
    """(allowed, human_message). Fail-open on any error.

    `leave_out_own_key_turns` (GH #192): count with `free_chat_turns_today`, which the endpoint asks for only while
    `CLAUDE_OWN_KEYS=enabled`; off, the count is today's."""
    try:
        with db_manager.get_session() as session:
            tier = tiers.effective_tier(session, user_id)
            limit = tiers.chat_turns_per_day(tier)
            used = (
                free_chat_turns_today(session, user_id)
                if leave_out_own_key_turns
                else chat_turns_today(session, user_id)
            )
        if used >= limit:
            return False, (
                f"You've reached today's chat limit ({limit} messages). "
                "It resets at midnight UTC — or support Shelfwright for a higher limit."
            )
        return True, ""
    except Exception:
        logger.warning("chat budget check failed open", exc_info=True)
        return True, ""


def enrichment_allowed(user_id: UUID | None) -> tuple[bool, str]:
    """Per-user grounded budget (when attributed) AND the global governor. Un-attributed
    (pre-deploy) tasks check only the governor. Fail-open on any error."""
    try:
        with db_manager.get_session() as session:
            if grounded_calls_today(session, None) >= tiers.grounded_calls_per_day_global():
                return False, "global grounded-call governor reached"
            if user_id is not None:
                tier = tiers.effective_tier(session, user_id)
                if grounded_calls_today(session, user_id) >= tiers.grounded_calls_per_day(tier):
                    return False, f"per-user grounded budget reached (tier {tier})"
        return True, ""
    except Exception:
        logger.warning("enrichment budget check failed open", exc_info=True)
        return True, ""


def next_utc_day_start_with_jitter(now: datetime | None = None, jitter_seconds: int | None = None) -> datetime:
    if jitter_seconds is None:
        jitter_seconds = random.randint(0, _DEFER_JITTER_MAX_SECONDS)
    return _utc_day_start(now) + timedelta(days=1, seconds=jitter_seconds)
