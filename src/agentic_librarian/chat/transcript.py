"""User-scoped chat transcript store (Lift 2). The active thread is the current
user's most-recent conversation; New chat inserts a new row. Identity comes from
the context (get_required_user_id) — never a parameter (ADR-048).

GH #163: an assistant message carries the `turn_id` of the turn that produced it. The
pitches made in that turn carry the same id, which is how the book rows under a reply are
found — by one query (pitches.service.recommendations_for_turns) for both the live SSE
event and a reload, so the two are built the same way (state is live, so a reload shows
what the reader has done since). Messages stored before #163 have no `turn_id` and so no
rows."""

from __future__ import annotations

import os
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentic_librarian.chat.thread_note import build_note
from agentic_librarian.core.user_context import get_required_user_id
from agentic_librarian.db.models import Conversation, Message
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.pitches import service as pitches

db_manager = DatabaseManager()


def set_db_manager(new_manager: DatabaseManager) -> None:
    """Override the module db_manager (for tests) — the mcp/server.py pattern."""
    global db_manager
    db_manager = new_manager


@dataclass(frozen=True)
class TurnContext:
    """Everything a chat turn needs: which conversation, and its prior turns
    (oldest first) as plain {'role','content'} dicts. `message_turn_ids` is aligned with
    `history` (None for user messages and for messages stored before GH #163); it is kept
    beside `history` rather than inside it because the mesh seed reads `history` as is."""

    conversation_id: UUID
    history: list[dict]
    message_turn_ids: tuple[UUID | None, ...] = ()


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


def get_or_create_active_conversation() -> TurnContext:
    user_id = get_required_user_id()
    with db_manager.get_session() as session:
        conv = (
            session.query(Conversation)
            .filter(Conversation.user_id == user_id)  # scoping: my threads only
            # most-recent first; id.desc() is a stable (UUID v4, non-chronological)
            # tiebreak — exact created_at ties are negligible at this scale.
            .order_by(Conversation.created_at.desc(), Conversation.id.desc())
            .first()
        )
        if conv is None:
            conv = Conversation(user_id=user_id)
            session.add(conv)
            session.flush()
        history, turn_ids = _history(session, conv.id)
        return TurnContext(conversation_id=conv.id, history=history, message_turn_ids=turn_ids)


def start_new_conversation() -> TurnContext:
    user_id = get_required_user_id()
    with db_manager.get_session() as session:
        conv = Conversation(user_id=user_id)
        session.add(conv)
        session.flush()
        return TurnContext(conversation_id=conv.id, history=[])


def append_message(conversation_id: UUID, role: str, content: str, turn_id: UUID | None = None) -> None:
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
        session.add(Message(conversation_id=conversation_id, role=role, content=content, turn_id=turn_id))
        session.flush()


def turn_recommendations(turn_id: UUID) -> list[pitches.RecItem]:
    """The book rows of one turn, with live state, for the current user."""
    user_id = get_required_user_id()
    with db_manager.get_session() as session:
        return pitches.recommendations_for_turns(session, user_id=user_id, turn_ids=[turn_id]).get(turn_id, [])


def messages_with_recommendations(ctx: TurnContext) -> list[dict]:
    """`ctx.history` as the client receives it: each assistant message that presented
    books gains `recommendations` (live state, so a reload shows what the reader has done
    since). The key is absent when there are none."""
    user_id = get_required_user_id()
    turn_ids = [t for t in ctx.message_turn_ids if t is not None]
    by_turn: dict = {}
    if turn_ids:
        with db_manager.get_session() as session:
            by_turn = pitches.recommendations_for_turns(session, user_id=user_id, turn_ids=turn_ids)
    messages = []
    for index, message in enumerate(ctx.history):
        out = dict(message)
        turn_id = ctx.message_turn_ids[index] if index < len(ctx.message_turn_ids) else None
        if message["role"] == "assistant" and turn_id in by_turn:
            out["recommendations"] = by_turn[turn_id]
        messages.append(out)
    return messages


def thread_note(conversation_id: UUID) -> str:
    """The app note for the next turn of this conversation (chat/thread_note.py): the
    books pitched in it and what the reader did, marking what changed since the Librarian
    last replied. "" for a conversation with no pitches."""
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
        items = pitches.thread_state(session, user_id=user_id, conversation_id=conversation_id, since=last_reply_at)
    return build_note(items)
