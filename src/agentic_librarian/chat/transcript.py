"""User-scoped chat transcript store (Lift 2). The active thread is the current
user's most-recent conversation; New chat inserts a new row. Identity comes from
the context (get_required_user_id) — never a parameter (ADR-048).

GH #163: an assistant message carries the `turn_id` of the turn that produced it. The
pitches made in that turn carry the same id, which is how the book rows under a reply are
found — by one function (`_book_rows`) for both the live SSE
event and a reload, so the two are built the same way (state is live, so a reload shows
what the reader has done since). Messages stored before #163 have no `turn_id` and so no
rows.

GH #293: a book pitched again has one row, and that row moves under the newer reply here,
in the transaction that stores the reply (`append_message`), never in the tool that pitched
it. A turn that fails before its reply is stored therefore leaves the card under the reply
that already showed it."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentic_librarian.chat import routing
from agentic_librarian.chat.reply_text import without_links
from agentic_librarian.chat.thread_note import build_note
from agentic_librarian.core import turn_context
from agentic_librarian.core.user_context import get_required_user_id
from agentic_librarian.db.models import Conversation, Message
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.pitches import service as pitches
from agentic_librarian.series.display import SeriesOnScreen, read_books_on_screen

logger = logging.getLogger(__name__)

db_manager = DatabaseManager()


def set_db_manager(new_manager: DatabaseManager) -> None:
    """Override the module db_manager (for tests) — the mcp/server.py pattern."""
    global db_manager
    db_manager = new_manager


@dataclass(frozen=True)
class AnsweredBy:
    """Who answered a stored reply, when it was not a plain Gemini turn (GH #190 slice 7, S4; ADR-146).

    The one shape, stored in the message's four columns and given to the client as `answered_by`, in the stream and in
    a conversation's messages. It holds no key, no account id and no reader text: a provider and model name, whose key
    paid, and a reason word.

    Attributes:
        provider: `anthropic` or `gemini`.
        model: The Librarian's model, as the turn asked for it.
        key_source: `app`, or `reader` with a reader's own key (#192).
        fallback_reason: For a turn the reader chose the standard model for (ADR-148), the kind the stopped turn
            before it ended with (`chat.turn.OFFER_KINDS`, or `chat.turn.UNKNOWN_REASON`); None for a turn on Claude.
            The column's name predates ADR-148, when such a turn was a silent fallback.
    """

    provider: str
    model: str
    key_source: str
    fallback_reason: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        """The shape the client receives."""
        return {
            "provider": self.provider,
            "model": self.model,
            "key_source": self.key_source,
            "fallback_reason": self.fallback_reason,
        }


@dataclass(frozen=True)
class TurnContext:
    """Everything a chat turn needs: which conversation, and its prior turns
    (oldest first) as plain {'role','content'} dicts. `message_turn_ids` is aligned with
    `history` (None for user messages and for messages stored before GH #163); it is kept
    beside `history` rather than inside it because the mesh seed reads `history` as is."""

    conversation_id: UUID
    history: list[dict]
    message_turn_ids: tuple[UUID | None, ...] = ()
    # GH #264: True when the call that returned this context created the conversation. The chat
    # stream tells the client, so a Continue that arrived too late shows the new thread.
    started_new: bool = False
    # True when the client named an older conversation of the reader's and the turn went into
    # their newest, active one instead (two devices, or New chat in another tab).
    moved: bool = False


@dataclass(frozen=True)
class Resumable:
    """The reader's dormant conversation, offered by the blank chat."""

    ctx: TurnContext
    last_active_at: datetime


@dataclass(frozen=True)
class CurrentView:
    """What opening chat shows: the active conversation, or (when `active` is None) a blank
    chat, with `resumable` set when there is a dormant conversation to offer."""

    active: TurnContext | None
    resumable: Resumable | None = None


_DEFAULT_SEED_LIMIT = 30


def _seed_limit() -> int:
    """#113: how many recent messages to seed per turn (and return from
    /conversations/current). Env-tunable without a deploy; read per call so tests and
    prod tuning don't depend on import order. Invalid or non-positive -> default
    (no "0 = unlimited" mode — the cap is the point)."""
    raw = os.environ.get("CHAT_HISTORY_SEED_LIMIT", "")
    try:
        value = int(raw)
    except ValueError:
        return _DEFAULT_SEED_LIMIT
    return value if value > 0 else _DEFAULT_SEED_LIMIT


def seed_limit() -> int:
    """How many recent messages a turn is seeded with: the window the model sees. Tools that
    judge the reader's words read the same window (mcp.server._reader_messages_select)."""
    return _seed_limit()


_DEFAULT_DORMANT_AFTER_HOURS = 12
_DEFAULT_RESUMABLE_DAYS = 7

ConversationState = Literal["active", "dormant", "expired"]


def _positive_int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, "")
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def dormant_after() -> timedelta:
    """Idle time after which a conversation is dormant (GH #264). `CHAT_DORMANT_AFTER_HOURS`,
    default 12, read per call; invalid or non-positive falls back to the default."""
    return timedelta(hours=_positive_int_env("CHAT_DORMANT_AFTER_HOURS", _DEFAULT_DORMANT_AFTER_HOURS))


def resumable_for() -> timedelta:
    """Idle time after which a conversation is no longer offered (GH #264). `CHAT_RESUMABLE_DAYS`,
    default 7, read per call; invalid or non-positive falls back to the default."""
    return timedelta(days=_positive_int_env("CHAT_RESUMABLE_DAYS", _DEFAULT_RESUMABLE_DAYS))


def conversation_state(last_activity: datetime, now: datetime) -> ConversationState:
    """Active below `dormant_after()` idle, dormant from there until `resumable_for()`, then
    expired. Each limit belongs to the later state: idle of exactly 12 hours is dormant."""
    idle = now - last_activity
    if idle < dormant_after():
        return "active"
    if idle < resumable_for():
        return "dormant"
    return "expired"


def _history(session: Session, conversation_id: UUID) -> tuple[list[dict], tuple[UUID | None, ...]]:
    rows = (
        session.query(Message)
        # Last N messages only (#113): desc + limit, then reverse — the reverse of
        # (created_at desc, id desc) is exactly the old (created_at asc, id asc), so
        # ordering and the stable UUID tiebreak are preserved while the window is
        # capped. Writes are unbounded; only this read window is capped, and BOTH
        # consumers (mesh seed + /conversations/current) flow through here.
        .filter(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(_seed_limit())
        .all()
    )
    ordered = list(reversed(rows))
    return [{"role": m.role, "content": m.content} for m in ordered], tuple(m.turn_id for m in ordered)


def _latest(session: Session, user_id: UUID) -> tuple[Conversation | None, datetime | None, bool]:
    """The reader's most recent conversation, its last activity, and whether it has messages.
    (None, None, False) when the reader has none."""
    conv = (
        session.query(Conversation)
        .filter(Conversation.user_id == user_id)  # scoping: my threads only
        # most-recent first; id.desc() is a stable (UUID v4, non-chronological)
        # tiebreak — exact created_at ties are negligible at this scale.
        .order_by(Conversation.created_at.desc(), Conversation.id.desc())
        .first()
    )
    if conv is None:
        return None, None, False
    newest = session.execute(
        select(func.max(Message.created_at)).where(Message.conversation_id == conv.id)
    ).scalar_one_or_none()
    return conv, newest or conv.created_at, newest is not None


def _context(session: Session, conversation_id: UUID) -> TurnContext:
    history, turn_ids = _history(session, conversation_id)
    return TurnContext(conversation_id=conversation_id, history=history, message_turn_ids=turn_ids)


def _new(session: Session, user_id: UUID) -> TurnContext:
    conv = Conversation(user_id=user_id)
    session.add(conv)
    session.flush()
    return TurnContext(conversation_id=conv.id, history=[], started_new=True)


def current_conversation(*, now: datetime | None = None) -> CurrentView:
    """What opening chat shows (GH #264). Writes nothing unless the reader has no conversation
    at all, which gets one as before; a dormant or expired conversation is never retired here.

    Args:
        now: The time to judge idleness against; the current time when omitted.

    Returns:
        The active conversation, or a blank view with the dormant conversation to offer (only
        when it has messages: an empty one has nothing to continue).
    """
    user_id = get_required_user_id()
    now = now or datetime.now(UTC)
    with db_manager.get_session() as session:
        conv, last_activity, has_messages = _latest(session, user_id)
        if conv is None:
            return CurrentView(active=_new(session, user_id))
        state = conversation_state(last_activity, now)
        if state == "active":
            return CurrentView(active=_context(session, conv.id))
        if state == "dormant" and has_messages:
            return CurrentView(active=None, resumable=Resumable(_context(session, conv.id), last_activity))
        return CurrentView(active=None)


def get_or_create_active_conversation(*, now: datetime | None = None) -> TurnContext:
    """The conversation a turn goes into when the client names none: the reader's most recent
    if it is active, otherwise a new one (the blank chat's first message, GH #264). The eval
    runner's conversations are seconds old, so they stay in one conversation.

    Args:
        now: The time to judge idleness against; the current time when omitted.
    """
    user_id = get_required_user_id()
    now = now or datetime.now(UTC)
    with db_manager.get_session() as session:
        conv, last_activity, _ = _latest(session, user_id)
        if conv is not None and conversation_state(last_activity, now) == "active":
            return _context(session, conv.id)
        return _new(session, user_id)


def continue_conversation(conversation_id: UUID, *, now: datetime | None = None) -> TurnContext:
    """The conversation a turn goes into when the client continues `conversation_id` (GH #264):

    - that one, if it is still the reader's own most recent conversation and not expired;
    - the reader's most recent conversation, marked `moved`, if `conversation_id` is an older
      conversation of the reader's own and the most recent is active. Two devices showing
      different threads then keep writing into one conversation instead of starting a new one
      on every alternate message;
    - otherwise a new one, marked `started_new`. An unknown id, or another reader's, always
      lands here: it is only ever compared with the caller's own rows.

    Only ever the caller's most recent conversation (as of this call) or a new one.

    Args:
        conversation_id: The conversation the client is showing.
        now: The time to judge idleness against; the current time when omitted.
    """
    user_id = get_required_user_id()
    now = now or datetime.now(UTC)
    with db_manager.get_session() as session:
        conv, last_activity, _ = _latest(session, user_id)
        if conv is None:
            return _new(session, user_id)
        state = conversation_state(last_activity, now)
        if conv.id == conversation_id and state != "expired":
            return _context(session, conv.id)
        if state == "active" and _owns(session, user_id, conversation_id):
            return replace(_context(session, conv.id), moved=True)
        return _new(session, user_id)


def _owns(session: Session, user_id: UUID, conversation_id: UUID) -> bool:
    return (
        session.execute(
            select(Conversation.id).where(Conversation.id == conversation_id, Conversation.user_id == user_id)
        ).first()
        is not None
    )


def start_new_conversation() -> TurnContext:
    user_id = get_required_user_id()
    with db_manager.get_session() as session:
        return _new(session, user_id)


def _moves_owed(role: str, turn_id: UUID | None) -> dict[UUID, int | None]:
    """The moves to make with this message: the running turn's (`turn_context.pending_moves`)
    when the message is that turn's own reply, otherwise none."""
    _conversation, running_turn = turn_context.get_turn()
    if role != "assistant" or turn_id is None or turn_id != running_turn:
        return {}
    # A copy: a tool thread that outlived a cancelled send could still be writing.
    return dict(turn_context.pending_moves() or {})


def append_message(
    conversation_id: UUID,
    role: str,
    content: str,
    turn_id: UUID | None = None,
    answered_by: AnsweredBy | None = None,
    key_source: str | None = None,
) -> None:
    """Store one message of the current user's conversation.

    Storing the running turn's reply (`role` "assistant" under that turn's id) also moves
    the rows the turn pitched again under it (GH #293), in the same transaction: a row
    never moves unless the reply it moves to is stored. A move that fails is logged and
    costs only the move (the rows stay under the reply that already shows them); the reply
    is still stored.

    Args:
        conversation_id: The conversation; it must be the current user's.
        role: "user" or "assistant".
        content: The message text.
        turn_id: The turn that produced an assistant message (GH #163).
        answered_by: Who answered the reply, only when it was not a plain Gemini turn (GH #190). None leaves the four
            columns out of the INSERT, so a plain turn's row is written as before and on a schema without them.
        key_source: For the reader message of a turn on the reader's own key, `reader` (GH #192), so the free daily
            limit can leave the turn out. None leaves the column out of the INSERT, as for every other message.

    Raises:
        PermissionError: The conversation is not the current user's. Nothing is written.
    """
    user_id = get_required_user_id()
    with db_manager.get_session() as session:
        # Scoping: only write into a conversation the caller owns.
        conv = (
            session.query(Conversation)
            .filter(Conversation.id == conversation_id, Conversation.user_id == user_id)
            .first()
        )
        if conv is None:
            raise PermissionError(f"conversation {conversation_id} not found for this user")
        labels = _columns(answered_by) if answered_by is not None else None
        if labels is None and key_source is not None:
            labels = {"key_source": key_source}
        if labels is None or not _stored_with_labels(session, conversation_id, role, content, turn_id, labels):
            # The plain INSERT: every plain Gemini turn's, and a labelled reply's when its columns are missing.
            session.add(Message(conversation_id=conversation_id, role=role, content=content, turn_id=turn_id))
            session.flush()
        moves = _moves_owed(role, turn_id)
        if moves:
            try:
                # A savepoint, so a failed move leaves the message insert standing.
                with session.begin_nested():
                    pitches.move_to_reply(
                        session, user_id=user_id, conversation_id=conversation_id, turn_id=turn_id, positions=moves
                    )
            except Exception:  # noqa: BLE001 - the reply matters more than which reply shows a card
                logger.warning(
                    "could not move the turn's re-pitched rows; they stay under the earlier reply", exc_info=True
                )


class BookRow(pitches.RecItem):
    """A book row as the client receives it: `title` as a screen shows it, and the book's series in
    display order (`series.display`)."""

    series: list[SeriesOnScreen]


def _book_rows(session: Session, user_id: UUID, turn_ids: list[UUID]) -> dict[UUID, list[BookRow]]:
    """The rows of each turn. The series are added here and not in `recommendations_for_turns`, which the
    eval reads as well: what it compares with the model's calls is the stored title."""
    by_turn = pitches.recommendations_for_turns(session, user_id=user_id, turn_ids=turn_ids)
    titles = {UUID(row["work_id"]): row["title"] for rows in by_turn.values() for row in rows}
    books = {str(work_id): book for work_id, book in read_books_on_screen(session, titles).items()}
    return {
        turn: [{**row, "title": books[row["work_id"]].title, "series": books[row["work_id"]].series} for row in rows]
        for turn, rows in by_turn.items()
    }


def turn_recommendations(turn_id: UUID) -> list[BookRow]:
    """The book rows of one turn, with live state, for the current user."""
    user_id = get_required_user_id()
    with db_manager.get_session() as session:
        return _book_rows(session, user_id, [turn_id]).get(turn_id, [])


# Postgres's SQLSTATE for a column that does not exist (UndefinedColumn).
_UNDEFINED_COLUMN = "42703"


def _stored_with_labels(
    session: Session,
    conversation_id: UUID,
    role: str,
    content: str,
    turn_id: UUID | None,
    labels: dict[str, str | None],
) -> bool:
    """Store the reply with who answered it, in a savepoint; False when the four columns are missing.

    Only before migration e8f9a0b1c2d3 can they be missing, and the start-up guard keeps this code off such a database,
    unless the guard was skipped (an unreachable database at a cold start, or `MIGRATION_GUARD=off`). Then the paid
    reply must not be lost: the labelled INSERT fails in its savepoint (a failed statement would otherwise abort the
    whole transaction), and the caller stores the plain one. Only that failure, by its SQLSTATE, is caught."""
    from sqlalchemy.exc import ProgrammingError  # noqa: PLC0415

    try:
        with session.begin_nested():
            session.add(
                Message(
                    conversation_id=conversation_id,
                    role=role,
                    content=content,
                    turn_id=turn_id,
                    **labels,
                )
            )
            session.flush()
    except ProgrammingError as error:
        if getattr(error.orig, "pgcode", None) != _UNDEFINED_COLUMN:
            raise
        logger.warning(
            "who answered a reply could not be stored (its columns are missing); the reply is stored without"
        )
        return False
    return True


def _columns(answered_by: AnsweredBy) -> dict[str, str | None]:
    return {
        "provider": answered_by.provider,
        "model": answered_by.model,
        "key_source": answered_by.key_source,
        "fallback_reason": answered_by.fallback_reason,
    }


def _answered_by(conversation_id: UUID, turn_ids: list[UUID]) -> dict[UUID, AnsweredBy]:
    """Who answered each of these turns' replies, for the replies that say (a plain Gemini turn's does not).

    Column-explicit, in a session of its own, and quiet when the columns are missing: the one read of them, so that the
    conversation endpoints work on a schema before migration e8f9a0b1c2d3 (rule 11) and a failure costs only the
    labels."""
    try:
        with db_manager.get_session() as session:
            rows = session.execute(
                select(Message.turn_id, Message.provider, Message.model, Message.key_source, Message.fallback_reason)
                .join(Conversation, Conversation.id == Message.conversation_id)
                .where(
                    Conversation.user_id == get_required_user_id(),  # scoping: my threads only
                    Message.conversation_id == conversation_id,
                    Message.role == "assistant",
                    Message.turn_id.in_(turn_ids),
                    Message.provider.is_not(None),
                )
            ).all()
            return {
                row.turn_id: AnsweredBy(row.provider, row.model or "", row.key_source or "", row.fallback_reason)
                for row in rows
            }
    except Exception as error:  # noqa: BLE001 - the labels matter less than the conversation
        logger.warning("could not read who answered the replies (%s); they are shown without", type(error).__name__)
        return {}


def messages_with_recommendations(ctx: TurnContext) -> list[dict]:
    """`ctx.history` as the client receives it: each assistant message that presented
    books gains `recommendations` (live state, so a reload shows what the reader has done
    since). The key is absent when there are none. An assistant message whose turn was not a plain Gemini turn gains
    `answered_by` (GH #190, `AnsweredBy.as_dict`), read only while the allow-list is in use (`routing.claude_in_use`) or a reader's own key may be (`routing.own_keys_on`);
    absent otherwise, so a plain turn's message, and the statements a load makes, are as they always were."""
    user_id = get_required_user_id()
    turn_ids = [t for t in ctx.message_turn_ids if t is not None]
    by_turn: dict = {}
    who: dict[UUID, AnsweredBy] = {}
    if turn_ids:
        with db_manager.get_session() as session:
            by_turn = _book_rows(session, user_id, turn_ids)
        # Only while an account can be on Claude: with the allow-list empty and no reader's own key possible (GH #192) a
        # conversation loads with the statements it always did, and a reply stored with who answered shows it again once
        # either is in use (ADR-146, ADR-151).
        if routing.claude_in_use() or routing.own_keys_on():
            who = _answered_by(ctx.conversation_id, turn_ids)
    messages = []
    for index, message in enumerate(ctx.history):
        out = dict(message)
        turn_id = ctx.message_turn_ids[index] if index < len(ctx.message_turn_ids) else None
        if message["role"] == "assistant":
            out["content"] = without_links(message["content"])  # stored before replies were cleaned
            if turn_id in by_turn:
                out["recommendations"] = by_turn[turn_id]
            if turn_id in who:
                out["answered_by"] = who[turn_id].as_dict()
        messages.append(out)
    return messages


def thread_note(conversation_id: UUID, today: date) -> str:
    """The app note for the next turn of this conversation (chat/thread_note.py): the date, and
    the books pitched in it and what the reader did, marking what changed since the Librarian
    last replied. The date alone for a conversation with no pitches."""
    return build_note(thread_items(conversation_id), today)


def thread_items(conversation_id: UUID) -> list[dict]:
    """What the app note is made of (pitches.service.thread_state). The turn's brief lists the
    same books (chat/brief.py)."""
    user_id = get_required_user_id()
    with db_manager.get_session() as session:
        last_reply_at = session.execute(
            select(Message.created_at)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(
                Message.conversation_id == conversation_id,
                Conversation.user_id == user_id,
                Message.role == "assistant",
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        return pitches.thread_state(session, user_id=user_id, conversation_id=conversation_id, since=last_reply_at)
