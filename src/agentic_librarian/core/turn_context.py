"""Per-turn chat context (GH #163): which conversation and which turn a tool call belongs to.

Set by trusted code only, beside the user id (chat/stream.py enters `as_turn` in the same
frame as `as_user`), and read by the Librarian's tools so a pitch can be tied to the reply
it was made in. Like the user id it is never a tool parameter: the model cannot supply or
forge it.

Unlike the user id it is optional. The CLI, the one-shot pipeline and the Claude backend
run tools with no turn, and `get_turn` then returns `(None, None)` instead of raising: a
pitch recorded there simply has no chat row.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

current_conversation_id: ContextVar[UUID | None] = ContextVar("current_conversation_id", default=None)
current_turn_id: ContextVar[UUID | None] = ContextVar("current_turn_id", default=None)


@contextmanager
def as_turn(conversation_id: UUID | None, turn_id: UUID | None) -> Iterator[None]:
    """Run a block as one chat turn of one conversation."""
    conversation_token = current_conversation_id.set(conversation_id)
    turn_token = current_turn_id.set(turn_id)
    try:
        yield
    finally:
        current_turn_id.reset(turn_token)
        current_conversation_id.reset(conversation_token)


def get_turn() -> tuple[UUID | None, UUID | None]:
    """(conversation_id, turn_id) of the running turn; `(None, None)` outside one."""
    return current_conversation_id.get(), current_turn_id.get()
