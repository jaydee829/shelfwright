"""The books the Librarian was told to ask a reader the format of, per conversation (GH #429).

`update_reading_status` (reading) sets aside a format the reader's message says nothing about
(`mcp.server._reader_format`). Their answer to the question may be "yes", "Hörbuch" or "the one you
said", which no word list reads, so the tool asks at most once per book per server instance: once
it has told the model to ask, a format passed for that book in a LATER turn of the same conversation
is taken, whatever the reader wrote in that turn ("thanks!", or a turn that failed and was retried, so
that the reader never saw the question). That is main's behaviour before GH #429.

WHERE THIS LIVES, AND WHAT THAT MEANS. In this process's memory: nothing in the database holds
per-conversation state a tool may write without a migration (a conversation row has no such
column, a book need not have a pitch row, and the turn's own state ends with the turn). Keys are
ids only: (reader, conversation, work), with the turn that asked and when. No reader text is kept.
- A turn served by another instance, or after a restart, does not see an earlier ask: the reader
  may be asked a second time. Never more often than once per instance, and never wrong data:
  without the memory the tool only asks.
- An ask is remembered for `TTL_SECONDS`; at most `MAX_ENTRIES` are kept, the oldest dropped first.
- A lock guards the map: tools of different turns run in threads at once, and its read-then-write
  steps must not interleave. No test shows the lock is needed: the threaded test checks only that
  two readers' asks stay apart.
- The same book reaching the tool under another work id (a duplicate catalog row) is asked again.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import NamedTuple
from uuid import UUID

TTL_SECONDS = 6 * 60 * 60  # longer than a reader takes to answer, shorter than a conversation's life
MAX_ENTRIES = 10_000

_clock: Callable[[], float] = time.monotonic


class _Ask(NamedTuple):
    turn_id: UUID
    at: float


_Key = tuple[UUID, UUID, UUID]
_asks: OrderedDict[_Key, _Ask] = OrderedDict()
_lock = threading.Lock()


def _expired(ask: _Ask, now: float) -> bool:
    return now - ask.at > TTL_SECONDS


def note_asked(*, user_id: UUID, conversation_id: UUID | None, turn_id: UUID | None, work_id: UUID) -> None:
    """Remember that this turn told the model to ask the reader the format of this book.

    Args:
        user_id: The reader.
        conversation_id: The conversation; with None nothing is remembered.
        turn_id: The turn that asked; with None nothing is remembered.
        work_id: The book.
    """
    if conversation_id is None or turn_id is None:
        return
    key = (user_id, conversation_id, work_id)
    with _lock:
        now = _clock()
        earlier = _asks.get(key)
        # Kept, not overwritten: in the answering turn the model may first call with no format and be told to
        # ask again; the corrected call of that same turn must still find the ask the reader is answering.
        if earlier is not None and earlier.turn_id != turn_id and not _expired(earlier, now):
            return
        _asks.pop(key, None)
        _asks[key] = _Ask(turn_id, now)
        while len(_asks) > MAX_ENTRIES:
            _asks.popitem(last=False)


def asked_before(*, user_id: UUID, conversation_id: UUID | None, turn_id: UUID | None, work_id: UUID) -> bool:
    """Whether the model was told to ask this reader the format of this book in an EARLIER turn of this
    conversation, within `TTL_SECONDS`: the reader has written since, so their answer is in. An ask of this very
    turn does not count: the reader has not answered it yet.

    Returns:
        False for an unknown conversation or turn (None), another reader or conversation, or an expired ask.
    """
    if conversation_id is None or turn_id is None:
        return False
    key = (user_id, conversation_id, work_id)
    with _lock:
        ask = _asks.get(key)
        if ask is None:
            return False
        if _expired(ask, _clock()):
            del _asks[key]
            return False
        return ask.turn_id != turn_id


def forget(*, user_id: UUID, conversation_id: UUID | None, work_id: UUID) -> None:
    """Drop the ask for this book once it has been started: a later start of it may ask again."""
    if conversation_id is None:
        return
    with _lock:
        _asks.pop((user_id, conversation_id, work_id), None)


def clear() -> None:
    """Forget every ask (tests)."""
    with _lock:
        _asks.clear()
